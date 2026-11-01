"""客户钱包 Repository。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.wallet import Wallet
from app.repositories.base import BaseRepository


class WalletRepository(BaseRepository[Wallet]):
    """t_wallet 单表访问：余额读写都要走行锁，只有流水是追加型只读。"""

    model = Wallet

    async def get_by_customer(self, customer_id: int) -> Wallet | None:
        return await self._session.scalar(select(Wallet).where(Wallet.customer_id == customer_id))

    async def open_for_customer(self, customer_id: int) -> Wallet:
        """开一个余额为 0 的户。

        放在仓储层而不是钱包服务里：建号路径（注册、后台建用户、角色改成客户）都要顺带开户，
        而 ``app.services.user`` 与 ``app.services.auth`` 之间已经互相引用，再让它们去 import
        钱包服务就会成环。开户本身没有业务规则——余额默认 0、不给任何购买力——一行 INSERT 的事。
        """
        return await self.add(Wallet(customer_id=customer_id))

    async def lock_for_customer(self, customer_id: int) -> Wallet | None:
        """按客户锁钱包行（当前读）。

        与资源池一样必须用 ``FOR UPDATE``：充值与提交任务扣款会并发落在同一条行上，
        普通 SELECT 在同一事务里是快照读，两边都按同一个旧余额算，
        后提交的会把先提交的覆盖掉——余额凭空多出来或凭空消失。
        """
        stmt = select(Wallet).where(Wallet.customer_id == customer_id).with_for_update()
        return await self._session.scalar(stmt)
