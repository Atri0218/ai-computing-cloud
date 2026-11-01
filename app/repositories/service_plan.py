"""算力服务套餐 Repository。"""

from __future__ import annotations

from app.models.service_plan import ServicePlan
from app.repositories.base import BaseRepository


class ServicePlanRepository(BaseRepository[ServicePlan]):
    """t_service_plan 单表访问。套餐数量是个位到十位数，列表直接走基类 list_all，不分页。"""

    model = ServicePlan
