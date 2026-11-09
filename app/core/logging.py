"""日志配置：统一格式 + 与 uvicorn 日志器对齐，避免重复输出。"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime
from logging.config import dictConfig

from app.core.config import BASE_DIR

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s:%(lineno)d | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_DIR = BASE_DIR / "logs"
SYSTEM_LOG_FILE = LOG_DIR / "app.jsonl"
_request_id: ContextVar[str] = ContextVar("request_id", default="-")

_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"),
    re.compile(r"(?i)((?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|ms-[A-Za-z0-9_-]{8,}|lsv2_[A-Za-z0-9_-]{8,})\b"),
)


def set_request_id(request_id: str) -> None:
    _request_id.set(request_id)


def get_request_id() -> str:
    return _request_id.get()


def redact_log_text(value: object) -> str:
    text = str(value)
    for index, pattern in enumerate(_SECRET_PATTERNS):
        text = pattern.sub(
            "[redacted]" if index == len(_SECRET_PATTERNS) - 1 else r"\1[redacted]",
            text,
        )
    return text


class JsonFormatter(logging.Formatter):
    """单行 JSON 系统日志，便于 Loki/ELK 与 request_id 检索。"""

    def format(self, record: logging.LogRecord) -> str:
        logger_parts = record.name.split(".")
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created).astimezone().isoformat(),
            "level": record.levelname,
            "event": getattr(record, "event", None),
            "component": logger_parts[1] if len(logger_parts) > 1 else record.name,
            "logger": record.name,
            "module": record.module,
            "line": record.lineno,
            "request_id": getattr(record, "request_id", None) or get_request_id(),
            "message": redact_log_text(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = redact_log_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO") -> None:
    """幂等初始化：多次调用只生效一次配置，避免 lifespan 重启时重复挂 handler。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {"format": _LOG_FORMAT, "datefmt": _DATE_FORMAT},
                "json": {"()": "app.core.logging.JsonFormatter"},
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "stream": sys.stdout,
                    "formatter": "default",
                },
                "file_json": {
                    "class": "logging.handlers.RotatingFileHandler",
                    "filename": str(SYSTEM_LOG_FILE),
                    "maxBytes": 10 * 1024 * 1024,
                    "backupCount": 10,
                    "encoding": "utf-8",
                    "formatter": "json",
                },
            },
            "loggers": {
                "app": {
                    "level": level,
                    "handlers": ["console", "file_json"],
                    "propagate": False,
                },
                "uvicorn": {
                    "level": level,
                    "handlers": ["console", "file_json"],
                    "propagate": False,
                },
                "uvicorn.access": {
                    "level": level,
                    "handlers": ["console"],
                    "propagate": False,
                },
                "sqlalchemy.engine": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
            },
            "root": {"level": level, "handlers": ["console", "file_json"]},
        }
    )


def get_logger(name: str) -> logging.Logger:
    """统一取 logger，约定使用 ``app.xxx`` 命名空间。"""
    return logging.getLogger(f"app.{name}")
