"""Database models: tenants, brands, shipments, NDR events, conversations,
messages, timeline, idempotent action executions, reminder jobs, opt-outs,
evaluation results and AI usage."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="default")
    # Key is stored encrypted when APP_SECRET provides a Fernet key; never logged.
    tms_api_key_enc: Mapped[str] = mapped_column(Text, default="")
    tms_key_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    is_judge: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    shipments: Mapped[list["Shipment"]] = relationship(back_populates="tenant")


class Brand(Base):
    __tablename__ = "brands"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(80), index=True)
    tone: Mapped[str] = mapped_column(String(40), default="friendly")
    languages: Mapped[str] = mapped_column(String(120), default="en,hi,hinglish,ta")
    allowed_actions: Mapped[str] = mapped_column(String(200),
                                                 default="reattempt,address,prepaid,rto,opt_out")
    reminder_after_min: Mapped[int] = mapped_column(Integer, default=60)
    escalate_after_min: Mapped[int] = mapped_column(Integer, default=120)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_brand_tenant_name"),)


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    brand: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(40), default="NDR")
    payment_mode: Mapped[str] = mapped_column(String(20), default="COD")
    cod_amount: Mapped[float] = mapped_column(Float, default=0)
    # Original NDR payload, PII fields stored as-is (DB is internal; API output masks).
    ndr_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    customer_name: Mapped[str] = mapped_column(String(120), default="")
    customer_phone: Mapped[str] = mapped_column(String(20), default="")
    preferred_language: Mapped[str] = mapped_column(String(20), default="")
    addr_line1: Mapped[str] = mapped_column(String(200), default="")
    addr_landmark: Mapped[str] = mapped_column(String(200), default="")
    addr_city: Mapped[str] = mapped_column(String(80), default="")
    addr_pincode: Mapped[str] = mapped_column(String(10), default="")
    next_attempt_date: Mapped[str] = mapped_column(String(10), default="")
    next_attempt_slot: Mapped[str] = mapped_column(String(20), default="")
    payment_link: Mapped[str] = mapped_column(Text, default="")
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    tms_status_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    tenant: Mapped[Tenant] = relationship(back_populates="shipments")

    __table_args__ = (UniqueConstraint("tenant_id", "awb", name="uq_shipment_tenant_awb"),)


class NdrEvent(Base):
    """Ingested NDR event; deduplicated per tenant on tms ndr_id."""
    __tablename__ = "ndr_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    ndr_id: Mapped[str] = mapped_column(String(60), index=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    reason_code: Mapped[str] = mapped_column(String(40))
    courier_remark: Mapped[str] = mapped_column(Text, default="")
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    attempted_at: Mapped[str] = mapped_column(String(40), default="")
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    is_new: Mapped[bool] = mapped_column(Boolean, default=True)

    __table_args__ = (UniqueConstraint("tenant_id", "ndr_id", name="uq_ndr_tenant_id"),)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    shipment_id: Mapped[str] = mapped_column(String(40), ForeignKey("shipments.id"), index=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    brand: Mapped[str] = mapped_column(String(80), default="")
    reason_code: Mapped[str] = mapped_column(String(40), default="")
    # states: NEW, CONTACTED, AWAITING_CUSTOMER, COLLECTING_DETAILS,
    # AWAITING_CONFIRMATION, ACTION_PENDING, RESOLVED, ESCALATED, HUMAN_TAKEOVER,
    # REFUSED, OPTED_OUT, CLOSED
    state: Mapped[str] = mapped_column(String(30), default="NEW", index=True)
    language: Mapped[str] = mapped_column(String(20), default="en")
    outcome: Mapped[str] = mapped_column(String(30), default="")  # gold-comparable
    collected: Mapped[dict] = mapped_column(JSON, default=dict)   # structured details
    pending_action: Mapped[dict] = mapped_column(JSON, default=dict)
    context: Mapped[dict] = mapped_column(JSON, default=dict)     # last question type etc.
    human_takeover: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    eval_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    # public unguessable token for customer chat access
    chat_token: Mapped[str] = mapped_column(String(48), index=True)
    contact_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_customer_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_agent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        order_by="Message.created_at, Message.seq",
        cascade="all, delete-orphan")
    timeline: Mapped[list["TimelineEvent"]] = relationship(
        back_populates="conversation",
        order_by="TimelineEvent.created_at, TimelineEvent.seq",
        cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("tenant_id", "awb", "id", name="uq_conv_tenant_awb_id"),
        Index("ix_conv_state_created", "state", "created_at"),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("conversations.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)  # ordering inside conversation
    role: Mapped[str] = mapped_column(String(12))  # agent | customer | system | human_agent
    text: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(20), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # e.g. payment_link flag
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class TimelineEvent(Base):
    """Per-shipment audit trail: what happened and why."""
    __tablename__ = "timeline_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    shipment_id: Mapped[str] = mapped_column(String(40), ForeignKey("shipments.id"), index=True)
    # None for shipment-level events that precede the conversation (NDR_RECEIVED)
    conversation_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("conversations.id"), index=True, nullable=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    event: Mapped[str] = mapped_column(String(40), index=True)
    detail: Mapped[str] = mapped_column(Text, default="")  # masked, human-readable
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # ids/timestamps, no raw PII
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="timeline")

    __table_args__ = (Index("ix_tl_ship_created", "shipment_id", "created_at"),)


class ActionExecution(Base):
    """One logical TMS write. idempotency_key is stable across retries."""
    __tablename__ = "action_executions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(String(40), ForeignKey("conversations.id"),
                                                 index=True)
    shipment_id: Mapped[str] = mapped_column(String(40), ForeignKey("shipments.id"), index=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    action_type: Mapped[str] = mapped_column(String(30), index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # pending | succeeded | failed | uncertain
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    response: Mapped[dict] = mapped_column(JSON, default=dict)  # masked essentials
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_action_conv_type", "conversation_id", "action_type"),
    )


class ReminderJob(Base):
    """DB-backed reminder/escalation jobs: exactly one reminder per conversation."""
    __tablename__ = "reminder_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(40), ForeignKey("conversations.id"),
                                                 index=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # reminder | escalate
    run_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("conversation_id", "kind", name="uq_reminder_once"),
        Index("ix_reminder_due", "status", "run_at"),
    )


class OptOut(Base):
    __tablename__ = "opt_outs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(40), ForeignKey("tenants.id"), index=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    phone_hash: Mapped[str] = mapped_column(String(64), index=True)  # sha256, never the phone
    source: Mapped[str] = mapped_column(String(30), default="customer_chat")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "awb", name="uq_optout_tenant_awb"),)


class AiUsage(Base):
    """Token/cost accounting for every LLM call (masked metadata only)."""
    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(40), index=True, default="")
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(60), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvaluationResult(Base):
    """One replayed sample conversation and its verdict (eval harness)."""
    __tablename__ = "evaluation_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sample_id: Mapped[str] = mapped_column(String(40), index=True)
    mode: Mapped[str] = mapped_column(String(10), index=True)  # local | live
    language: Mapped[str] = mapped_column(String(20))
    reason_code: Mapped[str] = mapped_column(String(40))
    expected_action: Mapped[str] = mapped_column(String(30))
    actual_outcome: Mapped[str] = mapped_column(String(30), default="")
    passed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    action_params_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    safety_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PollCursor(Base):
    """Polling bookkeeping per tenant."""
    __tablename__ = "poll_cursor"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # tenant_id
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    webhook_registered: Mapped[bool] = mapped_column(Boolean, default=False)
