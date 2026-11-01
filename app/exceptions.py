"""业务异常定义。

约定：
- 所有业务异常继承 AppError，携带 code（业务码）、http_status（HTTP 状态码）；
- Router/Service 只抛异常，不自行拼装错误响应 —— 结构统一由 exception_handler 负责；
- 业务码区间：10001 鉴权 / 10003 权限 / 10004 资源不存在 / 10009 冲突 / 10002 参数。
"""

from __future__ import annotations


class AppError(Exception):
    """业务异常基类。"""

    code: int = 10000
    message: str = "业务处理失败"
    http_status: int = 400

    def __init__(
        self,
        message: str | None = None,
        *,
        code: int | None = None,
        http_status: int | None = None,
    ) -> None:
        self.message = message or self.message
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status
        super().__init__(self.message)


class UnauthorizedError(AppError):
    """未登录 / token 失效。"""

    code = 10001
    message = "未登录或登录已失效"
    http_status = 401


class PermissionDeniedError(AppError):
    """已登录但无权限。"""

    code = 10003
    message = "没有访问该资源的权限"
    http_status = 403


class NotFoundError(AppError):
    """资源不存在。"""

    code = 10004
    message = "资源不存在"
    http_status = 404

    def __init__(self, resource: str = "资源", resource_id: object = None) -> None:
        message = f"{resource}不存在" if resource_id is None else f"{resource}[{resource_id}]不存在"
        super().__init__(message)


class ConflictError(AppError):
    """资源冲突：唯一键重复、状态机不允许的流转等。"""

    code = 10009
    message = "资源冲突"
    http_status = 409


class BusinessValidationError(AppError):
    """业务规则校验失败（区别于 Pydantic 的字段级校验）。"""

    code = 10002
    message = "参数校验失败"
    http_status = 422


class ServiceUnavailableError(AppError):
    """外部依赖不可用：知识库的 Embedding 服务（本地 Ollama）连不上时用它。

    为什么单列一个码：10500 已经在 exception_handlers 里绑定给 SQLAlchemy 异常，
    语义是"数据库挂了"。把"Ollama 没启动"塞进 10500 会把运维引向错误的排查方向
    ——该去拉起模型服务的人跑去查数据库。105xx 段留给出站依赖，503 让前端能区分
    "稍后重试"与"参数写错了"。
    """

    code = 10503
    message = "依赖服务不可用，请稍后重试"
    http_status = 503
