"""Public API models (OpenAPI 3.1 contract, ADR-0015)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bomagent_bom.model import BomItem, BomVersion, Provenance, Requirements


def _no_nul(value: Any) -> Any:
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL characters are not allowed")
    elif isinstance(value, dict):
        for v in value.values():
            _no_nul(v)
    elif isinstance(value, list):
        for v in value:
            _no_nul(v)
    return value


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _reject_nul(cls, value: Any) -> Any:
        """PostgreSQL text cannot store NUL; reject it as a 422 instead of failing later."""
        return _no_nul(value)


class Membership(_M):
    org_id: uuid.UUID
    slug: str
    name: str
    roles: list[str]


class Me(_M):
    sub: str
    email: str
    name: str
    organizations: list[Membership]


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class OrganizationCreate(_M):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")

    @field_validator("name")
    @classmethod
    def _single_line(cls, value: str) -> str:
        """The name goes into e-mail subjects (invitations): no control characters or line
        breaks, which would break or inject mail headers (review M-1)."""
        if _CONTROL.search(value):
            raise ValueError("control characters and line breaks are not allowed")
        return value


class Organization(_M):
    id: uuid.UUID
    slug: str
    name: str
    plan: str


class ProjectCreate(_M):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)


class ProjectUpdate(_M):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class Project(_M):
    id: uuid.UUID
    name: str
    description: str
    created_by: str
    created_at: datetime
    #: added by the platform as a sample (``[Sample] ...``); only these can be deleted
    is_sample: bool = False
    #: the sample's catalogue key (``ecg-frontend``...), stable across renames; null otherwise
    sample_key: str | None = None


class SamplesAdded(_M):
    added: list[str]
    existing: list[str]


class Revision(_M):
    """A version of a project's design files (ADR-0021): a draft takes uploads; the first run
    on it freezes it for good."""

    id: uuid.UUID
    project_id: uuid.UUID
    seq: int
    label: str
    note: str
    status: Literal["draft", "frozen"]
    created_by: str
    created_at: datetime
    frozen_at: datetime | None
    files: int  # design files in this revision
    ready: bool  # at least one file and every file parsed: a run can start on it


class RevisionCreate(_M):
    label: str | None = Field(default=None, min_length=1, max_length=40)
    note: str = Field(default="", max_length=2000)


class RevisionUpdate(_M):
    label: str | None = Field(default=None, min_length=1, max_length=40)
    note: str | None = Field(default=None, max_length=2000)


class FileInfo(_M):
    id: uuid.UUID
    revision_id: uuid.UUID
    name: str
    size_bytes: int
    sha256: str
    status: str
    detected_format: str | None
    summary: dict[str, Any]
    created_at: datetime


class RunCreate(_M):
    project_id: uuid.UUID
    #: the design revision to read; default: the project's latest ready revision
    revision_id: uuid.UUID | None = None
    variant: Literal["A", "B"]
    model_id: str = "fake-closed"
    runtime: Literal["langgraph_a", "langgraph_b", "claude_agent_sdk_a"] | None = None
    requirements: Requirements = Field(default_factory=Requirements)


class RunInputFile(_M):
    """One design file a run read, as it was: the manifest of the run's input."""

    name: str
    sha256: str
    size_bytes: int


class Run(_M):
    id: uuid.UUID
    project_id: uuid.UUID
    variant: str
    runtime: str
    model_id: str
    status: str
    usage: dict[str, Any]
    error: str | None
    created_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    kb_snapshot_id: str | None = None  # knowledge base the run is pinned to (ADR-0008)
    #: the design revision the run read (ADR-0021); null for runs from before revisions
    revision_id: uuid.UUID | None = None
    revision_label: str | None = None
    input_files: list[RunInputFile] = Field(default_factory=list)


class EvidencePrompt(_M):
    prompt_id: str | None
    prompt_version: str | None


class EvidenceRevision(_M):
    id: uuid.UUID
    label: str | None


class EvidenceRun(_M):
    """The run as stored. ``model_ids`` and ``prompt_versions`` are read from the provenance
    of the BOM lines (the run record keeps one ``model_id`` only)."""

    id: uuid.UUID
    variant: str
    runtime: str
    model_id: str
    model_ids: list[str]
    prompt_versions: list[EvidencePrompt]
    rule_pack: str | None
    rule_pack_version: str | None
    kb_snapshot_id: str | None
    design_revision: EvidenceRevision | None
    input_files: list[RunInputFile]
    started_at: datetime | None
    finished_at: datetime | None


class EvidenceBomVersion(_M):
    id: uuid.UUID
    number: int
    #: SHA-256 of the stored BOM content as canonical JSON (sorted keys, no whitespace)
    content_sha256: str


class EvidenceLine(_M):
    line: int
    refdes: list[str]
    provenance: dict[str, Provenance]


class RunEvidence(_M):
    """Design-history evidence of one run: how each BOM value was produced (no file bytes)."""

    run: EvidenceRun
    bom_version: EvidenceBomVersion
    lines: list[EvidenceLine]
    generated_at: datetime


class BomEnvelope(_M):
    run_id: uuid.UUID
    version: int
    bom: BomVersion
    demo: bool = False  # produced by the deterministic demo model: BOMs are illustrative


class BomItemPatch(_M):
    mpn: str | None = Field(default=None, max_length=80)
    manufacturer: str | None = Field(default=None, max_length=120)
    value: str | None = Field(default=None, max_length=120)
    footprint: str | None = Field(default=None, max_length=255)
    reason: str = Field(min_length=1, max_length=1000)


class BomVersionInfo(_M):
    version: int
    #: version this one was derived from (null for the generated version 1)
    parent_version: int | None
    reason: str
    created_by: str
    created_at: datetime
    lines: int
    findings: int


class BomFieldChange(_M):
    field: str
    before: str
    after: str


class BomLineChange(_M):
    line: int
    refdes: list[str]
    fields: list[BomFieldChange]


class BomDiffOut(_M):
    run_id: uuid.UUID
    from_version: int
    to_version: int
    added: list[BomItem]
    removed: list[BomItem]
    changed: list[BomLineChange]


class AuditEventOut(_M):
    seq: int
    occurred_at: datetime
    actor_type: str
    actor_id: str
    action: str
    object_type: str
    object_id: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None


class ChainStatus(_M):
    ok: bool
    checked: int
    first_broken_seq: int | None
    #: externally stored anchors the chain was compared with (0 = recomputation only)
    anchors_checked: int = 0
    #: the anchor store could not be read: only the recomputation was done
    anchors_error: bool = False


Role = Literal["owner", "admin", "engineer", "reviewer", "viewer"]


class Member(_M):
    user_sub: str
    email: str
    display_name: str
    roles: list[Role]
    created_at: datetime


class MemberUpdate(_M):
    roles: list[Role] = Field(min_length=1, max_length=5)


class InvitationCreate(_M):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    roles: list[Role] = Field(min_length=1, max_length=5)


class Invitation(_M):
    id: uuid.UUID
    email: str
    roles: list[Role]
    status: Literal["pending", "accepted", "revoked"]
    invited_by: str
    created_at: datetime
    expires_at: datetime


class InvitationCreated(Invitation):
    token: str = Field(description="Secret for the invitee; returned only once.")


class InvitationAccept(_M):
    token: str = Field(min_length=20, max_length=200)


class ModelOption(_M):
    id: str
    display_name: str = Field(description='Human-readable name, e.g. "Mistral Large EU".')
    provider: str
    license_class: Literal["closed", "open-weight"]
    residency: str
    tier: str | None
    available: bool = Field(
        default=True, description="False for planned models shown as coming soon; not runnable."
    )


class RunStep(_M):
    node: str
    duration_s: float
    llm_calls: int


class Counts(_M):
    tp: int
    fp: int
    fn: int


class FieldAccuracy(_M):
    correct: int
    compared: int
    reference_total: int


class ReferenceDiff(_M):
    refdes: str
    field: str
    predicted: str
    expected: str


class Evaluation(_M):
    run_id: uuid.UUID
    version: int
    reference_lines: int
    summary: dict[str, float | None] = Field(
        description="Thesis metrics (line P/R/F1, designator F1, MPN coverage, field accuracy,"
        " usage); null where a metric is undefined"
    )
    lines: Counts
    designators: Counts
    fields: dict[str, FieldAccuracy]
    diffs: list[ReferenceDiff]


class KbDocument(_M):
    id: uuid.UUID
    scope: Literal["global", "tenant"]
    title: str
    kind: str
    manufacturer: str
    status: Literal["pending", "indexing", "indexed", "failed"]
    error: str | None
    size_bytes: int
    chunks: int
    created_at: datetime
    indexed_at: datetime | None


class UsageReport(_M):
    plan: Literal["pilot", "team", "business", "enterprise"]
    usage: dict[str, float]
    limits: dict[str, float]


class ExportJob(_M):
    """State of an organisation data export (SEC-14)."""

    id: uuid.UUID
    status: Literal["queued", "running", "completed", "failed"]
    requested_by: str
    requested_at: datetime
    finished_at: datetime | None = None
    expires_at: datetime | None = None
    size_bytes: int | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    error: str | None = None


class ExportDownload(_M):
    """Short-lived signed link to the finished export ZIP."""

    url: str
    expires_in_s: int


KeyRole = Literal["engineer", "reviewer", "viewer"]


class ApiKeyCreate(_M):
    name: str = Field(min_length=1, max_length=100)
    roles: list[KeyRole] = Field(min_length=1, max_length=3)
    expires_in_days: int | None = Field(default=None, ge=1, le=730)


class ApiKey(_M):
    id: uuid.UUID
    name: str
    prefix: str
    roles: list[KeyRole]
    created_by: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


class ApiKeyCreated(ApiKey):
    key: str = Field(description="Secret API key; returned only once.")


class Page[T](_M):
    items: list[T]
    next_cursor: str | None


class DevToken(_M):
    sub: str = Field(min_length=1, max_length=255)
    email: str
    name: str = ""
    email_verified: bool = True
    #: local/test: sign in "through" an organisation's identity provider
    identity_provider: str | None = None
    #: local/test: sign in with a second factor (adds ``aal: aal2``, as Supabase does)
    mfa: bool = False


class Token(_M):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105 - token type, not a secret


def problem_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """Declared RFC 9457 error responses for the OpenAPI contract."""
    from bomagent_common.problems import Problem

    return {
        code: {
            "model": Problem,
            "content": {"application/problem+json": {}},
            "description": "Problem details (RFC 9457)",
        }
        for code in codes
    }


COMMON_ERRORS = problem_responses(400, 401, 403, 404, 422)


# ------------------------------------------------------------------ single sign-on
DOMAIN_PATTERN = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"


class SsoConnectionIn(_M):
    """SAML: ``metadata_url``. OIDC: ``oidc_issuer``, ``oidc_client_id`` and (on create or
    change) ``oidc_client_secret`` - passed to the identity broker, never stored or
    returned by the API."""

    protocol: Literal["saml", "oidc"]
    metadata_url: str | None = Field(default=None, pattern=r"^https://", max_length=2048)
    oidc_issuer: str | None = Field(default=None, pattern=r"^https://", max_length=2048)
    oidc_client_id: str | None = Field(default=None, min_length=1, max_length=255)
    oidc_client_secret: str | None = Field(default=None, min_length=1, max_length=1024)
    default_role: Literal["engineer", "reviewer", "viewer"] = "viewer"
    enforce: bool = False


class SsoConnection(_M):
    protocol: Literal["saml", "oidc"]
    provider_name: str
    metadata_url: str | None = None
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    default_role: str
    enforce: bool
    status: Literal["draft", "active", "failed"]
    error: str | None = None
    #: what to register at the identity provider (SAML ACS / OIDC redirect URI, entity id)
    sp_acs_url: str | None = None
    sp_entity_id: str | None = None


class SsoDomainIn(_M):
    domain: str = Field(min_length=4, max_length=253, pattern=DOMAIN_PATTERN)


class SsoDomain(_M):
    domain: str
    verified: bool
    txt_name: str
    txt_value: str


class SsoSettings(_M):
    connection: SsoConnection | None
    domains: list[SsoDomain]


class SsoDiscoveryIn(_M):
    """Only the e-mail domain leaves the browser, never the address (SEC-03/05)."""

    domain: str = Field(min_length=4, max_length=253, pattern=DOMAIN_PATTERN)

    @field_validator("domain", mode="before")
    @classmethod
    def _normalise(cls, value: object) -> object:
        return value.strip().lower().rstrip(".") if isinstance(value, str) else value


class SsoDiscovery(_M):
    sso: bool
    provider: str | None = None
