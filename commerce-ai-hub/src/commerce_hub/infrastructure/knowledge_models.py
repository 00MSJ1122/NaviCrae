"""Authoritative chunk catalog and atomic active-generation mapping; no vectors."""
from datetime import datetime
from sqlalchemy import String, Integer, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import Base, DT


class KnowledgeChunk(Base):
    __tablename__ = 'company_knowledge_chunks'
    __table_args__ = (UniqueConstraint('section_id', 'chunker_version', 'ordinal', name='uq_company_chunk_position'),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    section_id: Mapped[str] = mapped_column(ForeignKey('internal_document_sections.id'), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    locator: Mapped[str] = mapped_column(String(600))
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    content_ref: Mapped[str] = mapped_column(String(512))
    content_hash: Mapped[str] = mapped_column(String(64))
    chunker_version: Mapped[str] = mapped_column(String(48))


class KnowledgeGeneration(Base):
    __tablename__ = 'company_knowledge_generations'
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    environment: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), default='BUILDING')
    source_fingerprint: Mapped[str] = mapped_column(String(64))
    embedding_model: Mapped[str] = mapped_column(String(128))
    model_digest: Mapped[str] = mapped_column(String(128))
    dimension: Mapped[int] = mapped_column(Integer)
    chunker_version: Mapped[str] = mapped_column(String(48))
    collection: Mapped[str] = mapped_column(String(128))
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    manifest_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    manifest_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    activated_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    build_token: Mapped[str | None] = mapped_column(String(64), nullable=True)


class KnowledgeMember(Base):
    __tablename__ = 'company_knowledge_members'
    generation_id: Mapped[str] = mapped_column(ForeignKey('company_knowledge_generations.id'), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(ForeignKey('company_knowledge_chunks.id'), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey('internal_document_versions.id'), index=True)
    chunk_hash: Mapped[str] = mapped_column(String(64))


class KnowledgeActiveIndex(Base):
    __tablename__ = 'company_knowledge_active'
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    generation_id: Mapped[str | None] = mapped_column(ForeignKey('company_knowledge_generations.id'), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)
