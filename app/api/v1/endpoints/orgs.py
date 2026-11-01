"""机构管理接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import KeywordDep, OrgServiceDep, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.org import OrgCreate, OrgOut, OrgUpdate

router = APIRouter(
    prefix="/orgs",
    tags=["系统管理-机构"],
    route_class=UnifiedApiRoute,
    # 机构档案里是客户单位的名称与说明，属于系统管理侧数据：读与写都收在 admin，
    # 不给 customer 开"看看还有谁在买算力"的口子。
    dependencies=[Depends(require_permissions("system:user:manage"))],
)


@router.get("", response_model=list[OrgOut], summary="机构列表")
async def list_orgs(service: OrgServiceDep, keyword: KeywordDep = None) -> list[OrgOut]:
    """不分页：机构数量是客户单位量级，下拉与列表共用这一份。"""
    return await service.list_orgs(keyword)


@router.post("", response_model=OrgOut, status_code=201, summary="新建机构")
async def create_org(payload: OrgCreate, service: OrgServiceDep) -> OrgOut:
    return await service.create_org(payload)


@router.get("/{org_id}", response_model=OrgOut, summary="机构详情")
async def get_org(org_id: int, service: OrgServiceDep) -> OrgOut:
    return await service.get_org(org_id)


@router.patch("/{org_id}", response_model=OrgOut, summary="修改机构")
async def update_org(org_id: int, payload: OrgUpdate, service: OrgServiceDep) -> OrgOut:
    """只改名称与说明。编码是成员归属的锚点，不开放修改。"""
    return await service.update_org(org_id, payload)


@router.delete("/{org_id}", status_code=204, summary="删除机构")
async def delete_org(org_id: int, service: OrgServiceDep) -> None:
    """机构下还有成员时报 409，避免把人删成无归属。"""
    await service.delete_org(org_id)
