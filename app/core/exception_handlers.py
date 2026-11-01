"""全局异常处理器：任何异常都收敛成 { code, message, data } 结构。

为什么集中在这里：前端 Axios 拦截器只需判断 code !== 0，
不必解析各种 HTTP 错误的异构 body。
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger
from app.exceptions import AppError

logger = get_logger("exception")


def error_content(code: int, message: str) -> dict[str, object]:
    """统一错误体（data 恒为 None，便于前端统一取值）。"""
    return {"code": code, "message": message, "data": None}


async def _app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """业务异常：使用异常自带的业务码与 HTTP 状态码。"""
    assert isinstance(exc, AppError)  # 断言收窄类型，避免出现 Any
    logger.warning("业务异常 code=%s: %s", exc.code, exc.message)
    return JSONResponse(
        status_code=exc.http_status,
        content=error_content(exc.code, exc.message),
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """HTTPException：直接用状态码作为业务码，前端按 401/403/404 分支处理。"""
    assert isinstance(exc, StarletteHTTPException)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_content(exc.status_code, str(exc.detail)),
    )


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """字段校验失败：把 Pydantic 的 loc/msg 压平成一句可读文案。"""
    assert isinstance(exc, RequestValidationError)
    errors = exc.errors()
    first = errors[0] if errors else {}
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = f"参数校验失败：{location} {first.get('msg', '')}".strip()
    return JSONResponse(status_code=422, content=error_content(10002, message))


async def _integrity_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """数据库约束冲突（唯一键/外键）：翻译为 409，不泄漏 SQL 细节。"""
    assert isinstance(exc, IntegrityError)
    logger.warning("数据库约束冲突: %s", exc.orig)
    return JSONResponse(
        status_code=409,
        content=error_content(10009, "数据已存在或存在关联引用，无法完成操作"),
    )


async def _sqlalchemy_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, SQLAlchemyError)
    logger.exception("数据库异常: %s", exc)
    return JSONResponse(
        status_code=500,
        content=error_content(10500, "数据库服务异常，请稍后重试"),
    )


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未处理异常: %s", exc)
    return JSONResponse(
        status_code=500,
        content=error_content(15000, "服务内部错误，请联系管理员"),
    )


def register_exception_handlers(app: FastAPI) -> None:
    """注册处理器；FastAPI 按异常类 MRO 就近匹配，注册顺序无关。"""
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(IntegrityError, _integrity_error_handler)
    app.add_exception_handler(SQLAlchemyError, _sqlalchemy_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
