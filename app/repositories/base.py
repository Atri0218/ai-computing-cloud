"""Repository 抽象层：唯一允许直接操作 Session / SQL 的地方。

边界约定：
- Router 只做参数解析与响应组装；
- Service 只编排业务流程（校验、状态机、聚合），通过 Repository 读写数据；
- Repository 只做单表/聚合查询与持久化，不写业务规则、不抛业务异常（除 NotFound）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Generic, TypeVar

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement

from app.db.base import Base
from app.exceptions import NotFoundError

ModelT = TypeVar("ModelT", bound=Base)


class BaseRepository(Generic[ModelT]):
    """通用 CRUD + 分页。具体 Repository 通过 ``model`` 指定实体类型。

    为什么用泛型基类：8 张业务表的列表/详情/分页逻辑 90% 相同，
    下沉到基类后，各模块只需补各自的领域查询，新增模块成本极低。
    """

    model: type[ModelT]
    # 关键字搜索命中的列；空元组表示该实体不支持 keyword
    keyword_fields: tuple[str, ...] = ()

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------ 读 ------------------------------
    async def get(self, obj_id: int) -> ModelT | None:
        """按主键查询，未命中返回 None（由 Service 决定语义）。"""
        return await self._session.get(self.model, obj_id)

    async def get_or_raise(self, obj_id: int, resource: str = "资源") -> ModelT:
        """按主键查询，未命中抛 NotFoundError（业务语义统一）。"""
        obj = await self.get(obj_id)
        if obj is None:
            raise NotFoundError(resource, obj_id)
        return obj

    async def exists(self, **filters: object) -> bool:
        """存在性判断（走 EXISTS，避免拉取整行）。"""
        stmt = select(func.count()).select_from(self.model).where(*self._build_conditions(filters))
        return bool(await self._session.scalar(stmt))

    async def count(self, **filters: object) -> int:
        """计数。"""
        return await self._count_where(self._build_conditions(filters))

    async def paginate(
        self,
        *,
        filters: Mapping[str, object] | None = None,
        keyword: str | None = None,
        offset: int = 0,
        limit: int = 20,
        order_by: str = "-id",
    ) -> tuple[list[ModelT], int]:
        """分页查询，返回 (当前页数据, 总条数)。

        order_by 约定：``-created_at`` 表示倒序，``created_at`` 表示正序。
        keyword 走 ``_keyword_clause``，与等值过滤拼在同一条 WHERE 里 ——
        total 必须由同一组条件算出，否则先分页再过滤会出现"第 1 页 3 条却报 200"。
        """
        conditions = self._conditions(filters or {}, keyword)
        total = await self._count_where(conditions)
        stmt: Select[tuple[ModelT]] = select(self.model)
        if conditions:
            stmt = stmt.where(*conditions)
        stmt = stmt.order_by(*self._build_order_by(order_by)).offset(offset).limit(limit)
        rows = await self._session.scalars(stmt)
        return list(rows), total

    async def list_all(
        self,
        *,
        filters: Mapping[str, object] | None = None,
        keyword: str | None = None,
        order_by: str = "-id",
        limit: int | None = None,
    ) -> list[ModelT]:
        """不分页列表，用于下拉选项、导出等场景（limit 兜底防全表扫描）。"""
        stmt: Select[tuple[ModelT]] = select(self.model)
        conditions = self._conditions(filters or {}, keyword)
        if conditions:
            stmt = stmt.where(*conditions)
        stmt = stmt.order_by(*self._build_order_by(order_by))
        if limit:
            stmt = stmt.limit(limit)
        rows = await self._session.scalars(stmt)
        return list(rows)

    # ------------------------------ 写 ------------------------------
    async def add(self, instance: ModelT) -> ModelT:
        """新增并 flush：拿到数据库生成的 id / 默认值后即可继续参与业务流程。"""
        self._session.add(instance)
        await self._session.flush()
        await self._session.refresh(instance)
        return instance

    async def delete(self, instance: ModelT) -> None:
        """物理删除。本项目软删除需求暂未出现，故不做 deleted_at 过滤。"""
        await self._session.delete(instance)
        await self._session.flush()

    # --------------------------- 内部工具 ---------------------------
    def _build_conditions(self, filters: Mapping[str, object]) -> list[ColumnElement[bool]]:
        """把 dict 过滤条件翻译成 SQL 条件。

        约定：value 为 None 表示调用方未传该条件；list/tuple/set 自动转成 IN 查询。
        """
        conditions: list[ColumnElement[bool]] = []
        for field, value in filters.items():
            if value is None or value == "":
                continue
            column = getattr(self.model, field, None)
            if column is None:
                # 过滤字段拼错属于编码错误，直接暴露比静默忽略更安全
                raise AttributeError(f"{self.model.__name__} 不存在过滤字段: {field}")
            if isinstance(value, (list, tuple, set)):
                conditions.append(column.in_(list(value)))
            else:
                conditions.append(column == value)
        return conditions

    @staticmethod
    def keyword_like(column: ColumnElement[str], text: str) -> ColumnElement[bool]:
        """单列关键字条件。

        用 ``contains(autoescape=True)`` 而不是手拼 ``f"%{text}%"``：那样用户输入的
        ``%`` 和 ``_`` 会退化成通配符，一个 ``%`` 就能让"筛过的列表"仍是全表。
        走 LIKE 而不是 ilike：本库列是 utf8mb4_unicode_ci，本身大小写不敏感，
        ilike 会渲染成 ``lower(列) LIKE ...``，白丢可读性。
        """
        return column.contains(text, autoescape=True)

    def _keyword_extras(self, text: str) -> list[ColumnElement[bool]]:
        """子类追加的跨表关键字条件，与本表命中做 OR（默认无）。"""
        return []

    def _keyword_clause(self, keyword: str | None) -> ColumnElement[bool] | None:
        """把 keyword 翻成一组 OR 条件；空白等于没传。"""
        text = (keyword or "").strip()
        if not text:
            return None
        clauses: list[ColumnElement[bool]] = []
        for field in self.keyword_fields:
            column = getattr(self.model, field, None)
            if column is None:
                raise AttributeError(f"{self.model.__name__} 不存在关键字字段: {field}")
            clauses.append(self.keyword_like(column, text))
        clauses.extend(self._keyword_extras(text))
        if not clauses:
            # 忘记声明可搜字段时必须报错：静默不过滤会让用户以为筛选生效了
            raise AttributeError(f"{self.model.__name__} 未声明 keyword_fields，不支持关键字搜索")
        return or_(*clauses)

    def _conditions(
        self, filters: Mapping[str, object], keyword: str | None
    ) -> list[ColumnElement[bool]]:
        """等值过滤 + 关键字过滤合成一条 WHERE 需要的条件列表。"""
        conditions = self._build_conditions(filters)
        clause = self._keyword_clause(keyword)
        if clause is not None:
            conditions.append(clause)
        return conditions

    async def _count_where(self, conditions: list[ColumnElement[bool]]) -> int:
        """按已翻译好的条件计数，保证 total 与当页数据同源。"""
        stmt = select(func.count()).select_from(self.model)
        if conditions:
            stmt = stmt.where(*conditions)
        total = await self._session.scalar(stmt)
        return int(total or 0)

    def _build_order_by(self, order_by: str) -> list[ColumnElement[object]]:
        """解析排序表达式，默认按主键倒序（最新数据优先，符合运营平台习惯）。"""
        columns: list[ColumnElement[object]] = []
        for raw in order_by.split(","):
            token = raw.strip()
            if not token:
                continue
            descending = token.startswith("-")
            field = token.lstrip("-")
            column = getattr(self.model, field, None)
            if column is None:
                raise AttributeError(f"{self.model.__name__} 不存在排序字段: {field}")
            columns.append(column.desc() if descending else column.asc())
        return columns or [self.model.id.desc()]


__all__ = ["BaseRepository", "ModelT"]
