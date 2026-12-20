"""``bomagent-ops bundle`` and ``airgap-check`` (ONP-11)."""

from __future__ import annotations

import json
import re
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

from bomagent_cli.ops import app

runner = CliRunner()

EXPECTED = {"versions.json", "settings.json", "database.json", "readyz.json"}
SECRET = "supersecret-Zq81"
URL_SECRET = "urlpw-Xk29"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    import os

    for name in list(os.environ):
        if name.startswith("BOMAGENT_"):
            monkeypatch.delenv(name)


def _read_zip(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as zf:
        return {n: zf.read(n).decode("utf-8") for n in zf.namelist()}


def _bundle(tmp_path: Path, *extra: str) -> dict[str, str]:
    out = tmp_path / "bundle.zip"
    result = runner.invoke(app, ["bundle", "--out", str(out), *extra])
    assert result.exit_code == 0, result.output
    return _read_zip(out)


def test_bundle_contains_the_expected_files(tmp_path, monkeypatch):
    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("BOMAGENT_LOG_JSON", "true")
    files = _bundle(tmp_path)
    assert set(files) == EXPECTED
    for body in files.values():
        json.loads(body)  # every file is valid JSON
    versions = json.loads(files["versions.json"])
    assert versions["python"].startswith("3.")
    assert "platform" in versions
    assert "bomagent-cli" in versions["packages"]
    settings = json.loads(files["settings.json"])
    assert settings["BOMAGENT_ENVIRONMENT"] == "prod"
    assert settings["BOMAGENT_LOG_JSON"] == "true"
    # no database configured: reported, not an error
    assert json.loads(files["database.json"])["status"] == "not-configured"
    assert json.loads(files["readyz.json"])["status"] == "not-requested"


def test_bundle_redacts_secrets(tmp_path, monkeypatch):
    secret_file = tmp_path / "pw.txt"
    secret_file.write_text(SECRET)
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", SECRET)
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", SECRET)
    monkeypatch.setenv("BOMAGENT_SOME_CLIENT_SECRET", SECRET)
    monkeypatch.setenv("BOMAGENT_SERVICE_TOKEN", SECRET)
    monkeypatch.setenv("BOMAGENT_SMTP_USERNAME", "mailer@example.com")
    monkeypatch.setenv("BOMAGENT_SMTP_SENDER", "Jane Doe <jane@example.com>")
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", f"postgresql://app:{URL_SECRET}@db.internal:5432/x")
    monkeypatch.setenv(
        "BOMAGENT_PLATFORM_DATABASE_URL",
        f"postgresql://plat:{URL_SECRET}@db.internal/x?sslmode=require&password={URL_SECRET}",
    )
    monkeypatch.setenv("BOMAGENT_UNKNOWN_FREE_TEXT", f"hello {SECRET} world")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", str(secret_file))
    files = _bundle(tmp_path)
    for name, body in files.items():
        assert SECRET not in body, name
        assert URL_SECRET not in body, name
        assert "mailer@example.com" not in body, name
        assert "jane@example.com" not in body, name
    settings = json.loads(files["settings.json"])
    assert settings["BOMAGENT_DATABASE_PASSWORD"] == "<redacted>"
    assert settings["BOMAGENT_UNKNOWN_FREE_TEXT"] == "<redacted>"
    # the host stays for diagnostics, the userinfo does not
    assert settings["BOMAGENT_DATABASE_URL"] == "postgresql://db.internal:5432"
    assert "db.internal" in settings["BOMAGENT_PLATFORM_DATABASE_URL"]
    # a *_FILE variable keeps its path (a path is not a secret), never the content
    assert settings["BOMAGENT_DATABASE_PASSWORD_FILE"] == str(secret_file)


def test_bundle_redacts_unknown_and_unlisted_settings(tmp_path, monkeypatch):
    leaks = {
        "BOMAGENT_SMTP_PASS": "hunter",
        "BOMAGENT_ADMIN_PW": "abc",
        "BOMAGENT_X_AUTH": "bearer",
        "BOMAGENT_PEPPER": "verysecretletters",
        "BOMAGENT_FOO": "plainword",
        "BOMAGENT_LICENSE": "abcdefgh",
        "BOMAGENT_FOO_NUMBER": "424242",
    }
    for name, value in leaks.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "https://gw.example/v1/tok_abc123/x?k=1#frag")
    monkeypatch.setenv("BOMAGENT_QUEUE_BACKEND", "postgres")
    monkeypatch.setenv("BOMAGENT_DATABASE_PORT", "5432")
    files = _bundle(tmp_path)
    settings = json.loads(files["settings.json"])
    for name, value in leaks.items():
        assert settings[name] == "<redacted>", name
        assert value not in files["settings.json"]
    assert settings["BOMAGENT_LLM_GATEWAY_URL"] == "https://gw.example"
    assert "tok_abc123" not in files["settings.json"]
    assert settings["BOMAGENT_QUEUE_BACKEND"] == "postgres"  # allowlisted
    assert settings["BOMAGENT_DATABASE_PORT"] == "5432"


def test_bundle_failures_do_not_leak_the_connection_string(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "BOMAGENT_PLATFORM_DATABASE_URL",
        f"postgresql+psycopg://plat:{URL_SECRET}@127.0.0.1:1/x?connect_timeout=1",
    )
    files = _bundle(tmp_path)
    database = json.loads(files["database.json"])
    assert database["status"] == "error"
    for body in files.values():
        assert URL_SECRET not in body


def test_bundle_readyz_records_status_without_leaking(tmp_path, monkeypatch):
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"status": "ok", "dsn": f"x://u:{URL_SECRET}@h/db"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        files = _bundle(tmp_path, "--url", f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()
    readyz = json.loads(files["readyz.json"])
    assert readyz["http_status"] == 200
    assert readyz["body"]["status"] == "ok"
    assert URL_SECRET not in files["readyz.json"]


def test_bundle_refuses_to_overwrite_without_force(tmp_path):
    out = tmp_path / "bundle.zip"
    out.write_text("x")
    result = runner.invoke(app, ["bundle", "--out", str(out)])
    assert result.exit_code == 2
    assert out.read_text() == "x"


async def test_bundle_has_no_tenant_data(tmp_path, monkeypatch, db_urls, make_tenant):
    tenant_slug = f"acme-secret-{uuid.uuid4().hex[:8]}"
    tenant = await make_tenant(tenant_slug)
    marker = f"bom-marker-{uuid.uuid4().hex[:8]}"
    engine = create_engine(db_urls.admin)
    with engine.begin() as conn:  # administrator: seeds a queued message with tenant content
        conn.execute(
            text(
                "INSERT INTO app.queue_messages (id, tenant_id, queue, message)"
                " VALUES (:id, :t, 'bundle-test', CAST(:m AS jsonb))"
            ),
            {
                "id": uuid.uuid4(),
                "t": tenant.tenant_id,
                "m": json.dumps({"tenant_id": str(tenant.tenant_id), "file": marker}),
            },
        )
    engine.dispose()
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", db_urls.platform)
    files = _bundle(tmp_path)
    database = json.loads(files["database.json"])
    assert database["status"] == "ok"
    assert database["alembic_head"]
    # the platform role may not read public.alembic_version; a role that can reports the head
    assert database["alembic_current"] in {database["alembic_head"], "unreadable"}
    assert database["postgresql"].startswith(("1", "2"))  # server version, e.g. 17.x
    assert "pgvector" in database
    queue = {q["queue"]: q for q in database["queues"]}
    assert queue["bundle-test"]["messages"] >= 1
    assert queue["bundle-test"]["oldest_age_s"] >= 0
    for name, body in files.items():
        assert str(tenant.tenant_id) not in body, name
        assert tenant_slug not in body, name
        assert marker not in body, name
        assert db_urls.platform.split("@")[0].split(":")[-1] not in body, name  # the role password


def test_bundle_reports_the_alembic_revision_when_the_role_may_read_it(
    tmp_path, monkeypatch, db_urls
):
    monkeypatch.setenv("BOMAGENT_PLATFORM_DATABASE_URL", db_urls.migrator)
    database = json.loads(_bundle(tmp_path)["database.json"])
    assert database["alembic_current"] == database["alembic_head"]


# ---------------------------------------------------------------- airgap-check


def _table(output: str) -> dict[str, str]:
    rows = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1] in {"private", "public", "unset"}:
            rows[parts[0]] = parts[-1]
    return rows


@pytest.fixture
def onprem_baseline(monkeypatch):
    monkeypatch.setenv("BOMAGENT_QUEUE_BACKEND", "postgres")
    monkeypatch.setenv("BOMAGENT_OBJECT_STORE_DIR", "/var/lib/bomagent")


@pytest.mark.usefixtures("onprem_baseline")
def test_airgap_check_classifies_endpoints(monkeypatch):
    monkeypatch.delenv("BOMAGENT_OBJECT_STORE_DIR")  # it would take precedence over S3
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "http://litellm:4000")
    monkeypatch.setenv("BOMAGENT_OTEL_EXPORTER_OTLP_ENDPOINT", "http://10.0.0.5:4318")
    monkeypatch.setenv("BOMAGENT_S3_ENDPOINT_URL", "https://s3.amazonaws.com")
    monkeypatch.setenv("BOMAGENT_OIDC_ISSUER", "https://idp.corp.internal/realms/x")
    monkeypatch.setenv("BOMAGENT_OIDC_JWKS_URL", "https://login.microsoftonline.com/keys")
    monkeypatch.setenv("BOMAGENT_SMTP_HOST", "smtp.corp.lan")
    monkeypatch.setenv("BOMAGENT_MALWARE_SCAN_CLAMD_ADDR", "tcp://clamav:3310")
    monkeypatch.setenv("BOMAGENT_SUPABASE_URL", "https://abc.supabase.co")
    monkeypatch.setenv("BOMAGENT_EGRESS_ALLOWED_HOSTS", "mail.partner.example,.trusted.example")
    monkeypatch.setenv("BOMAGENT_OIDC_USERINFO_URL", "https://mail.partner.example/userinfo")
    result = runner.invoke(app, ["airgap-check"])
    assert result.exit_code == 0, result.output  # not strict
    rows = _table(result.output)
    assert rows["llm-gateway"] == "private"
    assert rows["otlp"] == "private"
    assert rows["s3"] == "public"
    assert rows["oidc-issuer"] == "private"
    assert rows["oidc-jwks"] == "public"
    assert rows["oidc-userinfo"] == "private"  # allowed host
    assert rows["smtp"] == "private"
    assert rows["clamd"] == "private"
    assert rows["supabase"] == "public"
    assert rows["anchor"] == "unset"
    assert "abc.supabase.co" in result.output


@pytest.mark.usefixtures("onprem_baseline")
def test_airgap_check_does_not_print_credentials(monkeypatch):
    monkeypatch.delenv("BOMAGENT_OBJECT_STORE_DIR")
    monkeypatch.setenv("BOMAGENT_S3_ENDPOINT_URL", f"https://key:{URL_SECRET}@s3.example.com")
    result = runner.invoke(app, ["airgap-check"])
    assert URL_SECRET not in result.output
    assert re.search(r"https://s3\.example\.com\b", result.output)


@pytest.mark.usefixtures("onprem_baseline")
def test_airgap_check_strict_exit_code(monkeypatch):
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_URL", "http://litellm:4000")
    assert runner.invoke(app, ["airgap-check", "--strict"]).exit_code == 0
    monkeypatch.setenv(
        "BOMAGENT_AUDIT_ANCHOR_ENDPOINT_URL", "https://s3.eu-central-1.amazonaws.com"
    )
    result = runner.invoke(app, ["airgap-check", "--strict"])
    assert result.exit_code == 1
    assert _table(result.output)["anchor"] == "public"
    assert runner.invoke(app, ["airgap-check"]).exit_code == 0


def test_airgap_check_flags_implicit_aws_destinations(monkeypatch):
    monkeypatch.delenv("BOMAGENT_QUEUE_BACKEND", raising=False)
    result = runner.invoke(app, ["airgap-check", "--strict"])
    rows = _table(result.output)
    assert result.exit_code == 1
    assert rows["queue-backend"] == "public"  # sqs by default, no private AWS endpoint
    assert rows["s3"] == "public"  # no endpoint and no object store dir: AWS S3
    assert "AWS default" in result.output


@pytest.mark.usefixtures("onprem_baseline")
def test_airgap_check_lists_sqs_queue_urls(monkeypatch):
    monkeypatch.setenv("BOMAGENT_INGEST_QUEUE_URL", "https://sqs.eu-central-1.amazonaws.com/1/q")
    monkeypatch.setenv("BOMAGENT_RUNS_QUEUE_URL", "http://elasticmq:9324/q")
    monkeypatch.setenv("BOMAGENT_KB_QUEUE_URL", "http://elasticmq:9324/kb")
    monkeypatch.setenv("BOMAGENT_QUEUE_URL", "http://elasticmq:9324/w")
    rows = _table(runner.invoke(app, ["airgap-check"]).output)
    assert rows["ingest-queue"] == "public"
    assert rows["runs-queue"] == "private"
    assert rows["kb-queue"] == "private"
    assert rows["worker-queue"] == "private"


@pytest.mark.usefixtures("onprem_baseline")
def test_airgap_check_anchor_bucket_without_endpoint_is_aws(monkeypatch):
    monkeypatch.setenv("BOMAGENT_AUDIT_ANCHOR_BUCKET", "anchors")
    result = runner.invoke(app, ["airgap-check", "--strict"])
    assert result.exit_code == 1
    assert _table(result.output)["anchor"] == "public"
    monkeypatch.setenv("BOMAGENT_AWS_ENDPOINT_URL", "http://minio:9000")
    assert _table(runner.invoke(app, ["airgap-check"]).output)["anchor"] == "private"
