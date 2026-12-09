from __future__ import annotations

import json
import uuid

from bomagent_common.logging import configure_logging, get_logger, redact
from bomagent_common.tenancy import TenantContext, tenant_scope


def test_redact_drops_content_and_masks_secrets():
    event = {
        "event": "x",
        "prompt": "secret design",
        "api_key": "sk-123",
        "db_password": "p",
        "nested": {"Authorization": "Bearer abc", "ok": 1},
        "count": 3,
    }
    out = redact(None, "info", event)
    assert out["prompt"] == "[redacted]"
    assert out["api_key"] == "***"
    assert out["db_password"] == "***"
    assert out["nested"] == {"Authorization": "***", "ok": 1}
    assert out["count"] == 3


def test_redact_handles_lists_and_key_suffixes():
    out = redact(
        None,
        "info",
        {
            "items": [{"token": "t", "n": 1}, ("x", {"private_key": "k"})],
            "aws_secret_access_key": "s",
            "x-api-key": "k",
            "dsn": "postgresql://u:p@h/db",
        },
    )
    assert out["items"][0] == {"token": "***", "n": 1}
    assert out["items"][1][1] == {"private_key": "***"}
    assert out["aws_secret_access_key"] == "***"
    assert out["x-api-key"] == "***"
    assert out["dsn"] == "***"


def test_json_log_contains_tenant_and_no_content(capsys):
    configure_logging("svc-test", level="INFO", json=True)
    ctx = TenantContext(tenant_id=uuid.uuid4(), actor_id="u")
    with tenant_scope(ctx):
        get_logger("t").info("hello", content="CONFIDENTIAL", items=2)
    line = capsys.readouterr().out.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "hello"
    assert record["tenant_id"] == str(ctx.tenant_id)
    assert record["service"] == "svc-test"
    assert "CONFIDENTIAL" not in line


def _fail(exc: Exception) -> None:
    raise exc


def _last_json(capsys) -> dict:
    line = capsys.readouterr().out.strip().splitlines()[-1]
    return json.loads(line)


def test_stdlib_logger_emits_json(capsys):
    import logging

    configure_logging("svc-test", level="INFO", json=True)
    logging.getLogger("httpx").info("hello from stdlib")
    record = _last_json(capsys)
    assert record["event"] == "hello from stdlib"
    assert record["logger"] == "httpx"
    assert record["level"] == "info"
    assert record["service"] == "svc-test"
    assert "timestamp" in record


def test_uvicorn_access_log_is_json(capsys):
    import logging

    configure_logging("svc-test", level="INFO", json=True)
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:1234", "GET", "/healthz", "1.1", 200
    )
    record = _last_json(capsys)
    assert record["logger"] == "uvicorn.access"
    assert record["event"] == '127.0.0.1:1234 - "GET /healthz HTTP/1.1" 200'


def test_traceback_scrubs_url_credentials(capsys):
    import logging

    configure_logging("svc-test", level="INFO", json=True)
    try:
        _fail(RuntimeError("connect failed: postgresql://app:hunter2hunter2@db:5432/x"))
    except RuntimeError:
        logging.getLogger("x").exception("boom postgresql://app:hunter2hunter2@db/x")
        get_logger("y").exception("again")
    out = capsys.readouterr().out
    assert "hunter2hunter2" not in out
    assert "***@db" in out
    for line in out.strip().splitlines():
        json.loads(line)


def test_traceback_scrubs_registered_secret(capsys):
    from bomagent_common.logging import register_secret

    register_secret("s3cr3t-value-xyz")
    configure_logging("svc-test", level="INFO", json=True)
    secret = "s3cr3t-value-xyz"  # noqa: F841 - a frame local must never be rendered
    try:
        _fail(ValueError("bad value s3cr3t-value-xyz"))
    except ValueError:
        get_logger("y").exception("failed")
    out = capsys.readouterr().out
    assert "s3cr3t-value-xyz" not in out
    assert "ValueError" in out


def test_scrub_text_patterns():
    from bomagent_common.logging import register_secret, scrub_text

    assert scrub_text("redis://u:p@h/0") == "redis://***@h/0"
    assert "abc12345" not in scrub_text("password=abc12345 and api_key: abc12345")
    assert "tok123456" not in scrub_text("Authorization: Bearer tok123456")
    register_secret("short")  # shorter than 8 chars: ignored
    assert scrub_text("a short word") == "a short word"
    register_secret("")
    assert scrub_text("plain") == "plain"


def test_console_mode_unchanged(capsys):
    import logging

    configure_logging("svc-test", level="INFO", json=False)
    get_logger("t").info("console event", items=2)
    logging.getLogger("lib").info("plain stdlib line")
    out = capsys.readouterr().out
    assert "console event" in out
    assert "plain stdlib line" in out
    assert not out.lstrip().startswith("{")
