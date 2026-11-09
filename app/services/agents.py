"""Agent 业务服务：鉴权、运行、记录与查询。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from langsmith import traceable
from langsmith.run_helpers import get_current_run_tree

from app.agents.alert_agent import AlertClosureAgent
from app.agents.catalog import AGENTS, available_agents
from app.agents.contracts import RunBudget, RunContext
from app.agents.recorder import DatabaseStepSink, finish_run
from app.agents.router_agent import RouterAgent
from app.agents.service_agent import ServiceAgent
from app.agents.tracing import configure_langsmith
from app.core.config import settings
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import NotFoundError, PermissionDeniedError
from app.models.agent_run import AgentRun
from app.models.agent_step import AgentStep
from app.models.user import User
from app.schemas.agent import AgentInfo, AgentRunIn, AgentRunOut, AgentRunPage, AgentStepOut
from app.services.agent_platform import AgentPlatformService
from app.services.kb import KbService
from app.services.kb_llm import LlmClient

RunStartedCallback = Callable[[AgentRun], Awaitable[None]]
RunStepCallback = Callable[[AgentStep], Awaitable[None]]


def _trace_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    payload = inputs.get("payload")
    return {
        "agent_key": inputs.get("agent_key"),
        "question": getattr(payload, "question", None),
        "trace_id": inputs.get("trace_id"),
        "role": getattr(inputs.get("user"), "role", None),
    }


class AgentService:
    def __init__(
        self,
        uow: UnitOfWork,
        *,
        kb: KbService,
        llm: LlmClient | None = None,
    ) -> None:
        self._uow = uow
        self._kb = kb
        self._llm_override = llm

    def list_agents(self, user: User) -> list[AgentInfo]:
        return available_agents(user.role)

    def assert_can_run(self, agent_key: str, user: User) -> AgentInfo:
        """在发送 SSE 响应头之前完成 Agent 存在性与角色权限校验。"""
        agent_info = AGENTS.get(agent_key)
        if agent_info is None:
            raise NotFoundError("Agent")
        if user.role not in agent_info.roles:
            raise PermissionDeniedError("当前角色无权使用该 Agent")
        return agent_info

    @traceable(name="agent_run", run_type="chain", process_inputs=_trace_inputs)
    async def run(
        self,
        agent_key: str,
        payload: AgentRunIn,
        user: User,
        access_token: str,
        trace_id: str,
        *,
        on_started: RunStartedCallback | None = None,
        on_step: RunStepCallback | None = None,
    ) -> AgentRunOut:
        configure_langsmith()
        agent_info = self.assert_can_run(agent_key, user)
        run = await self._uow.agent_runs.add(
            AgentRun(
                user_id=user.id,
                agent_key=agent_key,
                architecture=agent_info.architecture,
                question=payload.question,
                status="running",
                trace_id=trace_id,
                started_at=datetime.now(),
                trace_enabled=settings.langsmith_tracing,
            )
        )
        await self._uow.commit()
        if on_started is not None:
            await on_started(run)
        sink = DatabaseStepSink(self._uow, run, on_step=on_step)
        budget = RunBudget(
            max_tool_calls=settings.agent_max_tool_calls,
            max_replans=settings.agent_max_replans,
        )
        context = RunContext(
            user_id=user.id,
            role=user.role,
            access_token=access_token,
            trace_id=trace_id,
            top_k=payload.top_k,
        )
        try:
            if self._llm_override is None:
                llm, agent_config, knowledge_enabled = await AgentPlatformService(
                    self._uow
                ).runtime_config(agent_key)
                system_prompt = agent_config.system_prompt
            else:
                llm = self._llm_override
                system_prompt = None
                knowledge_enabled = True
            if agent_key == "job":
                executor = ServiceAgent(
                    llm=llm,
                    kb=self._kb,
                    context=context,
                    budget=budget,
                    sink=sink,
                    system_prompt=system_prompt,
                    knowledge_enabled=knowledge_enabled,
                )
                result = await executor.run(payload.question)
            elif agent_key == "alert":
                executor = AlertClosureAgent(
                    llm=llm,
                    kb=self._kb,
                    context=context,
                    budget=budget,
                    sink=sink,
                    business_prompt=system_prompt,
                    knowledge_enabled=knowledge_enabled,
                )
                result = await executor.run(payload.question)
            elif agent_key == "operations":
                executor = RouterAgent(
                    llm=llm,
                    kb=self._kb,
                    context=context,
                    budget=budget,
                    sink=sink,
                    business_prompt=system_prompt,
                    knowledge_enabled=knowledge_enabled,
                )
                result = await executor.run(
                    payload.question,
                    skill_hint=payload.skill_hint,
                )
            else:
                raise NotFoundError("Agent")
        except asyncio.CancelledError:
            await self._fail_run(
                run,
                budget,
                "stream_cancelled",
                "客户端已断开，本次 Agent 执行停止，未把未完成结果当作成功",
            )
            raise
        except PermissionError as exc:
            await self._fail_run(run, budget, "permission_denied", str(exc))
            raise PermissionDeniedError(str(exc)) from exc
        except Exception as exc:
            await self._fail_run(
                run,
                budget,
                type(exc).__name__,
                f"Agent 执行失败：{exc}",
            )
            raise

        run.tool_call_count = budget.tool_calls
        run.replan_count = budget.replans
        if settings.langsmith_tracing:
            current_trace = get_current_run_tree()
            if current_trace is not None:
                run.trace_id = str(current_trace.trace_id)
        await finish_run(
            self._uow,
            run,
            status=result.status,
            answer=result.answer,
            stop_reason=result.stop_reason,
            route_skill=result.route_skill,
            plan=result.plan,
            citations=result.citations,
            error_code=result.error_code,
            error_message=None if result.status != "stopped" else result.answer[:512],
        )
        await sink.emit(
            kind="final",
            node="finish",
            result={
                "status": result.status,
                "stop_reason": result.stop_reason,
                "tool_call_count": budget.tool_calls,
            },
            success=result.status == "succeeded",
            detail=result.answer,
        )
        return await self.get_run(run.id, user_id=user.id)

    async def _fail_run(
        self,
        run: AgentRun,
        budget: RunBudget,
        code: str,
        message: str,
    ) -> None:
        run.tool_call_count = budget.tool_calls
        run.replan_count = budget.replans
        await finish_run(
            self._uow,
            run,
            status="failed",
            answer=None,
            stop_reason="failed",
            error_code=code,
            error_message=message[:512],
        )
        await self._uow.commit()

    async def get_run(self, run_id: int, *, user_id: int) -> AgentRunOut:
        run = await self._uow.agent_runs.get_owned(run_id, user_id)
        if run is None:
            raise NotFoundError("Agent 运行", run_id)
        steps = await self._uow.agent_steps.list_for_run(run.id)
        return self._to_out(run, steps)

    async def list_runs(
        self,
        pagination: PaginationParams,
        *,
        user_id: int,
    ) -> AgentRunPage:
        rows, total = await self._uow.agent_runs.paginate(
            filters={"user_id": user_id},
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        items = []
        for row in rows:
            steps = await self._uow.agent_steps.list_for_run(row.id)
            items.append(self._to_out(row, steps))
        return AgentRunPage(
            items=items,
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    @staticmethod
    def _to_out(run: AgentRun, steps: list[AgentStep]) -> AgentRunOut:
        return AgentRunOut(
            id=run.id,
            agent_key=run.agent_key,
            architecture=run.architecture,
            question=run.question,
            status=run.status,
            route_skill=run.route_skill,
            plan=run.plan,
            final_answer=run.final_answer,
            citations=run.citations,
            trace_id=run.trace_id,
            tool_call_count=run.tool_call_count,
            replan_count=run.replan_count,
            stop_reason=run.stop_reason,
            error_code=run.error_code,
            error_message=run.error_message,
            started_at=run.started_at,
            finished_at=run.finished_at,
            created_at=run.created_at,
            steps=[AgentStepOut.model_validate(step) for step in steps],
        )
