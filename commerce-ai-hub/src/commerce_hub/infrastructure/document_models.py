"""Internal-document versions and chapter-level ACL metadata."""
from datetime import datetime
from sqlalchemy import String, JSON, Boolean, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import Base, DT


class DocumentVersion(Base):
    __tablename__ = 'internal_document_versions'
    __table_args__ = (UniqueConstraint('tenant_id', 'environment', 'document_id', 'version', name='uq_internal_document_version'),)
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    environment: Mapped[str] = mapped_column(String(16))
    document_id: Mapped[str] = mapped_column(String(128))
    document_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(64))
    owner: Mapped[str] = mapped_column(String(128))
    publisher_id: Mapped[str] = mapped_column(ForeignKey('actor.id'))
    approved_by: Mapped[str] = mapped_column(String(128))
    source_kind: Mapped[str] = mapped_column(String(24))
    review_status: Mapped[str] = mapped_column(String(16), default='APPROVED', server_default='APPROVED')
    source_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    effective_from: Mapped[datetime] = mapped_column(DT)
    effective_until: Mapped[datetime] = mapped_column(DT)
    verified_until: Mapped[datetime] = mapped_column(DT)
    supersedes: Mapped[list] = mapped_column(JSON)
    required_roles: Mapped[list] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    content_ref: Mapped[str] = mapped_column(String(512))
    packet_hash: Mapped[str] = mapped_column(String(64))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    published_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class DocumentSection(Base):
    __tablename__ = 'internal_document_sections'
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey('internal_document_versions.id'), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    locator: Mapped[str] = mapped_column(String(512))
    required_roles: Mapped[list] = mapped_column(JSON)
    content_ref: Mapped[str] = mapped_column(String(512))
    content_hash: Mapped[str] = mapped_column(String(64))
