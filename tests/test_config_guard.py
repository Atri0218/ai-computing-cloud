"""JWT 密钥守卫与"文档/示例不得携带凭据"的测试。

密钥策略的代价是**静默失效**：用仓库里的占位串签 token，系统照样能登录、能鉴权、
日志毫无异常，只有别人伪造出 admin token 时才暴露。所以这里既测拒绝路径，
也测"配置文件里不该出现凭据"这件事本身。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.core.config import BASE_DIR, Settings, _guard_jwt_secret

_SECRET_KEYS = ("DB_PASSWORD", "JWT_SECRET_KEY", "DASHSCOPE_API_KEY")


def build(**overrides: object) -> Settings:
    """显式传参的优先级高于 .env / .env.dev，因此不受本机配置影响。"""
    cfg = Settings(**overrides)
    _guard_jwt_secret(cfg)
    return cfg


@pytest.mark.parametrize(
    "bad", ["", "   ", "please-change-this-secret-in-prod", "weak-dev-password"]
)
def test_prod_refuses_to_boot_with_a_weak_secret(bad: str) -> None:
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        build(app_env="prod", jwt_secret_key=bad)


def test_prod_keeps_a_proper_secret_untouched() -> None:
    strong = "f" * 64
    assert build(app_env="prod", jwt_secret_key=strong).jwt_secret_key == strong


def test_dev_replaces_placeholder_with_a_random_secret() -> None:
    """dev 不阻断启动（课程项目要求 clone 就能跑），但绝不落到公开占位值上。"""
    a = build(app_env="dev", jwt_secret_key="please-change-this-secret-in-prod")
    b = build(app_env="dev", jwt_secret_key="")
    assert len(a.jwt_secret_key) == 64
    assert a.jwt_secret_key != b.jwt_secret_key


def test_dev_keeps_configured_secret_so_restarts_do_not_logout() -> None:
    """重启后仍能用旧 token，前提是 .env.dev 里固化了密钥——演示依赖这一点。"""
    stable = "d" * 46
    assert build(app_env="dev", jwt_secret_key=stable).jwt_secret_key == stable


def test_env_example_carries_no_credential_values() -> None:
    """.env.example 是会提交进仓库的，任何"看起来像真值"的口令都会被照抄。"""
    text = (BASE_DIR / ".env.example").read_text("utf-8")
    for key in _SECRET_KEYS:
        match = re.search(rf"^{key}=(.*)$", text, re.MULTILINE)
        assert match, f".env.example 缺少 {key} 行"
        # 行内注释不算值：只判断等号到第一个 # 之前
        value = match.group(1).split("#", 1)[0].strip()
        assert value == "", f".env.example 的 {key} 不应带真实值"


def test_readme_does_not_leak_local_credentials() -> None:
    """README 里出现过 MySQL root 口令，答辩时等于当众把本机凭据投在屏幕上。"""
    readme = (BASE_DIR / "README.md").read_text("utf-8")
    assert "123456" not in readme
    assert "please-change-this-secret-in-prod" not in readme


def test_readme_documents_the_secret_policy() -> None:
    """守卫存在但没人知道，配置错的人只会看到一次看不懂的启动失败。"""
    readme = (BASE_DIR / "README.md").read_text("utf-8")
    assert "JWT_SECRET_KEY" in readme
    assert "secrets.token_hex(32)" in readme


def test_gitignore_keeps_real_env_files_out() -> None:
    """策略依赖 .gitignore：如果哪天 .env.dev 被纳入版本管理，前面的检查就失去意义。"""
    ignore = Path(BASE_DIR / ".gitignore").read_text("utf-8")
    assert ".env.*" in ignore
    assert "!.env.example" in ignore
