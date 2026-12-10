import pytest
from pydantic import Field


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    import os

    for name in list(os.environ):
        if name.startswith("BOMAGENT_"):
            monkeypatch.delenv(name)


def _secret_file(tmp_path, content: str, name: str = "secret"):
    path = tmp_path / name
    path.write_text(content)
    return str(path)


def test_value_is_read_from_the_file(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", _secret_file(tmp_path, "s3cret-value"))
    assert ServiceSettings().database_password == "s3cret-value"


def test_trailing_newline_is_stripped_once(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", _secret_file(tmp_path, "abc\n\n"))
    assert ServiceSettings().database_password == "abc\n"


def test_env_and_file_together_are_refused(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", "from-env")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", _secret_file(tmp_path, "from-file"))
    with pytest.raises(
        ValueError,
        match="set either BOMAGENT_DATABASE_PASSWORD or BOMAGENT_DATABASE_PASSWORD_FILE, not both",
    ):
        ServiceSettings()


def test_unreadable_file_names_the_variable_not_the_content(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    missing = str(tmp_path / "missing")
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", missing)
    with pytest.raises(ValueError, match=r"BOMAGENT_DATABASE_PASSWORD_FILE|well-known") as info:
        ServiceSettings()
    message = str(info.value)
    assert "BOMAGENT_DATABASE_PASSWORD_FILE" in message
    assert missing in message

    directory = tmp_path / "dir"
    directory.mkdir()
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", str(directory))
    with pytest.raises(ValueError, match="BOMAGENT_DATABASE_PASSWORD_FILE"):
        ServiceSettings()


def test_init_kwargs_and_env_win_over_the_file(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD_FILE", _secret_file(tmp_path, "from-file"))
    assert ServiceSettings(database_password="from-init").database_password == "from-init"


def test_subclass_settings_inherit_file_support(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    class WorkerSettings(ServiceSettings):
        llm_gateway_key: str | None = Field(default=None, repr=False)

    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY_FILE", _secret_file(tmp_path, "gw-key\n"))
    assert WorkerSettings().llm_gateway_key == "gw-key"


def test_file_for_a_non_text_setting_is_refused(monkeypatch, tmp_path):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_DATABASE_PORT_FILE", _secret_file(tmp_path, "5432"))
    with pytest.raises(ValueError, match="BOMAGENT_DATABASE_PORT_FILE"):
        ServiceSettings()


@pytest.mark.parametrize("environment", ["dev", "prod"])
@pytest.mark.parametrize("default", ["local-app", "sk-local-only", "changeme", "postgres"])
def test_known_default_password_refused_outside_local(monkeypatch, environment, default):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", environment)
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", default)
    with pytest.raises(ValueError, match="database_password uses a well-known default value"):
        ServiceSettings()


def test_known_default_key_in_a_subclass_is_refused(monkeypatch):
    from bomagent_common.config import ServiceSettings

    class WorkerSettings(ServiceSettings):
        llm_gateway_key: str | None = None  # no repr=False on purpose

    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "staging")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", "sk-local-only")
    with pytest.raises(ValueError, match="llm_gateway_key uses a well-known default value"):
        WorkerSettings()


@pytest.mark.parametrize("environment", ["local", "test"])
def test_known_default_allowed_in_local_and_test(monkeypatch, environment):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", environment)
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", "local-app")
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", "postgresql+psycopg://u:local-app@h/d")
    assert ServiceSettings().database_password == "local-app"


def test_generated_secret_is_accepted_outside_local(monkeypatch):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    generated = "Zk3-generated-9fQ"  # gitleaks:allow (made-up test value)
    monkeypatch.setenv("BOMAGENT_DATABASE_PASSWORD", generated)
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", f"postgresql+psycopg://u:{generated}@h/d")
    assert ServiceSettings().database_password == generated


@pytest.mark.parametrize("field", ["database_url", "platform_database_url"])
def test_default_password_inside_database_url_is_refused(monkeypatch, field):
    from bomagent_common.config import ServiceSettings

    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv(f"BOMAGENT_{field.upper()}", "postgresql+psycopg://u:local-platform@h/d")
    with pytest.raises(ValueError, match=f"{field} uses a well-known default value"):
        ServiceSettings()


def test_error_message_never_contains_the_secret(monkeypatch):
    from bomagent_common.config import ServiceSettings

    class WorkerSettings(ServiceSettings):
        llm_gateway_key: str | None = None

    monkeypatch.setenv("BOMAGENT_ENVIRONMENT", "prod")
    monkeypatch.setenv("BOMAGENT_LLM_GATEWAY_KEY", "sk-local-only")
    monkeypatch.setenv("BOMAGENT_DATABASE_URL", "postgresql+psycopg://u:changeme@h/d")
    for settings_cls in (ServiceSettings, WorkerSettings):
        with pytest.raises(ValueError, match=r"BOMAGENT_DATABASE_PASSWORD_FILE|well-known") as info:
            settings_cls()
        message = str(info.value) + repr(info.value)
        assert "sk-local-only" not in message
        assert "changeme" not in message


def test_loaded_secret_file_values_are_registered_for_scrubbing(tmp_path, monkeypatch):
    from pydantic_settings import BaseSettings

    from bomagent_common.logging import scrub_text
    from bomagent_common.secret_files import SecretFileSettingsSource

    class _S(BaseSettings):
        model_config = {"env_prefix": "BOMAGENT_"}
        db_password: str = ""

    f = tmp_path / "pw"
    f.write_text("very-long-file-secret\n")
    monkeypatch.setenv("BOMAGENT_DB_PASSWORD_FILE", str(f))
    SecretFileSettingsSource(_S)()
    assert "very-long-file-secret" not in scrub_text("oops very-long-file-secret")
