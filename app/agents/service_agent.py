"""Agent 1：ReAct 任务保障助手。"""

from __future__ import annotations

from app.agents.contracts import AgentExecutionResult, RunBudget, RunContext, StepSink
from app.agents.react_engine import SERVICE_REACT_PROMPT, ReActEngine
from app.agents.tool_gateway import ToolGateway
from app.services.kb import KbService
from app.services.kb_llm import LlmClient


class ServiceAgent:
    key = "service"
    architecture = "react"

    def __init__(
        self,
        *,
        llm: LlmClient,
        kb: KbService,
        context: RunContext,
        budget: RunBudget,
        sink: StepSink,
        gateway: ToolGateway | None = None,
        system_prompt: str | None = None,
        knowledge_enabled: bool = True,
    ) -> None:
        gateway = gateway or ToolGateway(
            kb=kb,
            context=context,
            budget=budget,
            sink=sink,
            scope="service",
            knowledge_enabled=knowledge_enabled,
        )
        self._engine = ReActEngine(model=llm, gateway=gateway, budget=budget)
        self._system_prompt = system_prompt

    async def run(self, question: str) -> AgentExecutionResult:
        return await self._engine.run(
            system_prompt=self._system_prompt or SERVICE_REACT_PROMPT,
            question=question,
        )
