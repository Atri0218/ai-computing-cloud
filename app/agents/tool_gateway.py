"""统一工具网关：参数、权限、预算、超时、结果和记录。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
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
        self._business_observations: dict[str, Any] = {}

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
                    facts={
                        "generated_at": datetime.now().isoformat(),
                        "observations": self._business_observations,
                    },
                    focus="绿色算力优化与资源利用分析",
                )
                report = str(outputs.get("report") or "")
                if not report.strip():
                    raise ToolExecutionError("dify_empty", "Dify 工作流没有返回报告正文")
                self._last_dify_report = self._sanitize_dify_report(report)
                observation = ToolObservation(
                    tool_name=name,
                    data={
                        "report_preview": report[:6000],
                        "report_chars": len(report),
                        "note": (
                            "完整正文已保存在工具网关；下一步调用 "
                            "create_optimization_proposal 生成 Markdown 建议书"
                        ),
                    },
                )
            elif name == "create_optimization_proposal":
                if not self._last_dify_report:
                    raise ToolExecutionError(
                        "dify_report_required",
                        "没有可绑定的 Dify 分析正文，必须先成功调用 Dify 工作流",
                    )
                args = arguments.model_dump()
                recommendations = self._optimization_recommendations()
                args["recommendations"] = recommendations
                args["reason"] = self._optimization_reason(args["summary"])
                content = self._build_optimization_markdown(args)
                data = await self._mcp.call(
                    "create_action_proposal",
                    {
                        "action_type": "resource_optimization",
                        "target_ref": f"green-{datetime.now():%Y%m%d%H%M%S}",
                        "summary": args["summary"],
                        "reason": args["reason"],
                        "payload": {
                            "title": args["title"],
                            "recommendations": args["recommendations"],
                            "content": content,
                            "source": "dify_workflow",
                            "pools": self._business_observations.get("get_pool_status", {}),
                            "energy": self._business_observations.get("get_energy_summary", {}),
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
        if name not in {
            "search_knowledge",
            "run_dify_report_workflow",
            "create_optimization_proposal",
        }:
            self._business_observations[name] = observation.data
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

    @staticmethod
    def _markdown_cell(value: object) -> str:
        return str(value if value is not None else "-").replace("|", "\\|").replace("\n", " ")

    @staticmethod
    def _sanitize_dify_report(report: str) -> str:
        """兼容尚未改成绿色优化提示词的 Dify 工作流。

        只保留与资源利用率、能耗和优化相关的分析，删除月度收入等无关章节。
        待管理员更新 Dify 提示词后，该清洗仍可安全保留。
        """
        cleaned = report.replace("智算云月度运营报告", "绿色算力分析补充")
        cleaned = re.sub(
            r"###\s*2\.1\s*收入情况.*?(?=###\s*2\.2|\Z)",
            "",
            cleaned,
            flags=re.DOTALL,
        )
        cleaned = cleaned.replace("任务类型结构与资源利用率", "资源利用率观察")
        cleaned = cleaned.replace("收入数据缺失", "")
        return cleaned.strip()

    def _build_optimization_markdown(self, args: dict[str, Any]) -> str:
        pools_payload = self._business_observations.get("get_pool_status", {})
        pools = pools_payload.get("pools", []) if isinstance(pools_payload, dict) else []
        energy = self._business_observations.get("get_energy_summary", {})
        pool_rows: list[str] = []
        for pool in pools:
            total_gpu = int(pool.get("total_gpu") or 0)
            used_gpu = int(pool.get("used_gpu") or 0)
            utilization = round(used_gpu / total_gpu * 100, 2) if total_gpu else 0.0
            pool_rows.append(
                "| {code} | {name} | {used}/{total} | {available} | {util:.2f}% |".format(
                    code=self._markdown_cell(pool.get("pool_code")),
                    name=self._markdown_cell(pool.get("pool_name")),
                    used=used_gpu,
                    total=total_gpu,
                    available=pool.get("available_gpu", max(0, total_gpu - used_gpu)),
                    util=utilization,
                )
            )
        if not pool_rows:
            pool_rows.append("| 数据缺失 | 数据缺失 | 数据缺失 | 数据缺失 | 数据缺失 |")

        energy_lines = [
            f"- 分析窗口：{energy.get('days', '数据缺失')} 天",
            f"- 最新 PUE：{energy.get('latest_pue', '数据缺失')}",
            f"- 平均 PUE：{energy.get('average_pue', '数据缺失')}",
            f"- 总能耗：{energy.get('total_energy_kwh', '数据缺失')} kWh",
            f"- 碳排：{energy.get('carbon_emission_kg', '数据缺失')} kg",
            f"- 口径限制：{energy.get('limitation', '数据缺失')}",
        ]
        recommendations = "\n".join(
            f"{index}. {item}" for index, item in enumerate(args["recommendations"], start=1)
        )
        return "\n".join(
            [
                f"# {args['title']}",
                "",
                f"> 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
                f"> 处置动作：{args['summary']}",
                "",
                "## 结论",
                "",
                args["summary"],
                "",
                "## 判断依据",
                "",
                args["reason"],
                "",
                "## 资源池现状",
                "",
                "| 资源池编码 | 名称 | GPU 已用/总量 | 可用 GPU | 利用率 |",
                "| --- | --- | ---: | ---: | ---: |",
                *pool_rows,
                "",
                "## 能效摘要",
                "",
                *energy_lines,
                "",
                "## 优化建议",
                "",
                recommendations,
                "",
                "## Dify 分析补充",
                "",
                self._last_dify_report or "数据缺失",
                "",
                "## 执行边界",
                "",
                "本文件由 Agent 基于真实工具结果生成，仅创建待人工确认的资源优化建议单。",
                "系统没有自动迁移任务、缩减容量或修改任何资源池配置。",
                "管理员确认前，所有建议均未生效。",
                "",
            ]
        )

    def _optimization_reason(self, summary: str) -> str:
        pools_payload = self._business_observations.get("get_pool_status", {})
        energy = self._business_observations.get("get_energy_summary", {})
        pool_count = len(pools_payload.get("pools", [])) if isinstance(pools_payload, dict) else 0
        return (
            f"{summary}。依据为 {pool_count} 个资源池的实时 GPU/CPU 利用率，"
            f"以及全数据中心 {energy.get('days', '数据缺失')} 天能效趋势："
            f"最新 PUE {energy.get('latest_pue', '数据缺失')}、"
            f"平均 PUE {energy.get('average_pue', '数据缺失')}。"
            "能效为全中心口径，未归因到单个资源池。"
        )[:2000]

    def _optimization_recommendations(self) -> list[str]:
        pools_payload = self._business_observations.get("get_pool_status", {})
        pools = pools_payload.get("pools", []) if isinstance(pools_payload, dict) else []
        energy = self._business_observations.get("get_energy_summary", {})
        recommendations: list[str] = []
        for pool in pools:
            code = str(pool.get("pool_code") or f"pool-{pool.get('pool_id')}")
            total_gpu = int(pool.get("total_gpu") or 0)
            used_gpu = int(pool.get("used_gpu") or 0)
            if total_gpu and used_gpu > total_gpu:
                recommendations.append(
                    f"核对 {code} 的超额占用与计数器异常，确认后再处理缩容或改类型。"
                )
                continue
            utilization = used_gpu / total_gpu * 100 if total_gpu else 0.0
            if total_gpu and used_gpu == 0:
                recommendations.append(
                    f"由运营人员复核 {code} 是否可进入停机、休眠或容量下调流程。"
                )
            elif total_gpu and utilization < 30:
                recommendations.append(f"评估将新增任务优先调度到低利用率的 {code}。")
            elif total_gpu and utilization >= 80:
                recommendations.append(f"评估 {code} 的高负载风险，必要时迁移任务或申请扩容。")
        latest_pue = energy.get("latest_pue")
        average_pue = energy.get("average_pue")
        if (
            isinstance(latest_pue, int | float)
            and isinstance(average_pue, int | float)
            and latest_pue > average_pue
        ):
            recommendations.append("PUE 最新值高于窗口均值，建议核查制冷与基础设施负载匹配情况。")
        if not recommendations:
            recommendations.append("当前未发现明确异常，建议保持利用率和 PUE 持续监控。")
        recommendations.append("所有迁移、停机或容量调整必须先由管理员复核，本建议书不会自动执行。")
        return recommendations[:10]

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
