"""Agent 动作提议、人工确认、真实执行与结果验证。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import (
    BusinessValidationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.models.agent_action import AgentAction
from app.models.user import User
from app.schemas.agent import AgentActionOut, AgentActionProposalIn
from app.schemas.alert import AlertHandleIn
from app.schemas.alert_report import AlertReportRejectIn, AlertReportTriageIn
from app.schemas.common import Page
from app.schemas.job import JobHoldIn, JobMigrateIn
from app.services.alert import AlertService
from app.services.alert_report import AlertReportService
from app.services.compute_job import ComputeJobService

CONFIRMATION_MINUTES = 10

ACTION_AGENT: dict[str, str] = {
    "job_cancel": "job",
    "job_priority": "job",
    "job_hold": "job",
    "job_resume": "job",
    "job_migrate": "job",
    "alert_report_reject": "alert",
    "alert_report_triage": "alert",
    "alert_resolve": "alert",
    "capacity_request": "operations",
    "reconciliation_ticket": "operations",
    "resource_optimization": "operations",
    "shift_handover": "operations",
}

ACTION_SKILL: dict[str, str] = {
    "job_cancel": "task_disposition",
    "job_priority": "task_disposition",
    "job_hold": "task_disposition",
    "job_resume": "task_disposition",
    "job_migrate": "task_disposition",
    "alert_report_reject": "alert_closure",
    "alert_report_triage": "alert_closure",
    "alert_resolve": "alert_closure",
    "capacity_request": "capacity_action",
    "reconciliation_ticket": "reconciliation",
    "resource_optimization": "green_optimization",
    "shift_handover": "handover",
}

ACTION_ROLES: dict[str, frozenset[str]] = {
    "job_cancel": frozenset({"admin", "operator", "scheduler", "customer"}),
    "job_priority": frozenset({"admin", "operator", "scheduler"}),
    "job_hold": frozenset({"admin", "operator", "scheduler"}),
    "job_resume": frozenset({"admin", "operator", "scheduler"}),
    "job_migrate": frozenset({"admin", "operator", "scheduler"}),
    "alert_report_reject": frozenset({"admin", "operator"}),
    "alert_report_triage": frozenset({"admin", "operator"}),
    "alert_resolve": frozenset({"admin", "operator"}),
    "capacity_request": frozenset({"admin", "operator"}),
    "reconciliation_ticket": frozenset({"admin", "operator"}),
    "resource_optimization": frozenset({"admin", "operator"}),
    "shift_handover": frozenset({"admin", "operator"}),
}

SCOPE_ACTIONS: dict[str, frozenset[str]] = {
    "job": frozenset({"job_cancel", "job_priority", "job_hold", "job_resume", "job_migrate"}),
    "alert": frozenset({"alert_report_reject", "alert_report_triage", "alert_resolve"}),
    "capacity_action": frozenset({"capacity_request"}),
    "reconciliation": frozenset({"reconciliation_ticket"}),
    "green_optimization": frozenset({"resource_optimization"}),
    # 保留历史值班交接单的读取与确认兼容；新 Router 不再暴露该 Skill。
    "handover": frozenset({"shift_handover"}),
}


def _target_id(target_ref: str) -> int:
    raw = target_ref.strip()
    if ":" in raw:
        raw = raw.rsplit(":", 1)[1]
    try:
        return int(raw)
    except ValueError as exc:
        raise BusinessValidationError("目标编号必须是真实业务 ID") from exc


def _action_no() -> str:
    return f"ACT{datetime.now():%Y%m%d}{uuid.uuid4().hex[:8].upper()}"


class AgentActionService:
    """动作状态机与真实业务执行的唯一入口。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def propose(
        self,
        payload: AgentActionProposalIn,
        *,
        user: User,
        scope: str,
        trace_id: str | None,
    ) -> AgentActionOut:
        if payload.action_type not in ACTION_AGENT:
            raise BusinessValidationError("未登记的 Agent 动作")
        if payload.action_type not in SCOPE_ACTIONS.get(scope, frozenset()):
            raise PermissionDeniedError("当前 Agent Skill 无权创建该动作")
        if user.role not in ACTION_ROLES[payload.action_type]:
            raise PermissionDeniedError("当前角色无权提出该业务动作")

        target_type, target_id = await self._validate_target(payload, user)
        existing = await self._uow.agent_actions.find_pending(
            requested_by=user.id,
            action_type=payload.action_type,
            target_ref=payload.target_ref,
        )
        if existing is not None and existing.confirmation_expires_at > datetime.now():
            return AgentActionOut.model_validate(existing)

        action = await self._uow.agent_actions.add(
            AgentAction(
                action_no=_action_no(),
                agent_key=ACTION_AGENT[payload.action_type],
                skill_key=ACTION_SKILL[payload.action_type],
                action_type=payload.action_type,
                target_type=target_type,
                target_id=target_id,
                target_ref=payload.target_ref,
                summary=payload.summary,
                reason=payload.reason,
                payload=payload.payload,
                status="pending_confirmation",
                requested_by=user.id,
                trace_id=trace_id,
                confirmation_expires_at=datetime.now() + timedelta(minutes=CONFIRMATION_MINUTES),
            )
        )
        await self._uow.commit()
        return AgentActionOut.model_validate(action)

    async def confirm(
        self,
        action_id: int,
        *,
        action_no: str,
        user: User,
    ) -> AgentActionOut:
        action = await self._get_owned(action_id, user.id)
        if action.action_no != action_no:
            raise ConflictError("处置单号不匹配，拒绝执行")
        if action.status != "pending_confirmation":
            raise ConflictError(f"处置单当前状态为 {action.status}，不能重复执行")
        if action.confirmation_expires_at <= datetime.now():
            action.status = "expired"
            await self._uow.commit()
            raise ConflictError("处置单确认已过期，请重新让 Agent 生成")
        if user.role not in ACTION_ROLES[action.action_type]:
            raise PermissionDeniedError("当前角色无权确认该业务动作")

        # 先持久化 executing，确保执行过程中崩溃时不会再次被当成待确认动作执行。
        action.status = "executing"
        action.confirmed_by = user.id
        action.confirmed_at = datetime.now()
        await self._uow.commit()
        try:
            result = await self._execute(action, user)
            action.status = (
                "submitted"
                if action.action_type
                in {
                    "capacity_request",
                    "reconciliation_ticket",
                    "resource_optimization",
                    "shift_handover",
                }
                else "succeeded"
            )
            action.result = result
            action.executed_at = datetime.now()
            action.verification = await self._verify(action)
            action.error_message = None
            await self._uow.commit()
            return AgentActionOut.model_validate(action)
        except Exception as exc:
            action.status = "failed"
            action.error_message = f"{type(exc).__name__}: {exc}"[:512]
            action.executed_at = datetime.now()
            await self._uow.commit()
            raise

    async def reject(self, action_id: int, *, action_no: str, user: User) -> AgentActionOut:
        action = await self._get_owned(action_id, user.id)
        if action.action_no != action_no:
            raise ConflictError("处置单号不匹配，拒绝撤销")
        if action.status != "pending_confirmation":
            raise ConflictError(f"处置单当前状态为 {action.status}，不能撤销")
        action.status = "rejected"
        await self._uow.commit()
        return AgentActionOut.model_validate(action)

    async def get_markdown_document(
        self,
        action_id: int,
        *,
        user: User,
    ) -> tuple[str, str]:
        action = await self._get_owned(action_id, user.id)
        if action.action_type not in {"resource_optimization", "shift_handover"}:
            raise NotFoundError("Markdown 文档")
        content = action.payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise NotFoundError("Markdown 文档")
        return f"{action.action_no}.md", content

    async def list_pending(self, *, user: User) -> list[AgentActionOut]:
        rows = await self._uow.agent_actions.list_all(
            filters={"requested_by": user.id, "status": "pending_confirmation"},
            order_by="-id",
            limit=50,
        )
        await self._expire_rows(rows)
        return [AgentActionOut.model_validate(row) for row in rows]

    async def list_actions(
        self,
        pagination: PaginationParams,
        *,
        user: User,
        status: str | None = None,
    ) -> Page[AgentActionOut]:
        rows, total = await self._uow.agent_actions.paginate(
            filters={"requested_by": user.id, "status": status},
            offset=pagination.offset,
            limit=pagination.page_size,
            order_by="-id",
        )
        await self._expire_rows(rows)
        return Page[AgentActionOut](
            items=[AgentActionOut.model_validate(row) for row in rows],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def _expire_rows(self, rows: list[AgentAction]) -> None:
        changed = False
        now = datetime.now()
        for row in rows:
            if row.status == "pending_confirmation" and row.confirmation_expires_at <= now:
                row.status = "expired"
                changed = True
        if changed:
            await self._uow.commit()

    async def _get_owned(self, action_id: int, user_id: int) -> AgentAction:
        action = await self._uow.agent_actions.get_owned(action_id, user_id)
        if action is None:
            raise NotFoundError("Agent 处置单", action_id)
        return action

    async def _validate_target(
        self,
        payload: AgentActionProposalIn,
        user: User,
    ) -> tuple[str, int | None]:
        action_type = payload.action_type
        if action_type in {
            "job_cancel",
            "job_priority",
            "job_hold",
            "job_resume",
            "job_migrate",
            "reconciliation_ticket",
        }:
            job = await self._uow.jobs.get_by_job_no(payload.target_ref)
            if job is None:
                raise NotFoundError("任务")
            if user.role == "customer" and job.customer_id != user.id:
                raise NotFoundError("任务")
            if action_type == "job_priority":
                if job.status != "queued":
                    raise ConflictError("只有排队中的任务可以调整优先级")
                priority = payload.payload.get("priority")
                if not isinstance(priority, int) or priority not in {1, 2, 3}:
                    raise BusinessValidationError("调整优先级必须在 payload.priority 提供 1/2/3")
            if action_type == "job_hold":
                if job.queue_hold:
                    raise ConflictError("任务已暂停调度")
                if job.status not in {"queued", "running"}:
                    raise ConflictError("只有排队中或运行中任务可以暂停调度")
                reason = payload.payload.get("reason")
                if not isinstance(reason, str) or len(reason.strip()) < 2:
                    raise BusinessValidationError("暂停调度必须在 payload.reason 说明原因")
            if action_type == "job_resume" and (job.status != "queued" or not job.queue_hold):
                raise ConflictError("只有暂停调度的排队任务可以恢复")
            if action_type == "job_migrate":
                if job.status != "queued" or not job.queue_hold:
                    raise ConflictError("只有暂停调度的排队任务可以迁移资源池")
                target_pool_id = payload.payload.get("target_pool_id")
                if not isinstance(target_pool_id, int) or target_pool_id <= 0:
                    raise BusinessValidationError(
                        "迁移资源池必须在 payload.target_pool_id 指定目标池"
                    )
                if target_pool_id == job.pool_id:
                    raise ConflictError("目标资源池与当前资源池相同")
                target_pool = await self._uow.pools.get(target_pool_id)
                if target_pool is None or target_pool.status != "active":
                    raise NotFoundError("可用目标资源池", target_pool_id)
            return "job", job.id

        if action_type in {"alert_report_reject", "alert_report_triage"}:
            report_id = _target_id(payload.target_ref)
            report = await self._uow.alert_reports.get_or_raise(report_id, "报障")
            if report.status != "pending":
                raise ConflictError(f"报障已处理({report.status})，不能重复分诊")
            if action_type == "alert_report_triage":
                device_id = payload.payload.get("device_id")
                if not isinstance(device_id, int) or device_id <= 0:
                    raise BusinessValidationError("转告警必须在 payload.device_id 指定真实设备")
                if await self._uow.devices.get(device_id) is None:
                    raise NotFoundError("设备", device_id)
                if payload.payload.get("alert_type") not in {
                    "temp",
                    "load",
                    "offline",
                    "network",
                }:
                    raise BusinessValidationError("转告警必须提供合法 alert_type")
                if payload.payload.get("level") not in {"info", "warning", "critical"}:
                    raise BusinessValidationError("转告警必须提供合法 level")
            return "report", report.id

        if action_type == "alert_resolve":
            alert_id = _target_id(payload.target_ref)
            alert = await self._uow.alerts.get_or_raise(alert_id, "告警")
            if alert.status != "open":
                raise ConflictError(f"告警已闭环({alert.status})，不能重复处理")
            return "alert", alert.id

        if action_type == "capacity_request":
            pool_id = _target_id(payload.target_ref)
            pool = await self._uow.pools.get_or_raise(pool_id, "资源池")
            requested_gpu = payload.payload.get("requested_gpu")
            if not isinstance(requested_gpu, int) or requested_gpu <= 0:
                raise BusinessValidationError("扩容申请必须提供正整数 payload.requested_gpu")
            return "pool", pool.id

        if action_type == "shift_handover":
            content = payload.payload.get("content")
            if not isinstance(content, str) or len(content.strip()) < 10:
                raise BusinessValidationError("值班交接必须提供至少 10 个字符的 content")
            return "document", None

        if action_type == "resource_optimization":
            content = payload.payload.get("content")
            if not isinstance(content, str) or len(content.strip()) < 10:
                raise BusinessValidationError("资源优化建议书必须提供至少 10 个字符的 content")
            return "document", None

        raise BusinessValidationError("未登记的 Agent 动作")

    async def _execute(
        self,
        action: AgentAction,
        user: User,
    ) -> dict[str, Any]:
        if action.target_id is None and action.action_type not in {
            "resource_optimization",
            "shift_handover",
        }:
            raise BusinessValidationError("处置单缺少目标业务 ID")

        if action.action_type == "job_cancel":
            result = await ComputeJobService(self._uow).cancel(int(action.target_id))
            return {
                "document_no": action.action_no,
                "business_status": "任务已取消",
                "job_no": result.job_no,
                "status": result.status,
            }

        if action.action_type == "job_priority":
            job = await self._uow.jobs.get_or_raise(int(action.target_id), "任务")
            if job.status != "queued":
                raise ConflictError(f"任务当前为 {job.status}，无法调整排队优先级")
            job.priority = int(action.payload["priority"])
            await self._uow.commit()
            return {
                "document_no": action.action_no,
                "business_status": "调度优先级已更新",
                "job_no": job.job_no,
                "priority": job.priority,
            }

        if action.action_type == "job_hold":
            result = await ComputeJobService(self._uow).hold(
                int(action.target_id),
                JobHoldIn(reason=str(action.payload["reason"])),
                user_id=user.id,
            )
            return {
                "document_no": action.action_no,
                "business_status": "任务已暂停调度并保留排队",
                "job_no": result.job_no,
                "status": result.status,
                "queue_hold": result.queue_hold,
            }

        if action.action_type == "job_resume":
            result = await ComputeJobService(self._uow).resume(int(action.target_id))
            return {
                "document_no": action.action_no,
                "business_status": "任务已恢复调度",
                "job_no": result.job_no,
                "status": result.status,
                "queue_hold": result.queue_hold,
            }

        if action.action_type == "job_migrate":
            result = await ComputeJobService(self._uow).migrate(
                int(action.target_id),
                JobMigrateIn(target_pool_id=int(action.payload["target_pool_id"])),
            )
            return {
                "document_no": action.action_no,
                "business_status": "任务已迁移到目标资源池并恢复运行",
                "job_no": result.job_no,
                "status": result.status,
                "pool_id": result.pool_id,
            }

        if action.action_type == "alert_report_reject":
            result = await AlertReportService(self._uow).reject(
                int(action.target_id),
                user.id,
                AlertReportRejectIn(
                    reason=str(action.payload.get("reason") or action.reason)[:255]
                ),
            )
            return {
                "document_no": action.action_no,
                "business_status": "报障已驳回",
                "report_id": result.id,
                "status": result.status,
            }

        if action.action_type == "alert_report_triage":
            result = await AlertReportService(self._uow).triage(
                int(action.target_id),
                user.id,
                AlertReportTriageIn(
                    device_id=int(action.payload["device_id"]),
                    alert_type=action.payload["alert_type"],
                    level=action.payload.get("level", "warning"),
                    note=action.payload.get("note"),
                ),
            )
            return {
                "document_no": action.action_no,
                "business_status": "报障已转为正式告警",
                "report_id": result.id,
                "status": result.status,
                "alert_id": result.alert.id if result.alert else None,
            }

        if action.action_type == "alert_resolve":
            result = await AlertService(self._uow).handle(
                int(action.target_id),
                user.id,
                AlertHandleIn(status="resolved"),
            )
            return {
                "document_no": action.action_no,
                "business_status": "告警已闭环",
                "alert_id": result.id,
                "status": result.status,
                "handler_id": result.handler_id,
            }

        if action.action_type == "capacity_request":
            pool = await self._uow.pools.get_or_raise(int(action.target_id), "资源池")
            return {
                "document_no": action.action_no,
                "document_type": "容量扩容申请",
                "business_status": "已提交，待管理员审批",
                "pool_id": pool.id,
                "pool_code": pool.pool_code,
                "requested_gpu": action.payload["requested_gpu"],
                "note": "资源池总容量尚未修改；真实服务器录入并关联资源池后才能确认扩容完成",
            }

        if action.action_type == "reconciliation_ticket":
            job = await self._uow.jobs.get_or_raise(int(action.target_id), "任务")
            return {
                "document_no": action.action_no,
                "document_type": "对账异常单",
                "business_status": "已创建，待财务核对",
                "job_no": job.job_no,
                "issue": action.payload.get("issue"),
                "expected_amount": action.payload.get("expected_amount"),
                "actual_amount": action.payload.get("actual_amount"),
            }

        if action.action_type == "resource_optimization":
            return {
                "document_no": action.action_no,
                "document_type": "绿色算力优化建议书",
                "business_status": "已生成，待执行人跟进",
                "title": action.payload.get("title"),
                "source": action.payload.get("source"),
                "markdown_available": True,
            }

        return {
            "document_no": action.action_no,
            "document_type": "值班交接单",
            "business_status": "已归档",
            "shift": action.payload.get("shift"),
            "content": action.payload["content"],
        }

    async def _verify(self, action: AgentAction) -> dict[str, Any]:
        if action.action_type in {
            "job_cancel",
            "job_priority",
            "job_hold",
            "job_resume",
            "job_migrate",
        }:
            job = await self._uow.jobs.get_or_raise(int(action.target_id), "任务")
            if action.action_type == "job_cancel":
                verified = job.status == "canceled"
            elif action.action_type == "job_hold":
                verified = job.status == "queued" and job.queue_hold
            elif action.action_type in {"job_resume", "job_migrate"}:
                verified = job.status == "running" and not job.queue_hold
                if action.action_type == "job_migrate":
                    verified = verified and job.pool_id == action.payload.get("target_pool_id")
            else:
                verified = job.priority == action.payload.get("priority")
            return {
                "source": "t_compute_job",
                "job_no": job.job_no,
                "status": job.status,
                "pool_id": job.pool_id,
                "priority": job.priority,
                "queue_hold": job.queue_hold,
                "verified": verified,
            }
        if action.action_type in {"alert_report_reject", "alert_report_triage"}:
            report = await self._uow.alert_reports.get_or_raise(int(action.target_id), "报障")
            return {
                "source": "t_alert_report",
                "report_id": report.id,
                "status": report.status,
                "alert_id": report.alert_id,
                "verified": report.status in {"rejected", "triaged"},
            }
        if action.action_type == "alert_resolve":
            alert = await self._uow.alerts.get_or_raise(int(action.target_id), "告警")
            return {
                "source": "t_alert",
                "alert_id": alert.id,
                "status": alert.status,
                "handler_id": alert.handler_id,
                "verified": alert.status == "resolved",
            }
        return {
            "source": "t_agent_action",
            "action_no": action.action_no,
            "status": action.status,
            "verified": True,
        }
