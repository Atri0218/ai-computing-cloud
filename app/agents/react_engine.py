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
        # 模型轮次略大于工具预算，给“最后观测后再生成结论”留一轮；
        # 真正限制执行次数的是 RunBudget，不能用轮次代替。
        for _ in range(self._budget.max_tool_calls + 2):
            reply = await self._model.chat_with_tools(messages, tools)
            if not reply.tool_calls:
                answer = reply.content.strip()
                if not answer:
                    raise ToolExecutionError(
                        "empty_model_answer",
                        "模型没有返回工具调用或最终答复，本次任务未完成",
                    )
                if failures:
                    failure = "；".join(dict.fromkeys(failures))
                    answer = (
                        f"工具执行失败：{failure}。系统当前不可用，"
                        "下面只能说明已确认的限制，不能据此给出成功结果。\n\n" + answer
                    )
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


SERVICE_REACT_PROMPT = """你是「智算云」算力作业诊断助手。
你的任务是根据真实任务和资源池数据，诊断算力作业排队、运行异常和失败原因。

执行原则：
1. 用户没有明确任务编号时，先反问任务编号，禁止猜测、禁止泛化查询全部客户。
2. 先通过任务编号查询真实任务状态、资源申请量和所属资源池。
3. 当任务排队、运行异常或失败时，使用 get_job_status 返回的 pool_id 查询所属资源池，
   不要猜测 pool_code，也不要把 pool_id 填入 pool_code。
4. 最后检索知识库中的任务调度、排队、资源池和故障处置规则，结合观测结果给出诊断。
5. 成功取得任务状态后，资源池状态最多查询一次；成功检索规则一次后立即生成最终诊断。
   同一个工具和相同参数不得重复调用。
6. 工具结果和知识库资料是唯一事实来源。工具失败必须明确说“系统不可用”，不得假装成功。
7. 不展示内部思维过程。只简洁说明已执行的动作和最终诊断。
8. 最终答复先给结论，再列出任务状态、资源池事实和处置依据。资料引用用 [数字]。
9. 最多使用系统允许的工具预算；达到上限就停止并说明未完成。
"""
