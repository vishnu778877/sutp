"""SQLAlchemy models. Every tenant table carries org_id; every query must filter on it."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import (Boolean, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint, BigInteger, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base


def utcnow():
    return datetime.now(timezone.utc)


def uid():
    return uuid.uuid4()


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


def _pk():
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uid)


def _org():
    return mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)


class Organization(Base, TimestampMixin):
    __tablename__ = "organizations"
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(200))
    load_seq: Mapped[int] = mapped_column(Integer, default=0)  # for internal load ids
    # First digit(s) of the loadNumber carriers see on Truckstop (1 -> 1001, 1002 ...), so organizations sharing one Truckstop
    # account never send the same number. Given in order when an organization is created (services/env_defaults.py).
    load_series: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)


class User(Base, TimestampMixin):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _pk()
    email: Mapped[str] = mapped_column(String(320), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class OrganizationMember(Base, TimestampMixin):
    __tablename__ = "organization_members"
    __table_args__ = (UniqueConstraint("org_id", "user_id"), UniqueConstraint("org_id", "load_series", name="uq_members_org_series"))
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    # This person's Truckstop number series (Chris 1 -> 1001, 1002 ...; Ben 2 -> 2001 ...) and counter within it.
    load_series: Mapped[int | None] = mapped_column(Integer, nullable=True)
    load_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Loads from this person's mailbox post automatically (subject to the organization's rules). New people start held.
    auto_post: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class UserSession(Base, TimestampMixin):
    __tablename__ = "user_sessions"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # set when the platform owner uses "Log in as": the owner's user id (actions are recorded under both names)
    impersonated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)


# ---------------- Gmail ----------------
class ConnectedEmailAccount(Base, TimestampMixin):
    __tablename__ = "connected_email_accounts"
    __table_args__ = (UniqueConstraint("org_id", "email"),)
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    provider: Mapped[str] = mapped_column(String(20), default="gmail")
    # the person whose mailbox this is: loads read from it belong to them (their number series, their Loads list)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    email: Mapped[str] = mapped_column(String(320))
    status: Mapped[str] = mapped_column(String(20), default="CONNECTED")  # CONNECTED|ERROR|REVOKED|DISCONNECTED
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    access_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scopes: Mapped[str] = mapped_column(Text, default="")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    watch_expiration: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GmailSyncState(Base, TimestampMixin):
    __tablename__ = "gmail_sync_states"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("connected_email_accounts.id", ondelete="CASCADE"), unique=True)
    history_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_internal_date_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class GmailMessage(Base, TimestampMixin):
    __tablename__ = "gmail_messages"
    __table_args__ = (UniqueConstraint("org_id", "gmail_message_id"), Index("ix_msg_thread", "org_id", "gmail_thread_id"))
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("connected_email_accounts.id", ondelete="CASCADE"))
    gmail_message_id: Mapped[str] = mapped_column(String(64))
    gmail_thread_id: Mapped[str] = mapped_column(String(64))
    sender: Mapped[str] = mapped_column(String(500), default="")
    subject: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    label_ids: Mapped[list] = mapped_column(JSONB, default=list)
    body_text: Mapped[str] = mapped_column(Text, default="")
    # status: RECEIVED|PROCESSING|PROCESSED|IGNORED|FAILED
    status: Mapped[str] = mapped_column(String(20), default="RECEIVED", index=True)
    classification: Mapped[str | None] = mapped_column(String(40), nullable=True)
    classification_meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attachments = relationship("GmailAttachment", back_populates="message", cascade="all, delete-orphan")


class GmailAttachment(Base, TimestampMixin):
    __tablename__ = "gmail_attachments"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gmail_messages.id", ondelete="CASCADE"), index=True)
    gmail_attachment_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    filename: Mapped[str] = mapped_column(String(500))
    mime_type: Mapped[str] = mapped_column(String(200), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    extraction_status: Mapped[str] = mapped_column(String(20), default="PENDING")  # PENDING|DONE|SKIPPED|FAILED
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    extraction_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    message = relationship("GmailMessage", back_populates="attachments")


# ---------------- Loads ----------------
class Load(Base, TimestampMixin):
    __tablename__ = "loads"
    __table_args__ = (
        UniqueConstraint("org_id", "internal_load_id"),
        UniqueConstraint("org_id", "message_id", "load_index"),
        Index("ix_loads_status", "org_id", "status"),
        Index("ix_loads_fingerprint", "org_id", "fingerprint"),
    )
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    internal_load_id: Mapped[str] = mapped_column(String(30))
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("gmail_messages.id", ondelete="SET NULL"), nullable=True)
    # whose mailbox the load came from, and its number in that person's series (Truckstop loadNumber)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    owner_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    load_index: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(30), default="EMAIL_RECEIVED")
    customer_load_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
    commodity: Mapped[str | None] = mapped_column(String(200), nullable=True)
    equipment_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    equipment_requirements: Mapped[str | None] = mapped_column(Text, nullable=True)
    truck_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    special_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    load_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("loads.id", ondelete="SET NULL"), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extraction_status: Mapped[str] = mapped_column(String(20), default="PENDING")  # PENDING|COMPLETED|FAILED
    duplicate_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    # set by the end-of-day clear: hidden from the Loads list (search still finds it); cleared when the load is reopened
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    customer_profile_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customer_profiles.id", ondelete="SET NULL"),
                                                                 nullable=True)
    customer_profile = relationship("CustomerProfile")
    stops = relationship("LoadStop", back_populates="load", cascade="all, delete-orphan", order_by="LoadStop.sequence")
    rate = relationship("LoadRate", back_populates="load", uselist=False, cascade="all, delete-orphan")
    dimensions = relationship("LoadDimension", back_populates="load", uselist=False, cascade="all, delete-orphan")
    message = relationship("GmailMessage")


class LoadStop(Base, TimestampMixin):
    __tablename__ = "load_stops"
    __table_args__ = (UniqueConstraint("load_id", "sequence"),)
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    stop_type: Mapped[str] = mapped_column(String(10))  # pickup | delivery
    company: Mapped[str | None] = mapped_column(String(300), nullable=True)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    zip: Mapped[str | None] = mapped_column(String(20), nullable=True)
    country: Mapped[str | None] = mapped_column(String(3), nullable=True)
    stop_date: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ISO date
    early_time: Mapped[str | None] = mapped_column(String(8), nullable=True)  # HH:MM
    late_time: Mapped[str | None] = mapped_column(String(8), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
    load = relationship("Load", back_populates="stops")
    contacts = relationship("LoadContact", back_populates="stop", cascade="all, delete-orphan")


class LoadContact(Base, TimestampMixin):
    __tablename__ = "load_contacts"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    stop_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("load_stops.id", ondelete="CASCADE"), index=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    stop = relationship("LoadStop", back_populates="contacts")


class LoadRate(Base, TimestampMixin):
    __tablename__ = "load_rates"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), unique=True)
    offered_rate: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    all_in_rate: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    rate_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    load = relationship("Load", back_populates="rate")


class LoadDimension(Base, TimestampMixin):
    __tablename__ = "load_dimensions"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), unique=True)
    weight_lbs: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    length: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    width: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    height: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    pallet_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    piece_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    load = relationship("Load", back_populates="dimensions")


class LoadExtractionResult(Base, TimestampMixin):
    __tablename__ = "load_extraction_results"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gmail_messages.id", ondelete="CASCADE"), index=True)
    load_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("loads.id", ondelete="SET NULL"), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(100))
    raw_response: Mapped[dict] = mapped_column(JSONB, default=dict)  # raw AI JSON, never sent to Truckstop
    usage: Mapped[dict] = mapped_column(JSONB, default=dict)


class LoadFieldSource(Base, TimestampMixin):
    __tablename__ = "load_field_sources"
    __table_args__ = (UniqueConstraint("load_id", "field_key"),)
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), index=True)
    field_key: Mapped[str] = mapped_column(String(60))
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(String(300), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3), nullable=True)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_conflict: Mapped[bool] = mapped_column(Boolean, default=False)
    candidates: Mapped[list] = mapped_column(JSONB, default=list)


class LoadValidationResult(Base, TimestampMixin):
    __tablename__ = "load_validation_results"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), index=True)
    is_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    issues: Mapped[list] = mapped_column(JSONB, default=list)
    payload_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


# ---------------- Truckstop ----------------
class TruckstopIntegration(Base, TimestampMixin):
    __tablename__ = "truckstop_integrations"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), unique=True)
    environment: Mapped[str] = mapped_column(String(20), default="integration")  # integration|production|mock
    client_id_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    username_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    username_display: Mapped[str | None] = mapped_column(String(200), nullable=True)
    client_id_masked: Mapped[str | None] = mapped_column(String(40), nullable=True)
    post_as_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    access_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auth_status: Mapped[str] = mapped_column(String(20), default="UNCONFIGURED")
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    mapping_config: Mapped[dict] = mapped_column(JSONB, default=dict)


class TruckstopPostedLoad(Base, TimestampMixin):
    __tablename__ = "truckstop_posted_loads"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    # one posted record per load: DB-level guard against double posting
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), unique=True)
    truckstop_load_id: Mapped[str] = mapped_column(String(64))
    # Truckstop environment the posting lives in (integration = staging/test, production = real carriers). A posting
    # is only edited or deleted through the environment it was made in.
    environment: Mapped[str | None] = mapped_column(String(20), nullable=True)
    state: Mapped[str | None] = mapped_column(String(40), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    response: Mapped[dict] = mapped_column(JSONB, default=dict)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=False)


class TruckstopApiRequest(Base):
    __tablename__ = "truckstop_api_requests"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    load_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("loads.id", ondelete="SET NULL"), nullable=True)
    operation: Mapped[str] = mapped_column(String(40))
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(300))
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_body: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    response_body: Mapped[dict | list | None] = mapped_column(JSONB, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class TruckstopPostingAttempt(Base, TimestampMixin):
    __tablename__ = "truckstop_posting_attempts"
    __table_args__ = (UniqueConstraint("load_id", "attempt_no"),)
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    load_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("loads.id", ondelete="CASCADE"), index=True)
    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), default=uid, unique=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    # STARTED|SUCCEEDED|FAILED|RETRYABLE|UNCERTAIN|RECONCILED_POSTED
    status: Mapped[str] = mapped_column(String(20), default="STARTED")
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------- Operations ----------------
class AutomationRule(Base, TimestampMixin):
    __tablename__ = "automation_rules"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), unique=True)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)


class LLMConfiguration(Base, TimestampMixin):
    __tablename__ = "llm_configurations"
    __table_args__ = (Index("uq_llm_active", "org_id", unique=True, postgresql_where=text("is_active")),
                      Index("uq_llm_fallback", "org_id", unique=True, postgresql_where=text("is_fallback")))
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    label: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(120))
    base_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    api_key_enc: Mapped[str] = mapped_column(Text)
    api_key_masked: Mapped[str] = mapped_column(String(20), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    is_fallback: Mapped[bool] = mapped_column(Boolean, default=False)  # backup provider used when the active one fails


class ActivityLog(Base):
    __tablename__ = "activity_logs"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(200), default="system")
    action: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text, default="")
    load_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("loads.id", ondelete="SET NULL"), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    read: Mapped[bool] = mapped_column(Boolean, default=False)


class BackgroundJob(Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        Index("ix_jobs_due", "status", "run_at"),
        Index("uq_jobs_dedupe", "dedupe_key", unique=True, postgresql_where=text("status in ('PENDING','RUNNING')")),
    )
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job_type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(10), default="PENDING")  # PENDING|RUNNING|DONE|FAILED
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class CustomerProfile(Base, TimestampMixin):
    """Customer master data kept by Operations (no developer needed): how to recognise a customer's emails and what to
    fill in when an email leaves it out. Internal only: nothing here is sent to Truckstop except carrier_notes."""
    __tablename__ = "customer_profiles"
    __table_args__ = (UniqueConstraint("org_id", "name"),)
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # recognition: exact sender addresses, sender domains, and names/keywords that identify the customer in a
    # forwarded email (also scrubbed from public notes)
    sender_emails: Mapped[list] = mapped_column(JSONB, default=list)
    email_domains: Mapped[list] = mapped_column(JSONB, default=list)
    aliases: Mapped[list] = mapped_column(JSONB, default=list)
    # defaults used only when the email does not say
    default_equipment_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    default_equipment_requirements: Mapped[str | None] = mapped_column(Text, nullable=True)
    default_commodity: Mapped[str | None] = mapped_column(String(200), nullable=True)
    default_weight_lbs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # pickup date when the email gives none: received on a business day before the cutoff (business time zone) ->
    # that day, otherwise the next business day
    same_day_pickup: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    pickup_cutoff: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM"; empty = 12:00
    operational_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)  # internal only
    carrier_notes: Mapped[str | None] = mapped_column(Text, nullable=True)  # added to the public posting note
    # carrier rate = customer rate minus this % (replaces the general rate rules for this customer); None = general rules
    margin_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    post_without_rate: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))  # bids / RFQs
    updated_by: Mapped[str | None] = mapped_column(String(320), nullable=True)


class GoogleOAuthSetting(Base, TimestampMixin):
    """Per-organization Google OAuth web client (entered in the UI). Falls back to the server's env vars when absent.
    The client id is an identifier (shown in the UI); the client secret is encrypted and write-only."""
    __tablename__ = "google_oauth_settings"
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), unique=True)
    client_id: Mapped[str] = mapped_column(String(300))
    client_secret_enc: Mapped[str] = mapped_column(Text)
    redirect_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)


class AIUsage(Base):
    """One AI call: tokens by person / model / purpose (services/ai_usage.py). Costs are computed when read."""
    __tablename__ = "ai_usage"
    __table_args__ = (Index("ix_ai_usage_org_time", "org_id", "created_at"),)
    id: Mapped[uuid.UUID] = _pk()
    org_id: Mapped[uuid.UUID] = _org()
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str] = mapped_column(String(40), default="other")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    thinking_tokens: Mapped[int] = mapped_column(Integer, default=0)
