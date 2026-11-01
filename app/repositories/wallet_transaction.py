"""钱包流水 Repository。"""

from __future__ import annotations

from app.models.wallet_transaction import WalletTransaction
from app.repositories.base import BaseRepository


class WalletTransactionRepository(BaseRepository[WalletTransaction]):
    """t_wallet_transaction 只追加、不修改，所以这里只需要列与计数。"""

    model = WalletTransaction
