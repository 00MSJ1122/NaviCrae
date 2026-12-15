"""Independent review reports and durable per-batch model accounting."""

from datetime import datetime
from sqlalchemy import ForeignKey, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import Base, DT


class ProductReviewReport(Base):
    __tablename__ = "product_review_reports"
    __table_args__ = (UniqueConstraint("actor_id", "key_hash", name="uq_review_report_key"),)
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    store_id: Mapped[str] = mapped_column(String(64))
    authorization_epoch: Mapped[int] = mapped_column(Integer)
    key_hash: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    capture_id: Mapped[str] = mapped_column(ForeignKey("fact_record.id"))
    product_key: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(32), default="PROCESSING")
    source_mode: Mapped[str] = mapped_column(String(32))
    provider_mode: Mapped[str] = mapped_column(String(32))
    result_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    result_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow, index=True)


class ProductReviewCall(Base):
    __tablename__ = "product_review_calls"
    __table_args__ = (UniqueConstraint("report_id", "batch_no", name="uq_review_call_batch"),)
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    report_id: Mapped[str] = mapped_column(ForeignKey("product_review_reports.id"), index=True)
    batch_no: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(24))
    request_json: Mapped[dict] = mapped_column(JSON)
    response_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    response_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reserved_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    known_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    uncertain_cost: Mapped[str] = mapped_column(String(32), default="0.000000")
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
