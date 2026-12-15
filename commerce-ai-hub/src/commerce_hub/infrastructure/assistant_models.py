"""Additive assistant persistence; existing analysis/call ledger stays unchanged."""
from datetime import datetime
from sqlalchemy import String, Integer, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from commerce_hub.infrastructure.mysql import Base, DT
from commerce_hub.foundation.clock import utcnow


class AssistantRequestRecord(Base):
    __tablename__ = "assistant_requests"
    __table_args__ = (UniqueConstraint("identity_key", "key_hash", name="uq_assistant_request_key"),)
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    identity_key: Mapped[str] = mapped_column(String(64), index=True)
    key_hash: Mapped[str] = mapped_column(String(64))
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    authorization_epoch: Mapped[int] = mapped_column(Integer)
    session_hash: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    request_ref: Mapped[str] = mapped_column(String(512))
    state: Mapped[str] = mapped_column(String(32), default="PROCESSING")
    response_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    response_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    analysis_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    clarification_count: Mapped[int] = mapped_column(Integer, default=0)
    clarification_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    clarification_expires_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    clarification_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    clarification_answer_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class AssistantModelCallRecord(Base):
    __tablename__ = "assistant_model_calls"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("assistant_requests.id"), unique=True)
    model_id: Mapped[str] = mapped_column(String(128))
    pricing_ref: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    request_ref: Mapped[str] = mapped_column(String(512))
    state: Mapped[str] = mapped_column(String(24))
    reserved_cost: Mapped[str] = mapped_column(String(32))
    known_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    uncertain_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    response_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    response_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow, index=True)


class AssistantDocumentCallRecord(Base):
    __tablename__ = "assistant_document_calls"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("assistant_requests.id"), unique=True)
    model_id: Mapped[str] = mapped_column(String(128))
    pricing_ref: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    request_ref: Mapped[str] = mapped_column(String(512))
    state: Mapped[str] = mapped_column(String(24))
    reserved_cost: Mapped[str] = mapped_column(String(32))
    known_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    uncertain_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    response_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    response_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow, index=True)
