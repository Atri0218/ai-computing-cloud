"""测试夹具。

注意：这里刻意不进入 TestClient 的 lifespan（不用 with），
避免单测强依赖真实 MySQL；需要数据库时再单独配置测试库。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from app.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    app = create_app()
    yield TestClient(app)
