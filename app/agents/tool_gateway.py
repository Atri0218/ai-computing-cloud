"""统一工具网关：参数、权限、预算、超时、结果和记录。"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from pydantic import ValidationError

from app.agents.contracts import (
    RunBudget,
    RunContext,
    StepSink,
    ToolExecutionError,
    ToolObservation,
)
from app.agents.dify_client import DifyClient
from app.agents.mcp_client import McpToolClient
from app.agents.tool_specs import (
    KNOWLEDGE_SCOPES,
    TOOL_ALLOWLISTS,
    TOOL_SPECS,
)
from app.core.config import settings
from app.services.kb import KbService
from app.services.kb_llm import Reference, build_context


class ToolGateway:
    """Agent 唯一允许执行工具的入口。"""

    def __init__(
        self,
        *,
        kb: KbService,
        context: RunContext,
        budget: RunBudget,
        sink: StepSink,
        scope: str,
        mcp_client: McpToolClient | None = None,
        dify_client: DifyClient | None = None,
        knowledge_enabled: bool = True,
    ) -> None:
        if scope not in TOOL_ALLOWLISTS:
            raise ValueError(f"未登记的 Skill 工具范围: {scope}")
        if scope not in KNOWLEDGE_SCOPES:
            raise ValueError(f"Skill {scope} 缺少独立知识范围")
        self._kb = kb
        self._context = context
        self._budget = budget
        self._sink = sink
        self._scope = scope
        self._mcp = mcp_client or McpToolClient(context.access_token)
        self._dify = dify_client or DifyClient()
        self._knowledge_enabled = knowledge_enabled
        self._successful_calls: set[str] = set()
        self._last_dify_report: str | None = None

    @property
    def allowlist(self) -> frozenset[str]:
        allowed = TOOL_ALLOWLISTS[self._scope]
        if not self._knowledge_enabled:
            allowed = allowed - {"search_knowledge"}
        return allowed

    @property
    def role(self) -> str:
        return self._context.role

    def switch_scope(self, scope: str) -> None:
        """Router 在模型完成路由后切换 Skill 白名单。"""
        if scope not in TOOL_ALLOWLISTS:
            raise ToolExecutionError("unknown_skill", f"未知的路由 Skill：{scope}")
        self._scope = scope

    async def execute(self, name: str, raw_arguments: dict[str, Any]) -> ToolObservation:
        self._budget.check_deadline(settings.agent_run_timeout_seconds)
        if name not in self.allowlist:
            raise ToolExecutionError("tool_permission_denied", f"当前 Skill 无权调用工具 {name}")
        spec = TOOL_SPECS.get(name)
        if spec is None:
            raise ToolExecutionError("unknown_tool", f"未登记的工具：{name}")
        # 预算在参数校验之前扣：模型反复生成缺参调用也必须计入工具尝试，
        # 否则“最多 5 次”可以被无效参数绕过。
        self._budget.consume_tool()
        started = time.perf_counter()
        await self._sink.emit(
            kind="tool_call",
            node=self._scope,
            tool_name=name,
            arguments=raw_arguments,
            detail=f"模型选择调用 {name}",
        )
        try:
            arguments = spec.args_model.model_validate(raw_arguments)
        except ValidationError as exc:
            missing = [
                ".".join(str(item) for item in error["loc"])
                for error in exc.errors()
                if error["type"] == "missing"
            ]
            suffix = f"，缺少参数：{', '.join(missing)}" if missing else ""
            message = f"工具 {name} 参数校验失败{suffix}"
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            await self._sink.emit(
                kind="tool_result",
                node=self._scope,
                tool_name=name,
                result={"error": message},
                success=False,
                elapsed_ms=elapsed_ms,
                error_code="invalid_tool_arguments",
                error_message=message,
                detail="参数校验失败，工具未执行",
            )
            raise ToolExecutionError("invalid_tool_arguments", message) from exc

        signature = json.dumps(
            {"tool": name, "arguments": arguments.model_dump(mode="json")},
            ensure_ascii=False,
            sort_keys=True,
        )
        if signature in self._successful_calls:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            message = f"工具 {name} 已用相同参数成功调用过，请直接使用已有结果，不要重复查询"
            await self._sink.emit(
                kind="tool_result",
                node=self._scope,
                tool_name=name,
                result={"error": message},
                success=False,
                elapsed_ms=elapsed_ms,
                error_code="duplicate_tool_call",
                error_message=message,
                detail="重复调用已拒绝，未再次访问外部系统",
            )
            raise ToolExecutionError("duplicate_tool_call", message)

        try:
            if spec.source == "mcp":
                if name == "create_action_proposal":
                    data = await self._mcp.call(
                        name,
                        arguments.model_dump(),
                        extra_headers={
                            "X-Agent-Scope": self._scope,
                            "X-Trace-ID": self._context.trace_id,
                        },
                    )
                else:
                    data = await self._mcp.call(name, arguments.model_dump())
                observation = ToolObservation(
                    tool_name=name,
                    data=data if isinstance(data, dict) else {"value": data},
                )
            elif name == "search_knowledge":
                observation = await self._search_knowledge(arguments.model_dump())
            elif name == "run_dify_report_workflow":
                outputs = await self._dify.run_monthly_report(
                    facts=arguments.model_dump()["facts"],
                    focus=arguments.model_dump()["focus"],
                )
                report = str(outputs.get("report") or "")
                if "交接" in str(arguments.model_dump()["focus"]):
                    report = report.replace(
                        "# 智算云月度运营报告",
                        "# 智算云值班交接报告",
                        1,
                    )
                    report = report.replace(
                        "**收入数据缺失**，**任务类型结构数据缺失**。",
                        "",
                    )
                    for section in ("收入情况", "任务类型结构"):
                        report = re.sub(
                            rf"##\s*\d+\.\s*{section}.*?(?=##\s*\d+\.|\Z)",
                            "",
                            report,
                            flags=re.DOTALL,
                        )
                self._last_dify_report = report
                observation = ToolObservation(
                    tool_name=name,
                    data={
                        "report_preview": report[:6000],
                        "report_chars": len(report),
                        "note": (
                            "完整正文已保存在工具网关；下一步调用 "
                            "create_handover_proposal 创建交接单"
                        ),
                    },
                )
            elif name == "create_handover_proposal":
                if not self._last_dify_report:
                    raise ToolExecutionError(
                        "dify_report_required",
                        "没有可绑定的 Dify 交接正文，必须先成功调用 Dify 工作流",
                    )
                args = arguments.model_dump()
                data = await self._mcp.call(
                    "create_action_proposal",
                    {
                        "action_type": "shift_handover",
                        "target_ref": args["shift"],
                        "summary": args["summary"],
                        "reason": args["reason"],
                        "payload": {
                            "shift": args["shift"],
                            "todos": args["todos"],
                            "content": self._last_dify_report,
                            "source": "dify_workflow",
                        },
                    },
                    extra_headers={
                        "X-Agent-Scope": self._scope,
                        "X-Trace-ID": self._context.trace_id,
                    },
                )
                observation = ToolObservation(
                    tool_name=name,
                    data=data if isinstance(data, dict) else {"value": data},
                )
            else:
                raise ToolExecutionError("unknown_tool", f"工具 {name} 没有执行器")
        except ToolExecutionError as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            await self._sink.emit(
                kind="tool_result",
                node=self._scope,
                tool_name=name,
                result={"error": exc.message},
                success=False,
                elapsed_ms=elapsed_ms,
                error_code=exc.code,
                error_message=exc.message,
                detail="工具失败，结果未伪造",
            )
            raise
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        observation.elapsed_ms = elapsed_ms
        self._successful_calls.add(signature)
        await self._sink.emit(
            kind="tool_result",
            node=self._scope,
            tool_name=name,
            result=observation.data,
            success=True,
            elapsed_ms=elapsed_ms,
            detail=f"{name} 返回真实结果",
        )
        return observation

    async def _search_knowledge(self, arguments: dict[str, Any]) -> ToolObservation:
        query = str(arguments["query"])
        top_k = int(arguments.get("top_k") or self._context.top_k)
        fetch_k = min(settings.kb_max_top_k, max(top_k * 4, top_k))
        hits, names = await self._kb.retrieve(query, fetch_k, None)
        prefixes = KNOWLEDGE_SCOPES[self._scope]
        scoped = []
        for hit in hits:
            document_name = names.get(hit.document_id)
            if document_name and any(document_name.startswith(prefix) for prefix in prefixes):
                scoped.append((hit, document_name))
            if len(scoped) >= top_k:
                break
        if not scoped:
            return ToolObservation(
                tool_name="search_knowledge",
                data={
                    "query": query,
                    "scope": self._scope,
                    "context": "",
                    "note": "该 Skill 的知识范围内没有检索到相关资料",
                    "instruction": "RAG 已调用一次；不要更换 query 重复检索，按现有事实继续。",
                },
            )
        references: list[Reference] = []
        citations: list[dict[str, Any]] = []
        for index, (hit, document_name) in enumerate(scoped, start=1):
            references.append(
                Reference(
                    no=index,
                    document_name=document_name,
                    text=hit.text,
                    page_no=hit.page_no,
                    section_title=hit.section_title,
                )
            )
            citations.append(
                {
                    "ref_no": index,
                    "chunk_id": hit.chunk_id,
                    "document_id": hit.document_id,
                    "document_name": document_name,
                    "chunk_index": hit.chunk_index,
                    "page_no": hit.page_no,
                    "section_title": hit.section_title,
                    "similarity": round(hit.similarity, 4),
                    "keyword_score": getattr(hit, "keyword_score", None),
                    "vector_rank": getattr(hit, "vector_rank", None),
                    "keyword_rank": getattr(hit, "keyword_rank", None),
                    "rrf_score": round(getattr(hit, "rrf_score", 0.0), 8),
                }
            )
        scoped_hits = [hit for hit, _ in scoped]
        retrieval_trace = [
            {
                "ref_no": index,
                "chunk_id": hit.chunk_id,
                "document_id": hit.document_id,
                "document_name": names.get(hit.document_id),
                "vector_rank": getattr(hit, "vector_rank", None),
                "keyword_rank": getattr(hit, "keyword_rank", None),
                "rrf_score": round(getattr(hit, "rrf_score", 0.0), 8),
            }
            for index, hit in enumerate(scoped_hits, start=1)
        ]
        return ToolObservation(
            tool_name="search_knowledge",
            data={
                "query": query,
                "scope": self._scope,
                "context": build_context(references),
                "retrieval_mode": settings.kb_retrieval_mode,
                "retrieval": retrieval_trace,
                "instruction": "RAG 已调用一次；不要更换 query 重复检索，使用本结果继续下一步。",
            },
            citations=citations,
        )
