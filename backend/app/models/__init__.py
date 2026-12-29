"""SQLModel schemas. Alembic migrations live in backend/alembic."""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Column, LargeBinary, Text, UniqueConstraint
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class EmbeddingType(TypeDecorator):
    """pgvector `vector(1024)` on Postgres, JSON list elsewhere (unit tests)."""

    impl = JSON
    cache_ok = True

    def __init__(self, dim: int = 1024):
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(JSON())


# ---------------------------------------------------------------- enums ---- #
class Severity(enum.StrEnum):
    critical = "critical"
    major = "major"
    minor = "minor"
    warning = "warning"
    info = "info"


class AlertSource(enum.StrEnum):
    aci = "aci"
    avi = "avi"
    grafana = "grafana"


class AlertState(enum.StrEnum):
    pending = "pending"        # seen, not yet confirmed (flap filter)
    verified = "verified"      # confirmed critical, shown in left panel
    suppressed = "suppressed"  # flapping / noise
    resolved = "resolved"


class SuggestionStatus(enum.StrEnum):
    open = "open"
    investigating = "investigating"
    assigned = "assigned"
    dismissed = "dismissed"
    resolved = "resolved"  # finding no longer present on a later audit


class ProposalStatus(enum.StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


# --------------------------------------------------------------- tables ---- #
class User(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    display_name: str = ""
    email: str = ""
    role: str = "engineer"  # viewer | engineer | admin
    last_login: datetime = Field(default_factory=utcnow)
    groups: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # AD groups that granted access
    login_count: int = 0


class AccessRule(SQLModel, table=True):
    """An AD group or a single AD user -> access level, added by an admin (the .env groups are the bootstrap)."""

    __table_args__ = (UniqueConstraint("kind", "group", name="uq_accessrule_kind_group"),)

    id: int | None = Field(default=None, primary_key=True)
    kind: str = "group"  # group | user
    group: str = Field(index=True)  # group: CN or full DN; user: sign-in name (sAMAccountName, lower case)
    label: str = ""  # the directory's own name for it, when it was picked in the finder
    object_id: str = ""  # AD objectGUID when picked in the finder: survives renames and moves
    role: str  # viewer | engineer | admin
    note: str = ""
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class AccessToken(SQLModel, table=True):
    """A personal PC (MCP) token. Only its id is stored, never the token; revoking refuses it at once."""

    id: int | None = Field(default=None, primary_key=True)
    jti: str = Field(index=True, unique=True)
    username: str = Field(index=True)
    role: str = ""
    issued_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime = Field(default_factory=utcnow)
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    revoked_by: str = ""


class Alert(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    fingerprint: str = Field(index=True, unique=True)
    source: AlertSource
    severity: Severity
    state: AlertState = AlertState.pending
    title: str
    detail: str = Field(default="", sa_column=Column(Text))
    object_dn: str = ""  # APIC DN / Avi object ref / Grafana rule uid
    first_seen: datetime = Field(default_factory=utcnow)
    last_seen: datetime = Field(default_factory=utcnow)
    consecutive_seen: int = 1
    transitions: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    verification: str = Field(default="", sa_column=Column(Text))
    raw: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class Suggestion(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)  # stable id so reruns update, not duplicate
    category: str  # drift | cert_expiry | single_member_pool | unused_contract | shadowed_contract | missing_docs
    severity: Severity = Severity.warning
    title: str
    detail: str = Field(default="", sa_column=Column(Text))
    evidence: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    status: SuggestionStatus = SuggestionStatus.open
    assigned_to: str = ""
    audit_run_id: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AuditRun(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    status: str = "running"
    findings: int = 0
    snapshot: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class Document(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    path: str = Field(index=True, unique=True)  # \\server\share\rel\path
    sha256: str = Field(index=True)
    doc_type: str  # docx | pptx | vsdx | txt
    title: str = ""
    language: str = ""
    size_bytes: int = 0
    mtime: datetime | None = None
    indexed_at: datetime = Field(default_factory=utcnow)
    chunk_count: int = 0
    error: str = ""
    embedder: str = ""  # which embedder made its vectors ("bge-m3" | "hash"; "" = before 0.3.2, unknown)


class DocChunk(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="document.id", index=True)
    ordinal: int
    text: str = Field(sa_column=Column(Text))
    meta: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    embedding: list[float] | None = Field(default=None, sa_column=Column(EmbeddingType(1024)))


class MemoryProposal(SQLModel, table=True):
    """Insights staged by teammates' Claude Code Stop hooks; admins approve them
    before they enter the knowledge base."""

    id: int | None = Field(default=None, primary_key=True)
    submitted_by: str
    source_client: str = ""  # hostname / client id
    session_id: str = ""
    content: str = Field(sa_column=Column(Text))
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    status: ProposalStatus = ProposalStatus.pending
    reviewed_by: str = ""
    review_note: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    reviewed_at: datetime | None = None


class ChatTurn(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    conversation_id: str = Field(index=True)
    username: str
    role: str  # user | assistant
    content: str = Field(sa_column=Column(Text))
    citations: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    trace: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utcnow)


class AnswerFeedback(SQLModel, table=True):
    """A thumbs up/down on one of The Watcher's answers, by the engineer who asked. A thumbs down with a
    correction also stages a MemoryProposal, so an admin-approved correction becomes team knowledge.
    Stays on-prem like everything else."""

    id: int | None = Field(default=None, primary_key=True)
    turn_id: int = Field(index=True)  # the assistant ChatTurn
    conversation_id: str = ""
    username: str = Field(index=True)
    rating: int  # 1 | -1
    reason: str = ""  # wrong_fact | incomplete | outdated | not_useful | slow | other
    comment: str = Field(default="", sa_column=Column(Text))
    correction: str = Field(default="", sa_column=Column(Text))
    question: str = Field(default="", sa_column=Column(Text))
    answer: str = Field(default="", sa_column=Column(Text))
    tools: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    proposal_id: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AlertEvent(SQLModel, table=True):
    """Append-only: every time an alert is raised (or raised again). Alert.transitions keeps only the flap
    window; this keeps weeks, so The Watcher can notice faults that keep coming back."""

    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow, index=True)
    fingerprint: str = Field(index=True)
    source: str
    severity: str
    title: str
    object_dn: str = ""


class MetricSample(SQLModel, table=True):
    """Hourly counts per scope (site / controller), for trends and capacity projections. Counts only."""

    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow, index=True)
    metric: str = Field(index=True)  # e.g. aci.endpoints, aci.faults.critical, avi.vs_down
    scope: str = ""  # ACI site name, or "" for a single controller
    value: float = 0


class AnswerMetric(SQLModel, table=True):
    """One row per answer, for local usage metrics (nothing leaves the host): who asked from where, how long it
    took, which tools ran and whether it failed. No question or answer text is kept here."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    source: str = "ui"  # ui | mcp | task
    username: str = Field(default="", index=True)
    turn_id: int | None = None
    mode: str = ""  # agent | guided
    total_s: float = 0.0
    first_words_s: float | None = None
    model_rounds: int = 0
    tools: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    retries: int = 0
    context_chars: int = 0
    failed: bool = False
    error: str = ""
    language: str = ""


class Task(SQLModel, table=True):
    """'Assign' from the chat dock or a suggestion. Tasks are for humans or for
    Mamba's own read-only investigations; never infrastructure changes."""

    id: int | None = Field(default=None, primary_key=True)
    title: str
    detail: str = Field(default="", sa_column=Column(Text))
    assignee: str = ""  # AD username, or "mamba" for a read-only investigation
    created_by: str
    suggestion_id: int | None = None
    status: str = "open"
    result: str = Field(default="", sa_column=Column(Text))
    created_at: datetime = Field(default_factory=utcnow)


class WatcherJob(SQLModel, table=True):
    id: str = Field(primary_key=True)  # aci_critical | avi_critical | smb_index | nightly_audit
    description: str = ""
    trigger: str = ""  # human-readable schedule
    enabled: bool = True
    last_run: datetime | None = None
    last_status: str = ""
    last_duration_ms: int = 0
    next_run: datetime | None = None


class AuditLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow, index=True)
    actor: str  # username | "system" | "mcp:<user>"
    action: str
    target: str = ""
    detail: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class Schedule(SQLModel, table=True):
    """A schedule the team manages from the UI at runtime (the worker picks changes up without a restart).

    kind "check": The Watcher answers `prompt` read-only on the schedule; the result is kept and can be
    emailed. kind "job": overrides the default schedule of a built-in job (`job_id`)."""

    id: int | None = Field(default=None, primary_key=True)
    name: str
    kind: str = "check"  # check | job
    job_id: str = ""
    prompt: str = Field(default="", sa_column=Column(Text))
    every_minutes: int | None = None  # either this ...
    cron: str = ""  # ... or a 5-field crontab in MAMBA_TZ (the UI builds it for "daily at")
    enabled: bool = True
    notify: str = "none"  # none | always | attention (only when the check says something needs attention)
    notify_to: str = ""  # comma-separated, inside the closed network
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_run: datetime | None = None
    last_status: str = ""
    last_attention: bool = False
    last_result: str = Field(default="", sa_column=Column(Text))


class ScheduleRun(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    schedule_id: int = Field(index=True)
    at: datetime = Field(default_factory=utcnow)
    status: str = ""
    attention: bool = False
    result: str = Field(default="", sa_column=Column(Text))
    duration_ms: int = 0


class JobRun(SQLModel, table=True):
    """One run of a built-in job or a team check: when, why, how long, the steps it took and what it found.

    `job_id` is a built-in job id (aci_critical, nightly_audit, ...) or `check:<schedule id>`.
    `trigger`: schedule | team | run_now | startup. Kept for the last MAMBA_JOB_KEEP_RUNS runs per job."""

    id: int | None = Field(default=None, primary_key=True)
    job_id: str = Field(index=True)
    schedule_id: int | None = None  # the team schedule that fired it, if any
    trigger: str = "schedule"
    triggered_by: str = ""  # username for Run now, schedule name for team schedules
    started_at: datetime = Field(default_factory=utcnow, index=True)
    finished_at: datetime | None = None
    duration_ms: int = 0
    status: str = "running"  # running | ok | attention | error
    summary: str = Field(default="", sa_column=Column(Text))
    error: str = Field(default="", sa_column=Column(Text))
    steps: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    findings: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    finding_count: int = 0
    stats: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))


class PastIncident(SQLModel, table=True):
    """'Seen this before': every verified alert that cleared, with how long it lasted, what changed on the
    APIC around the time it cleared, and the fix the team wrote down. Matched against new alerts."""

    id: int | None = Field(default=None, primary_key=True)
    fingerprint: str = Field(index=True)
    signature: str = Field(default="", index=True)  # the kind of problem, independent of which object
    source: str = ""
    severity: str = ""
    title: str = ""
    object_dn: str = ""
    started_at: datetime = Field(default_factory=utcnow)
    resolved_at: datetime = Field(default_factory=utcnow, index=True)
    duration_s: int = 0
    resolution: str = Field(default="", sa_column=Column(Text))  # what fixed it, in the team's words
    resolved_by: str = ""
    changes_near: list[Any] = Field(default_factory=list, sa_column=Column(JSON))  # APIC changes before it cleared
    enriched: bool = False


class ChangeReview(SQLModel, table=True):
    """A planned change the team pasted for review: the deterministic impact from live state and the
    review The Watcher wrote. Read-only: nothing here ever touches the systems."""

    id: int | None = Field(default=None, primary_key=True)
    title: str = ""
    text: str = Field(default="", sa_column=Column(Text))
    ticket: str = ""
    planned_at: datetime | None = None
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)
    status: str = "analyzing"  # analyzing | reviewing | done | error
    risk: str = ""  # low | medium | high
    impact: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    review: str = Field(default="", sa_column=Column(Text))
    duration_ms: int = 0


class KnowledgeGap(SQLModel, table=True):
    """A question The Watcher could not answer well: it said the evidence was missing, its verdict was
    Unverifiable, or the engineer gave a thumbs down. Similar questions are grouped, so the team sees what
    is asked most and teaches it once (through the usual admin-approved learning)."""

    id: int | None = Field(default=None, primary_key=True)
    question: str = Field(default="", sa_column=Column(Text))  # the first way it was asked
    words: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # for grouping similar questions
    reason: str = ""  # unverifiable | said_missing | thumbs_down
    missing: str = Field(default="", sa_column=Column(Text))  # what The Watcher said was missing
    asked_by: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    turn_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    times: int = 1
    first_seen: datetime = Field(default_factory=utcnow)
    last_seen: datetime = Field(default_factory=utcnow, index=True)
    status: str = Field(default="open", index=True)  # open | pending (taught, awaiting approval) | closed | dismissed
    proposal_id: int | None = None
    closed_by: str = ""
    closed_at: datetime | None = None


class Site(SQLModel, table=True):
    """A system Mamba reads (an APIC cluster or an Avi controller), managed by admins on the Sites page.

    Seeded once from .env (MAMBA_APIC_SITES / MAMBA_AVI_URL). Credentials are never stored here: they live
    in OpenBao (secret/mamba/sites/<id>, or the older per-kind paths loaded with bao-put.sh)."""

    __table_args__ = (UniqueConstraint("kind", "name"),)

    id: int | None = Field(default=None, primary_key=True)
    kind: str = Field(index=True)  # apic | avi
    name: str
    url: str
    enabled: bool = True
    tls_mode: str = "ca"  # ca (internal CA bundle) | pin (trust exactly this server certificate) | off
    tls_cert_pem: str = Field(default="", sa_column=Column(Text))  # the pinned certificate (public part only)
    options: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # e.g. avi tenant, api_version
    note: str = ""
    last_test: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # last Test result (no data)
    source: str = "page"  # env (seeded from .env) | page
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_by: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


class KnowledgeSource(SQLModel, table=True):
    """A place The Watcher learns from, managed by admins on the Sources page: an SMB share, a folder mounted on
    the server, or a Confluence server (read-only REST).

    Seeded once from .env (MAMBA_SMB_SERVER/SHARE/PATHS and the import folder). `include` and `exclude` are
    folder paths relative to the share/folder root ('/'-separated; empty include = everything). With `review`
    on, a new or changed file waits in the approval queue (DocReview) before it is learned. Logins live in
    OpenBao (secret/mamba/sites/knowledge-<id>), never here."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    kind: str = Field(index=True)  # smb | folder | confluence
    enabled: bool = True
    review: bool = True  # new and changed material waits for approval
    server: str = ""  # smb: file server (or DFS namespace host); confluence: base URL
    share: str = ""  # smb: share name; folder: the mounted root's name (see knowledge_sources.local_roots)
    include: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # folders / space keys
    exclude: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    options: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # port, tls_mode, ...
    tls_cert_pem: str = Field(default="", sa_column=Column(Text))  # confluence pin mode
    note: str = ""
    last_check: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # counts only
    source: str = "page"  # env | page
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_by: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


class DocReview(SQLModel, table=True):
    """A new or changed file waiting for approval before The Watcher learns it (or a decision about one).

    Keyed by path; `sha256` is the exact content that was approved or rejected, so a later edit to the file
    comes back to the queue. While a changed file waits, its previously approved version stays searchable."""

    id: int | None = Field(default=None, primary_key=True)
    path: str = Field(index=True, unique=True)
    source_id: int | None = Field(default=None, index=True)
    status: str = Field(default="pending", index=True)  # pending | approved | rejected
    change: str = "new"  # new | changed
    sha256: str = ""
    size_bytes: int = 0
    mtime: datetime | None = None
    title: str = ""
    doc_type: str = ""
    sections: int = 0
    pages: int = 0  # Confluence exports: pages inside
    preview: str = Field(default="", sa_column=Column(Text))  # the first part of the text, secrets blanked
    first_seen: datetime = Field(default_factory=utcnow, index=True)
    decided_by: str = ""
    decided_at: datetime | None = None
    note: str = ""


class ImportedSkill(SQLModel, table=True):
    """A skill (SKILL.md + its text files) imported from a Claude Code session on the Sources page. Used by The
    Watcher only once an admin approves it; like every skill it is instructions only, nothing in it is run."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    description: str = ""
    body: str = Field(default="", sa_column=Column(Text))
    files: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))  # rel path -> text (secrets blanked)
    warnings: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    sha256: str = ""
    status: str = Field(default="pending", index=True)  # pending | approved | rejected | replaced
    batch: str = ""
    uploaded_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    decided_by: str = ""
    decided_at: datetime | None = None
    note: str = ""


class TacReport(SQLModel, table=True):
    """A report for vendor support (TAC), kept with its sanitized copy. The original and the mapping (real name ->
    placeholder) never leave the site; only the sanitized text is exported, after an engineer approves it with a
    clean leak check (app/engine/sanitize.py)."""

    id: int | None = Field(default=None, primary_key=True)
    title: str = ""  # real title (on-prem)
    safe_title: str = ""  # the title, sanitized with the same placeholders (what is exported)
    source: str = "paste"  # paste | chat | alert | incident | environment
    source_ref: str = ""  # the chat turn / alert / incident id
    style: str = "as_is"  # as_is | tac_case (written up as a TAC case by The Watcher before sanitizing)
    vendor: str = ""  # cisco | vmware | other (shown on the export)
    case_number: str = ""  # the vendor's SR / case number, once there is one
    original: str = Field(default="", sa_column=Column(Text))
    sanitized: str = Field(default="", sa_column=Column(Text))
    edited: bool = False  # the sanitized text was edited by hand after the last sanitize
    mapping: list[Any] = Field(default_factory=list, sa_column=Column(JSON))  # [{kind, real, token, count}]
    nets: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # real /24 -> placeholder /24
    extra_mask: list[Any] = Field(default_factory=list, sa_column=Column(JSON))  # [{text, kind}] this report only
    extra_keep: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # words kept in this report only
    secrets: int = 0  # secrets blanked
    leaks: list[Any] = Field(default_factory=list, sa_column=Column(JSON))  # last leak check, [] = clean
    status: str = Field(default="draft", index=True)  # draft | approved | exported
    note: str = ""
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)
    updated_at: datetime = Field(default_factory=utcnow)
    approved_by: str = ""
    approved_at: datetime | None = None
    exported_by: str = ""
    exported_at: datetime | None = None
    exports: int = 0


class SanitizeTerm(SQLModel, table=True):
    """A name the team always masks (or, admins only, always keeps) in TAC reports, added on the TAC reports page.
    Adds to sanitize.yaml, the glossary and the denylist."""

    id: int | None = Field(default=None, primary_key=True)
    text: str = Field(index=True)
    kind: str = "name"
    action: str = "mask"  # mask | keep
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class IncidentSnapshot(SQLModel, table=True):
    """The latest incident correlation, computed by the worker (handoff F14 / M2). The API only reads it, so a
    dashboard poll never crawls APIC or Avi from the web process. One row (id 1), replaced on every pass."""

    id: int | None = Field(default=None, primary_key=True)
    computed_at: datetime = Field(default_factory=utcnow)
    alert_key: str = ""  # hash of the verified alert ids the pass saw: differs = the alerts changed since
    incidents: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    duration_ms: int = 0
    error: str = ""


class SourceRead(SQLModel, table=True):
    """Whether the critical pollers could read each source: one row per APIC site, Avi controller and Grafana (H4)."""

    key: str = Field(primary_key=True)  # "aci:DC1", "avi:AVI-DC1", "grafana:"
    kind: str = Field(index=True)  # aci | avi | grafana
    site: str = ""
    state: str = "unknown"  # ok | failing | off (not configured)
    error: str = ""
    last_ok_at: datetime | None = None
    last_try_at: datetime | None = None
    failing_since: datetime | None = None


class AlertAck(SQLModel, table=True):
    """"Known, owned by Dana until 18:00" (N2). Ends at `until`, or when the alert clears."""

    id: int | None = Field(default=None, primary_key=True)
    fingerprint: str = Field(index=True, unique=True)
    owner: str = ""
    note: str = Field(default="", sa_column=Column(Text))
    by: str = ""
    at: datetime = Field(default_factory=utcnow)
    until: datetime | None = None


class MaintenanceWindow(SQLModel, table=True):
    """Planned work (N2): alerts of this source / site / matching objects are shown greyed, not as new criticals."""

    id: int | None = Field(default=None, primary_key=True)
    source: str = ""  # aci | avi | grafana | "" (any)
    site: str = ""  # an APIC site or Avi controller name, "" = any
    match: str = ""  # text in the object or title, e.g. "node-101" or "vs-payments", "" = any
    reason: str = Field(default="", sa_column=Column(Text))
    starts_at: datetime = Field(default_factory=utcnow)
    ends_at: datetime = Field(default_factory=utcnow)
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    cancelled: bool = False



class TopoItem(SQLModel, table=True):
    """One thing on the network map (Networks page): a site, a network, a VRF or a subnet The Watcher believes
    exists, where it sits, and what the team said about it. See app/engine/topology.py."""

    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)  # where it was found; never changes when the team edits the item
    kind: str = Field(index=True)  # site | network | vrf | subnet
    name: str = Field(index=True)
    aliases: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    note: str = Field(default="", sa_column=Column(Text))
    parent_id: int | None = Field(default=None, index=True)
    state: str = Field(default="guess", index=True)  # guess | confirmed | rejected | merged
    merged_into: int | None = None
    origin: str = "docs"  # apic | docs | team
    fixed: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # fields a person set: kind, name, parent
    guess: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # {kind, name, parent (a key)}
    evidence: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    evidence_count: int = 0
    detail: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # subnets, vlan, dn
    seen: bool = True  # found by the last look
    updated_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class TopoReading(SQLModel, table=True):
    """What the model found in one passage for the network map, so each passage is read once."""

    chunk_id: int = Field(primary_key=True)
    claims: list[Any] = Field(default_factory=list, sa_column=Column(JSON))
    at: datetime = Field(default_factory=utcnow)


class Case(SQLModel, table=True):
    """A saved investigation: one conversation with The Watcher that the team can see and continue, with the
    evidence somebody pinned, notes, files and the conclusion. A chat stays private to its author until it is
    saved as an investigation (see app/api/cases.py)."""

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: str = Field(index=True, unique=True)  # ChatTurn.conversation_id / Attachment.conversation_id
    title: str = ""
    summary: str = Field(default="", sa_column=Column(Text))  # the problem, in the team's words
    status: str = Field(default="open", index=True)  # open | closed
    owner: str = Field(default="", index=True)
    conclusion: str = Field(default="", sa_column=Column(Text))
    proposal_id: int | None = None  # the conclusion staged as team knowledge
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow, index=True)
    closed_by: str = ""
    closed_at: datetime | None = None


class CaseItem(SQLModel, table=True):
    """A note, or a piece of evidence pinned from an answer. Pinned evidence is a copy: live state moves on, the
    investigation keeps what was seen."""

    id: int | None = Field(default=None, primary_key=True)
    case_id: int = Field(index=True)
    kind: str = "note"  # note | evidence
    text: str = Field(default="", sa_column=Column(Text))  # the note, or the evidence body
    title: str = ""  # evidence title
    ref: str = ""  # its number in the answer (L2)
    turn_id: int | None = None  # the answer it came from
    cite: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))  # {kind, source}
    seen_at: datetime | None = None  # when the answer read it
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Attachment(SQLModel, table=True):
    """A file somebody gave The Watcher in a conversation (log, show tech, capture, screenshot, document). The bytes
    and the readable text live in AttachmentData, so listing files never loads them."""

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: str = Field(index=True)
    turn_id: int | None = None  # the question it was sent with
    name: str = ""
    kind: str = "text"  # text | capture | image | document
    size_bytes: int = 0
    sha256: str = ""
    lines: int = 0
    secrets: int = 0  # values blanked before The Watcher sees the text
    overview: str = Field(default="", sa_column=Column(Text))
    warning: str = ""  # e.g. cut short, or a picture nothing here can read
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AttachmentData(SQLModel, table=True):
    attachment_id: int = Field(primary_key=True)
    data: bytes = Field(sa_column=Column(LargeBinary))  # as uploaded (a picture: re-encoded PNG)
    text: str = Field(default="", sa_column=Column(Text))  # what The Watcher reads, secrets blanked
