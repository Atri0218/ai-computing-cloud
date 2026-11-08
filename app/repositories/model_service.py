"""模型服务配置 Repository。"""

from __future__ import annotations

from sqlalchemy import select, update

from app.models.model_service import ModelService
from app.repositories.base import BaseRepository


class ModelServiceRepository(BaseRepository[ModelService]):
    model = ModelService

    async def get_by_code(self, code: str) -> ModelService | None:
        return await self._session.scalar(select(ModelService).where(ModelService.code == code))

    async def get_default(self) -> ModelService | None:
        return await self._session.scalar(
            select(ModelService)
            .where(ModelService.is_default.is_(True), ModelService.enabled.is_(True))
            .order_by(ModelService.id)
            .limit(1)
        )

    async def clear_default(self) -> None:
        await self._session.execute(update(ModelService).values(is_default=False))

    async def list_services(self) -> list[ModelService]:
        return list(
            await self._session.scalars(
                select(ModelService).order_by(
                    ModelService.is_default.desc(),
                    ModelService.id.asc(),
                )
            )
        )
