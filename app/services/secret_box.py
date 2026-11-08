"""模型 API Key 的本地对称加密。"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.exceptions import BusinessValidationError


def _fernet() -> Fernet:
    """从项目 JWT 密钥派生独立 Fernet 密钥。

    加密模型 Key 与签发 JWT 使用同一份上游高熵密钥，但经过域分离哈希，不会直接复用
    JWT 签名材料。数据库只保存密文，页面永不回显原文。
    """
    material = b"ai-cloud-model-provider-v1:" + settings.jwt_secret_key.encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(material).digest())
    return Fernet(key)


def encrypt_api_key(raw: str) -> str:
    if not raw.strip():
        raise BusinessValidationError("API Key 不能为空")
    return _fernet().encrypt(raw.strip().encode("utf-8")).decode("ascii")


def decrypt_api_key(cipher: str) -> str:
    try:
        return _fernet().decrypt(cipher.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise BusinessValidationError("模型 API Key 无法解密，请重新保存该服务的 API Key") from exc
