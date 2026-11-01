"""机构服务：档案维护与成员归属校验。"""

from __future__ import annotations

from app.db.uow import UnitOfWork
from app.exceptions import ConflictError, NotFoundError
from app.models.org import Org
from app.schemas.org import OrgCreate, OrgOut, OrgUpdate


class OrgService:
    """机构业务。成员归属本身记在 t_user.org_id 上，改归属走用户接口，这里只管机构档案。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_orgs(self, keyword: str | None = None) -> list[OrgOut]:
        """机构列表（带成员数）。机构是个位到百位数，不分页。"""
        rows = await self._uow.orgs.list_all(keyword=keyword, order_by="id")
        counts = await self._uow.users.count_by_org()
        return [self._to_out(row, counts.get(row.id, 0)) for row in rows]

    async def get_org(self, org_id: int) -> OrgOut:
        org = await self._uow.orgs.get_or_raise(org_id, "机构")
        return self._to_out(org, await self._uow.users.count(org_id=org_id))

    async def create_org(self, payload: OrgCreate) -> OrgOut:
        if await self._uow.orgs.exists(org_code=payload.org_code):
            raise ConflictError(f"机构编码 {payload.org_code} 已存在")
        org = await self._uow.orgs.add(Org(**payload.model_dump()))
        await self._uow.commit()
        return self._to_out(org, 0)

    async def update_org(self, org_id: int, payload: OrgUpdate) -> OrgOut:
        org = await self._uow.orgs.get_or_raise(org_id, "机构")
        # exclude_unset：只覆盖前端实际提交的字段，避免把没动的说明清成空串
        for field, value in payload.model_dump(exclude_unset=True).items():
            setattr(org, field, value)
        await self._uow.commit()
        return self._to_out(org, await self._uow.users.count(org_id=org_id))

    async def delete_org(self, org_id: int) -> None:
        org = await self._uow.orgs.get_or_raise(org_id, "机构")
        members = await self._uow.users.count(org_id=org_id)
        if members:
            raise ConflictError(
                f"「{org.name}」下还有 {members} 名成员，请先在机构管理里把他们移到其他机构"
            )
        await self._uow.orgs.delete(org)
        await self._uow.commit()

    @staticmethod
    def _to_out(org: Org, member_count: int) -> OrgOut:
        # model_copy 而不是给 ORM 对象挂字段：出参拼装不该被事务边界守卫认成一次写库
        return OrgOut.model_validate(org).model_copy(update={"member_count": member_count})


async def assert_org_exists(uow: UnitOfWork, org_id: int | None) -> None:
    """写用户时校验机构真实存在。

    t_user.org_id 上没有外键（存量行会挡住加约束的那次迁移），所以"填了个不存在的
    机构"只能在这里拦：放过去就是一个永远查不到档案的孤儿归属，机构页上表现为
    一个不存在的 ID 却挂着人。
    """
    if org_id is None:
        return
    if await uow.orgs.get(org_id) is None:
        raise NotFoundError("机构", org_id)
