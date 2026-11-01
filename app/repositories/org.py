"""机构 Repository。"""

from __future__ import annotations

from app.models.org import Org
from app.repositories.base import BaseRepository


class OrgRepository(BaseRepository[Org]):
    """t_org 单表访问。机构数量是客户单位量级（十到百），列表走基类不分页。"""

    model = Org
    keyword_fields = ("org_code", "name", "description")
