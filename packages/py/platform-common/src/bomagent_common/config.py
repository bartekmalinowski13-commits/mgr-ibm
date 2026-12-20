"""Service configuration loaded from environment variables (12-factor).

Secrets are never given defaults: in the cloud they come from AWS Secrets Manager
(injected by ECS as environment variables), locally from an untracked ``.env``.
"""

from __future__ import annotations

from typing import Literal, Self
from urllib.parse import quote, urlsplit

from pydantic import Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from bomagent_common.logging import register_env_secrets, register_settings_secrets
from bomagent_common.secret_files import SecretFileSettingsSource

Environment = Literal["local", "test", "dev", "staging", "prod"]
QueueBackend = Literal["sqs", "postgres"]
PLATFORM_ROLE = "bomagent_platform"

# Placeholder secrets shipped in the local compose stack, docs and examples. They are public:
# outside ``local``/``test`` no service starts with one of them.
KNOWN_DEFAULT_SECRETS: frozenset[str] = frozenset(
    {
        "local-admin",
        "local-migrator",
        "local-app",
        "local-platform",
        "sk-local-only",
        "local-clickhouse",
        "local-valkey",
        "changeme",
        "postgres",
        "password",
    }
)
_SECRET_FIELD_SUFFIXES = ("password", "_key", "secret", "token")


def refuse_known_default_secrets(settings: BaseSettings) -> None:
    """Refuse well-known default secrets outside ``local``/``test``.

    Inspects fields ending in ``password``/``_key``/``secret``/``token`` and the password part
    of ``*_url`` fields. The message names the field, never the value.
    """
    if getattr(settings, "environment", "local") in {"local", "test"}:
        return
    for name in type(settings).model_fields:
        value = getattr(settings, name, None)
        if not isinstance(value, str) or not value:
            continue
        if name.endswith(_SECRET_FIELD_SUFFIXES):
            secret: str | None = value
        elif name.endswith("_url"):
            try:
                secret = urlsplit(value).password
            except ValueError:
                secret = None
        else:
            continue
        if secret in KNOWN_DEFAULT_SECRETS:
            raise ValueError(
                f"{name} uses a well-known default value; set a generated secret "
                "(see docs/platform/runbooks/onprem/install.md)"
            )


class ServiceSettings(BaseSettings):
    """Settings shared by every deployable service."""

    model_config = SettingsConfigDict(
        env_prefix="BOMAGENT_",
        env_file=None,
        extra="ignore",
        hide_input_in_errors=True,  # validation errors never echo (secret) input values
    )

    service_name: str = "bomagent"
    environment: Environment = "local"
    log_level: str = "INFO"
    log_json: bool = True

    # Application role connection (no BYPASSRLS). Example:
    # postgresql+psycopg://bomagent_app:***@localhost:5432/bomagent
    database_url: str | None = Field(default=None, repr=False)  # may carry a password
    # ...or its parts (ECS: host from the stack, password injected from Secrets Manager)
    database_host: str | None = None
    database_port: int = 5432
    database_name: str = "bomagent"
    database_user: str = "bomagent_app"
    database_password: str | None = Field(default=None, repr=False)
    # CA bundle (RDS global bundle in the images). When set, connections built from the parts
    # use ``sslmode=verify-full`` against it; unset (local/test) keeps ``sslmode=require``.
    db_ssl_root_cert: str | None = None
    # Platform role (no BYPASSRLS): tenant onboarding, global KB, consuming the PostgreSQL
    # queue. Same cluster and database as the app role; composed like ``database_url``.
    platform_database_url: str | None = Field(default=None, repr=False)
    platform_database_password: str | None = Field(default=None, repr=False)
    # login names differ behind Supabase's pooler: ``<role>.<project-ref>``
    platform_database_user: str = PLATFORM_ROLE

    # Message transport: ``sqs`` (AWS, default) or ``postgres`` (``app.queue_messages``,
    # the Supabase pilot deployment without SQS; consumers need the platform role).
    queue_backend: QueueBackend = "sqs"
    queue_poll_interval_s: float = 1.0  # postgres backend: re-query interval while waiting
    # postgres backend: LISTEN/NOTIFY wakes waiting consumers early (polling stays as the
    # fallback). Off by default: transaction poolers (Supabase) break LISTEN.
    queue_notify: bool = False

    # OpenTelemetry: OTLP/HTTP endpoint of the collector, e.g. http://otel-lgtm:4318
    otel_exporter_otlp_endpoint: str | None = Field(default=None)
    otel_console_exporter: bool = False
    # Prometheus scrape endpoint ``GET /metrics`` (off = 404). With a token, scrapes must send
    # ``Authorization: Bearer <token>``; ``BOMAGENT_METRICS_TOKEN_FILE`` is supported.
    metrics_enabled: bool = False
    metrics_token: str | None = Field(default=None, repr=False)

    # AWS-compatible endpoints (moto locally, real AWS in the cloud: leave None)
    aws_region: str = "eu-central-1"
    aws_endpoint_url: str | None = None

    # S3-compatible object storage other than AWS S3 (Supabase pilot: Supabase Storage,
    # ``https://<ref>.supabase.co/storage/v1/s3``, path-style, the project's region).
    # Unset = AWS S3 in ``aws_region`` (or ``aws_endpoint_url``, e.g. moto locally).
    # Credentials come from the standard AWS chain (``AWS_ACCESS_KEY_ID`` /
    # ``AWS_SECRET_ACCESS_KEY`` = the Supabase S3 access keys), never from these settings.
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_force_path_style: bool = False

    # Single-host installs: keep objects in this directory (``<dir>/<bucket>/tenants/...``)
    # instead of S3. Set = the filesystem store wins over every S3 setting. The directory
    # must be a persistent volume; presigned links (org export download) are not available.
    object_store_dir: str | None = None

    # Audit IP minimisation (GDPR, works councils): ``full`` stores the request address,
    # ``truncated`` zeroes the host part (IPv4 /24, IPv6 /48), ``off`` stores none. Applied
    # before the event is hashed; per-IP rate limiting keeps using the full address in memory.
    audit_ip_mode: Literal["full", "truncated", "off"] = "full"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # init kwargs > environment > ``BOMAGENT_X_FILE`` files > defaults
        return (init_settings, env_settings, SecretFileSettingsSource(settings_cls))

    @model_validator(mode="after")
    def _register_secrets_for_log_scrubbing(self) -> Self:
        register_env_secrets()
        register_settings_secrets(self.model_dump())
        return self

    @model_validator(mode="after")
    def _refuse_known_default_secrets(self) -> Self:
        refuse_known_default_secrets(self)
        return self

    @model_validator(mode="after")
    def _metrics_token_not_empty(self) -> Self:
        # an empty secret must never mean "no authentication": fail closed at load
        if (
            self.metrics_enabled
            and self.metrics_token is not None
            and not self.metrics_token.strip()
        ):
            raise ValueError(
                "BOMAGENT_METRICS_TOKEN (or BOMAGENT_METRICS_TOKEN_FILE) is empty; set a token"
                " or leave it unset to serve /metrics without one"
            )
        return self

    @model_validator(mode="after")
    def _compose_database_url(self) -> Self:
        if self.database_url is None and self.database_host and self.database_password:
            self.database_url = postgres_url(
                self.database_user,
                self.database_password,
                self.database_host,
                self.database_port,
                self.database_name,
                ssl_root_cert=self.db_ssl_root_cert,
            )
        if (
            self.platform_database_url is None
            and self.database_host
            and self.platform_database_password
        ):
            self.platform_database_url = postgres_url(
                self.platform_database_user,
                self.platform_database_password,
                self.database_host,
                self.database_port,
                self.database_name,
                ssl_root_cert=self.db_ssl_root_cert,
            )
        return self

    @property
    def is_production_like(self) -> bool:
        return self.environment in {"staging", "prod"}


def postgres_url(
    user: str,
    password: str,
    host: str,
    port: int,
    database: str,
    *,
    ssl_root_cert: str | None = None,
) -> str:
    """psycopg URL with TLS required (Aurora enforces ``rds.force_ssl``).

    With ``ssl_root_cert`` the server certificate and host name are verified against that
    CA bundle (``sslmode=verify-full``) instead of only encrypting the channel.
    """
    tls = (
        f"sslmode=verify-full&sslrootcert={quote(ssl_root_cert, safe='/')}"
        if ssl_root_cert
        else "sslmode=require"
    )
    return (
        f"postgresql+psycopg://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(database, safe='')}?{tls}"
    )
