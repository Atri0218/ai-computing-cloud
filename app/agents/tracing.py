"""LangSmith 配置与 Trace 元数据辅助。"""

from __future__ import annotations

import os
from typing import Any

from app.core.config import settings


def configure_langsmith() -> None:
    """把项目配置映射到 LangSmith 官方环境变量。

    LangSmith SDK 在运行期读取这些变量；显式配置后，本地步骤记录和远端 Trace
    使用同一个 trace_id，现场可以按该 ID 对照。
    """
    if not settings.langsmith_tracing:
        os.environ["LANGSMITH_TRACING"] = "false"
        return
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
    os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
    os.environ["LANGSMITH_ENDPOINT"] = settings.langsmith_endpoint


def trace_metadata(*, trace_id: str, agent_key: str, user_id: int) -> dict[str, Any]:
    """只记录可关联元数据；用户 ID 不做额外明文扩散。"""
    return {
        "trace_id": trace_id,
        "agent_key": agent_key,
        "user_key": f"user-{user_id}",
    }
