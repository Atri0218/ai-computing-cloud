"""统一响应结构：{ "code": 0, "message": "ok", "data": ... }。

实现方案对比（为什么选自定义 APIRoute，而不是 response_model 泛型包装）：

| 方案 | 优点 | 缺点 |
| ---- | ---- | ---- |
| A. 每个接口手写 return ok(data) | 直观、易调试 | 20+ 接口重复样板，易漏写 |
| B. response_model=R[T] 泛型 | 类型严格，OpenAPI 精确 | 泛型嵌套有校验边界问题，需重复声明 |
| **C. APIRoute 拦截包装（推荐）** | 零样板，OpenAPI 仍由原类型生成 | 需手动维护 content-length |

采用 C：endpoint 直接返回业务数据（Pydantic 模型 / dict / list），
由路由层统一包装；异常路径由 exception_handler 输出同构结构。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel

_ENVELOPE_KEYS = {"code", "message", "data"}


def _json_default(obj: object) -> str | float:
    """兜底序列化：Decimal 转 float（前端不做高精度运算）、时间转 ISO8601。"""
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    return str(obj)


def dumps(data: object) -> bytes:
    """统一 JSON 序列化入口：中文不转义，保证抓包与前端展示一致。"""
    return json.dumps(data, ensure_ascii=False, default=_json_default).encode("utf-8")


class UnifiedApiRoute(APIRoute):
    """把 endpoint 成功返回的业务数据包装成统一信封。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        # 这里的 Any 来自 Starlette 原生签名 Coroutine[Any, Any, Response]，无法消除
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            response: Response = await original_route_handler(request)
            # 只包装“成功的 JSON 响应”：文件流、重定向、错误响应一律保持原样。
            # 注意：不能只判断 isinstance(JSONResponse) —— FastAPI 在带返回类型注解时
            # 可能直接返回基类 Response（body 已渲染），这里以 content-type 判定更稳。
            content_type = response.headers.get("content-type", "")
            body = getattr(response, "body", None)
            if (
                response.status_code >= 400
                or not content_type.startswith("application/json")
                or not isinstance(body, (bytes, bytearray))
                or not body
            ):
                return response

            payload: object = json.loads(body)
            if isinstance(payload, dict) and _ENVELOPE_KEYS.issubset(payload):
                return response

            body = dumps({"code": 0, "message": "ok", "data": payload})
            response.body = body
            response.headers["content-length"] = str(len(body))
            return response

        return custom_route_handler
