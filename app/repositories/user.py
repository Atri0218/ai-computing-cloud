"""用户 Repository。

事务边界说明：Repository 只做 flush，不 commit；
由 UnitOfWork 在请求成功结束时统一 commit，保证“一次请求一个事务”。
"""

from __future__ import annotations

from sqlalchemy import func, select

from app.models.user import User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    """用户数据访问。"""

    model = User
    # password_hash 绝不进这一行：LIKE 命中哈希片段就等于把密钥当检索字段
    keyword_fields = ("username", "real_name", "phone")

    async def get_by_username(self, username: str) -> User | None:
        """登录场景：按用户名取用户。"""
        stmt = select(User).where(User.username == username).limit(1)
        return await self._session.scalar(stmt)

    async def list_by_ids(self, ids: list[int]) -> list[User]:
        """批量按主键取用户。账单查询用它补齐客户名，避免逐行反查产生 N+1。"""
        if not ids:
            return []
        stmt = select(User).where(User.id.in_(ids))
        return list(await self._session.scalars(stmt))

    async def count_by_org(self) -> dict[int, int]:
        """按机构聚合成员数，一次 GROUP BY 覆盖全部机构。

        机构列表要显示"这个机构几个人"。让前端从 /users 的 200 条上限里数，
        超过 200 人就必然数少；聚合下推到数据库，机构页才报得出真实计数。
        org_id 为 NULL（未分配）的那一组不在机构表里，直接丢掉。
        """
        stmt = select(User.org_id, func.count()).group_by(User.org_id)
        rows = (await self._session.execute(stmt)).all()
        return {org_id: int(total) for org_id, total in rows if org_id is not None}
