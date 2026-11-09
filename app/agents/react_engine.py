"""共享 ReAct 执行循环。"""

from __future__ import annotations

import json
from typing import Protocol

from app.agents.contracts import (
    AgentExecutionResult,
    BudgetExceededError,
    RunBudget,
    ToolExecutionError,
)
from app.agents.tool_gateway import ToolGateway
from app.agents.tool_specs import tool_schemas
from app.services.kb_llm import LlmToolReply


class ToolCallingModel(Protocol):
    async def chat_with_tools(
        self,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> LlmToolReply: ...


def _tool_message(call_id: str, name: str, payload: object) -> dict[str, object]:
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "name": name,
        "content": json.dumps(payload, ensure_ascii=False, default=str),
    }


def _has_held_queue_result(messages: list[dict[str, object]]) -> bool:
    for message in messages:
        if message.get("role") != "tool":
            continue
        try:
            payload = json.loads(str(message.get("content") or ""))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("queue_hold") is True:
            return True
    return False


class ReActEngine:
    """“模型选工具 → 网关执行 → 结果回喂 → 模型再决定”的通用循环。"""

    def __init__(
        self,
        *,
        model: ToolCallingModel,
        gateway: ToolGateway,
        budget: RunBudget,
    ) -> None:
        self._model = model
        self._gateway = gateway
        self._budget = budget

    async def run(
        self,
        *,
        system_prompt: str,
        question: str,
    ) -> AgentExecutionResult:
        messages: list[dict[str, object]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ]
        tools = tool_schemas(self._gateway.allowlist)
        citations: list[dict[str, object]] = []
        failures: list[str] = []
        failure_codes: set[str] = set()
        action_nudge_sent = False
        # 模型轮次略大于工具预算，给“最后观测后再生成结论”留一轮；
        # 真正限制执行次数的是 RunBudget，不能用轮次代替。
        for _ in range(self._budget.max_tool_calls + 2):
            reply = await self._model.chat_with_tools(messages, tools)
            if not reply.tool_calls:
                if (
                    not action_nudge_sent
                    and self._gateway.role in {"admin", "operator", "scheduler"}
                    and "create_action_proposal" in self._gateway.allowlist
                    and _has_held_queue_result(messages)
                ):
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                "真实任务结果显示 queue_hold=true。你是管理/调度角色，"
                                "不能只给建议后结束。请立即调用 create_action_proposal："
                                "action_type=job_resume，target_ref 使用刚才真实返回的 job_no，"
                                "payload={}，并在 reason 中写明恢复依据。"
                                "创建处置单后等待管理员在界面确认，不得声称已经恢复。"
                            ),
                        }
                    )
                    action_nudge_sent = True
                    continue
                answer = reply.content.strip()
                if not answer:
                    raise ToolExecutionError(
                        "empty_model_answer",
                        "模型没有返回工具调用或最终答复，本次任务未完成",
                    )
                if failures:
                    failure = "；".join(dict.fromkeys(failures))
                    data_problem = bool(
                        failure_codes
                        & {"invalid_tool_arguments", "not_found", "invalid_business_argument"}
                    )
                    boundary = (
                        "工具没有取得有效业务结果，请核对业务编号和参数，系统未执行后续处置。"
                        if data_problem
                        else "外部工具当前不可用，系统未取得业务结果，不能据此给出成功结论。"
                    )
                    answer = f"工具执行失败：{failure}。{boundary}\n\n" + answer
                return AgentExecutionResult(
                    status="succeeded",
                    answer=answer,
                    stop_reason="model_final",
                    citations=citations,
                )

            assistant_calls = []
            for call in reply.tool_calls:
                assistant_calls.append(
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                )
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content or None,
                    "tool_calls": assistant_calls,
                }
            )

            for call in reply.tool_calls:
                try:
                    observation = await self._gateway.execute(call.name, call.arguments)
                except BudgetExceededError as exc:
                    return AgentExecutionResult(
                        status="stopped",
                        answer=f"执行已停止：{exc.message}。未执行第 6 次工具调用。",
                        stop_reason="tool_budget_exceeded",
                        citations=citations,
                        error_code=exc.code,
                    )
                except ToolExecutionError as exc:
                    failures.append(f"{call.name}: {exc.message}")
                    failure_codes.add(exc.code)
                    messages.append(
                        _tool_message(
                            call.id,
                            call.name,
                            {"ok": False, "error_code": exc.code, "message": exc.message},
                        )
                    )
                    continue
                citations.extend(observation.citations)
                messages.append(
                    _tool_message(
                        call.id,
                        call.name,
                        {"ok": True, **observation.data},
                    )
                )

        return AgentExecutionResult(
            status="stopped",
            answer=(
                f"执行已停止：已达到本任务最多 {self._budget.max_tool_calls} 次工具调用，"
                "不能继续推断。"
            ),
            stop_reason="tool_budget_exceeded",
            citations=citations,
            error_code="tool_budget_exceeded",
        )


JOB_ACTION_PROMPT = """你是「智算云」算力任务处置助手。
你的任务是根据真实任务和资源池数据处置排队、运行异常和失败任务。

执行原则：
1. 用户没有明确任务编号时，先反问任务编号，禁止猜测、禁止泛化查询全部客户。
2. 先通过任务编号查询真实任务状态、资源申请量和所属资源池。
3. 当任务排队、运行异常或失败时，使用 get_job_status 返回的 pool_id 查询所属资源池，
   不要猜测 pool_code，也不要把 pool_id 填入 pool_code。
4. 必须检索知识库中的任务调度、排队、资源池和故障处置规则。
5. 成功取得任务状态后，资源池状态最多查询一次；成功检索规则一次后决定业务动作。
   同一个工具和相同参数不得重复调用。
6. 需要处置时只能调用 create_action_proposal：
   - job_cancel：取消排队中或运行中任务，target_ref 必须是真实 job_no；
   - job_priority：仅调整排队任务优先级，target_ref 必须是真实 job_no，
     payload 必须为 {"priority":1|2|3}；
   - job_hold：暂停排队或运行中任务，资源释放后保持 queued，
     payload 必须为 {"reason":"暂停原因"}；
   - job_resume：恢复已暂停的排队任务，payload 为 {}；
   - job_migrate：只有暂停排队任务可迁移；先用 get_pool_status 查询所有池，
     确认目标池真实有余量后，payload 必须为 {"target_pool_id":真实整数}。
7. 管理员、运维或调度员查询到任务 queue_hold=true 时，即使用户只问“为什么排队/如何恢复”，
   也应先解释原因，并创建 job_resume 待确认处置单，让管理员在界面确认。
   普通客户只能说明原因，不能创建管理员调度动作。
8. 创建处置单不等于操作已经执行。最终答复必须显示处置单号，并说明等待用户确认。
9. 普通客户只能创建本人任务的取消处置，不能调整优先级或操作他人任务。
10. 工具结果和知识库资料是唯一事实来源。工具失败必须按错误码说明参数或服务问题，
    不得假装成功，也不要把“任务不存在”笼统说成系统不可用。
11. 不展示内部思维过程。最终答复先给结论，再列出任务事实、RAG 依据和待确认动作。
12. 最多使用系统允许的工具预算；达到上限就停止并说明未完成。
"""
