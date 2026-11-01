"""分页参数依赖：所有列表接口共用，避免每个 router 重复声明 page/page_size。"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Query


@dataclass(slots=True)
class PaginationParams:
    """分页上下文。slots=True 减少每个请求的对象开销。"""

    page: int = 1
    page_size: int = 20

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size


async def get_pagination(
    page: int = Query(1, ge=1, le=100_000, description="页码，从 1 开始"),
    page_size: int = Query(20, ge=1, le=200, description="每页条数，最大 200"),
) -> PaginationParams:
    """分页依赖。上限 200 防止一次性拉全表拖垮数据库。"""
    return PaginationParams(page=page, page_size=page_size)
