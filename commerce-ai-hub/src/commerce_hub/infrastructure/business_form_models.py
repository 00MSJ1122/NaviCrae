"""Durable business drafts, independent approval, execution receipts and history."""

from datetime import datetime
from sqlalchemy import ForeignKey, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import Base, DT


class BusinessForm(Base):
    __tablename__ = "business_form"
    __table_args__ = (
        UniqueConstraint("tenant_id", "environment", "creator_id", "request_key", name="uq_business_form_request"),
        Index("ix_business_form_scope", "tenant_id", "environment", "state"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    store_ids: Mapped[list] = mapped_column(JSON)
    business_type: Mapped[str] = mapped_column(String(40))
    creator_id: Mapped[str] = mapped_column(ForeignKey("actor.id"))
    creator_epoch: Mapped[int] = mapped_column(Integer)
    approver_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approver_epoch: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(String(24))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    values_json: Mapped[dict] = mapped_column(JSON)
    source_json: Mapped[dict] = mapped_column(JSON)
    provenance_json: Mapped[dict] = mapped_column(JSON)
    approval_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    request_key: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class BusinessFormEvent(Base):
    __tablename__ = "business_form_event"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    form_id: Mapped[str] = mapped_column(ForeignKey("business_form.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(40))
    details_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class BusinessFormExecution(Base):
    __tablename__ = "business_form_execution"
    form_id: Mapped[str] = mapped_column(ForeignKey("business_form.id"), primary_key=True)
    execution_key: Mapped[str] = mapped_column(String(64), unique=True)
    revision: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(24))
    receipt: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class BusinessFormClaim(Base):
    __tablename__ = "business_form_claim"
    claim_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    form_id: Mapped[str] = mapped_column(ForeignKey("business_form.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)

