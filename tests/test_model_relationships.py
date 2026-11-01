"""ORM 关系配置的守卫测试（不依赖 MySQL）。

为什么值得单独守：关系声明是"看不见的性能与正确性开关"。
``lazy="selectin"`` 挂在 to-many 上，每次父表查询都会额外把子表整批捞进内存，
而资源池曾经正反各挂一条（``ResourcePool.jobs`` 与 ``ComputeJob.pool``），
读取方只有队列视图一处 —— 于是 ``GET /pools`` 白白多查两遍任务表。
这类问题不会让任何测试变红，只会让接口慢慢变胖，所以用结构断言钉住。

模型清单取自 ``Base.registry``（不是手写的 import 列表）：新增模型会自动纳入守卫，
不会因为忘记往清单里补一行而漏掉。
"""

from __future__ import annotations

from app.db.base import Base
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.models.compute_job import ComputeJob
from app.models.resource_pool import ResourcePool
from sqlalchemy import inspect
from sqlalchemy.orm import RelationshipProperty


def _rels(model) -> dict[str, RelationshipProperty]:
    return dict(inspect(model).relationships)


def _all_models() -> list[type]:
    return [mapper.class_ for mapper in Base.registry.mappers]


def test_resource_pool_has_no_to_many_relationship() -> None:
    """反向关系一旦再挂回来，资源池列表就会开始捞任务表。"""
    rels = _rels(ResourcePool)
    assert "jobs" not in rels, f"ResourcePool 不应再有 to-many 关系：{sorted(rels)}"
    assert not [name for name, rel in rels.items() if rel.uselist], (
        "ResourcePool 上的所有关系都应是 to-one；to-many 请改用 Repository 显式查询"
    )


def test_job_to_pool_stays_eager_loaded() -> None:
    """队列视图读 job.pool.pool_name，异步下这条必须是 selectin，否则触发 MissingGreenlet。"""
    rel = _rels(ComputeJob)["pool"]
    assert rel.lazy == "selectin", f"ComputeJob.pool 必须是 selectin 预加载，实际是 {rel.lazy}"
    assert not rel.uselist


def test_only_the_documented_relationship_uses_selectin() -> None:
    """全模型只允许 ``ComputeJob.pool`` 一条 selectin。

    新增 selectin 必须先有真实读取方，并把理由写进模型注释（与设备/告警子表同一套取舍）。
    """
    eager = sorted(
        f"{model.__name__}.{name}"
        for model in _all_models()
        for name, rel in _rels(model).items()
        if rel.lazy == "selectin"
    )
    assert eager == ["ComputeJob.pool"], f"selectin 预加载清单变了：{eager}"


def test_chat_message_does_not_back_eagerly_load_session() -> None:
    """会话侧的 messages 是普通延迟关系（删除时才需要），消息侧不应再挂 selectin。"""
    assert _rels(ChatMessage)["session"].lazy != "selectin"
    assert _rels(ChatSession)["messages"].lazy != "selectin"
