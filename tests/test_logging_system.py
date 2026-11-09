"""日志系统单元测试：请求编码、脱敏、JSON 格式和筛选。"""

from __future__ import annotations

import json
import logging

from app.core.logging import JsonFormatter, redact_log_text, set_request_id
from app.core.request_logging import _request_action, _request_module, _resource_from_path
from app.services.audit_logs import SystemLogService


def test_request_action_and_resource_are_stable() -> None:
    route = "/api/v1/jobs/42/hold"

    assert _request_module(route) == "jobs"
    assert _request_action("POST", route, "jobs") == "jobs.create"
    assert _resource_from_path(route, "jobs") == ("jobs", 42)


def test_agent_confirmation_has_specific_action_name() -> None:
    route = "/api/v1/agent-actions/7/confirm"

    assert _request_action("POST", route, "agent_actions") == "agent_action.confirm"


def test_json_log_redacts_tokens_and_contains_request_id() -> None:
    set_request_id("req-unit-test")
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="Authorization: Bearer secret-token api_key=sk-secret-value",
        args=(),
        exc_info=None,
    )
    record.event = "request.completed"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["request_id"] == "req-unit-test"
    assert payload["event"] == "request.completed"
    assert "secret-token" not in payload["message"]
    assert "sk-secret-value" not in payload["message"]


def test_redact_log_text_handles_common_secret_shapes() -> None:
    text = "token=abc123 password=p@ss sk-1234567890 lsv2_pt_123456"
    clean = redact_log_text(text)

    assert "abc123" not in clean
    assert "p@ss" not in clean
    assert "sk-1234567890" not in clean
    assert "lsv2_pt_123456" not in clean


def test_system_log_service_filters_json_lines(tmp_path, monkeypatch) -> None:
    log_file = tmp_path / "app.jsonl"
    log_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "timestamp": "2026-11-09T18:00:00+08:00",
                        "level": "INFO",
                        "event": "request.completed",
                        "component": "request",
                        "logger": "app.request",
                        "message": "POST /api/v1/jobs -> 201",
                        "request_id": "req-1",
                    }
                ),
                json.dumps(
                    {
                        "timestamp": "2026-11-09T18:01:00+08:00",
                        "level": "ERROR",
                        "event": "request.failed",
                        "component": "request",
                        "logger": "app.request",
                        "message": "POST /api/v1/jobs -> 500",
                        "request_id": "req-2",
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("app.services.audit_logs.SYSTEM_LOG_PATH", log_file)

    rows = SystemLogService().list_logs(level="ERROR", request_id="req-2")

    assert len(rows) == 1
    assert rows[0].event == "request.failed"
