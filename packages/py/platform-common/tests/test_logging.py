from __future__ import annotations

import json
import re
import uuid

import pytest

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


DSN = "postgresql+psycopg://app:Sup3rPassw0rd@db:5432/x"


def test_every_event_field_is_scrubbed_recursively(capsys):
    configure_logging("svc-test", level="INFO", json=True)
    nested = {"a": [DSN, ("x", {"b": DSN})]}
    get_logger("app").info(
        "x", url=DSN, detail=nested, raw=DSN.encode(), err=str(RuntimeError("dsn " + DSN))
    )
    out = capsys.readouterr().out
    assert "Sup3rPassw0rd" not in out
    assert "***@db" in out
    assert nested["a"][0] == DSN  # the caller's objects are not mutated


def test_exception_object_field_is_scrubbed(capsys):
    configure_logging("svc-test", level="INFO", json=True)
    get_logger("app").info("x", error=RuntimeError("dsn " + DSN))
    assert "Sup3rPassw0rd" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        "GET /v1?access_token=ACCESSTOK12 x",
        "client_secret=CLIENTSEC123",
        "X-Api-Key: HDRKEY12345",
        "GET /v1?api-key=APIKEYDASH1",
        "GET /v1?key=KEYVALUE123",
        "GET /v1?sig=SIGVALUE123",
        "GET /v1?token=TOKVALUE123&x=1",
        "apikey=APIKEYUND123",
        '{"password": "JSONPASS1234"}',
        "{'client_secret': 'DICTSECRET12'}",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==",
        "Authorization: Bearer BEARERTOK123",
        "X.Auth.Token=DOTTED12345",
        "Credential=CREDVALUE123",
        "postgresql://app:p@ss-word9@db/x",
    ],
)
def test_scrub_text_masks_secret_shapes(text):
    from bomagent_common.logging import scrub_text

    out = scrub_text(text)
    for leaked in (
        "ACCESSTOK12", "CLIENTSEC123", "HDRKEY12345", "APIKEYDASH1", "KEYVALUE123",
        "SIGVALUE123", "TOKVALUE123", "APIKEYUND123", "JSONPASS1234", "DICTSECRET12",
        "dXNlcjpwYXNzd29yZA", "BEARERTOK123", "DOTTED12345", "CREDVALUE123", "ss-word9", "p@ss",
    ):  # fmt: skip
        assert leaked not in out, (text, out)


def test_scrub_text_keeps_ordinary_text_and_structure():
    from bomagent_common.logging import scrub_text

    assert scrub_text("parsed 3 files in 12 ms") == "parsed 3 files in 12 ms"
    assert "{" in scrub_text("secret: {'password': 'x'}")


def test_scrub_text_is_linear_on_adversarial_input():
    import time

    from bomagent_common.logging import scrub_text

    t = time.monotonic()
    scrub_text("a" * 200000)
    scrub_text("password=" + "a" * 200000)
    scrub_text("://" + "a@" * 50000)
    scrub_text("-" * 200000 + "key")
    assert time.monotonic() - t < 2


def test_httpx_and_uvicorn_lines_are_masked_end_to_end(capsys):
    import logging

    configure_logging("svc-test", level="INFO", json=True)
    logging.getLogger("httpx").info(
        "HTTP Request: GET https://api.example.com/v1?access_token=ACCESSTOK12"
        '&sig=SIGVALUE123 "HTTP/1.1 200 OK"'
    )
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d',
        "1.1.1.1:1",
        "GET",
        "/x?api-key=APIKEYDASH1&token=QSTOKEN1234",
        "1.1",
        200,
    )
    logging.getLogger("lib").info(
        "Authorization: Basic dXNlcjpwYXNzd29yZA== X-Api-Key: HDRKEY12345"
    )
    out = capsys.readouterr().out
    for leaked in (
        "ACCESSTOK12",
        "SIGVALUE123",
        "APIKEYDASH1",
        "QSTOKEN1234",
        "dXNlcjpw",
        "HDRKEY12345",
    ):
        assert leaked not in out
    assert len(out.strip().splitlines()) == 3


def test_exception_chain_on_non_root_logger_is_scrubbed(capsys):
    import logging

    configure_logging("svc-test", level="INFO", json=True)
    try:
        try:
            _fail(ConnectionError("cannot connect to " + DSN))
        except ConnectionError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError:
        logging.getLogger("a.b").exception("db down")
    assert "Sup3rPassw0rd" not in capsys.readouterr().out


def test_secret_registered_after_first_line_is_honoured(capsys):
    from bomagent_common.logging import register_secret

    configure_logging("svc-test", level="INFO", json=True)
    get_logger("a").info("before LATEREGISTERED99")
    register_secret("LATEREGISTERED99")
    get_logger("a").info("after LATEREGISTERED99")
    lines = capsys.readouterr().out.strip().splitlines()
    assert "LATEREGISTERED99" in lines[0]
    assert "LATEREGISTERED99" not in lines[1]


def test_plain_env_secrets_and_url_passwords_are_registered():
    from bomagent_common.logging import register_env_secrets, scrub_text

    register_env_secrets(
        {
            "BOMAGENT_LLM_API_KEY": "plain-env-api-key-1",
            "BOMAGENT_DATABASE_URL": "postgresql://u:pw-in-url-77@h/db",
            "BOMAGENT_AUTH_MODE": "oidc-mode-long",
            "BOMAGENT_PUBLIC_HOSTNAME": "bom.example.com",
            "OTHER_PASSWORD": "not-bomagent-pw1",
        }
    )
    out = scrub_text(
        "a plain-env-api-key-1 b pw-in-url-77 c oidc-mode-long d bom.example.com e not-bomagent-pw1"
    )
    assert "plain-env-api-key-1" not in out
    assert "pw-in-url-77" not in out
    assert "oidc-mode-long" in out
    assert re.search(r"(?<![\w.-])bom\.example\.com(?![\w.-])", out)
    assert "not-bomagent-pw1" in out


def test_foreign_root_handlers_survive_reconfiguration():
    import logging

    foreign = logging.NullHandler()
    logging.getLogger().addHandler(foreign)
    try:
        configure_logging("svc-test", level="INFO", json=True)
        configure_logging("svc-test", level="INFO", json=True)
        handlers = logging.getLogger().handlers
        assert foreign in handlers
        assert sum(getattr(h, "_bomagent_log_handler", False) for h in handlers) == 1
    finally:
        logging.getLogger().removeHandler(foreign)
