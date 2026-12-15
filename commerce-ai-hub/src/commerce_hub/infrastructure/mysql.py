from datetime import datetime
from contextlib import contextmanager
from pathlib import Path
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from commerce_hub.foundation.clock import utcnow


class Base(DeclarativeBase):
    pass


DT = DateTime().with_variant(DATETIME(fsp=6), "mysql")


class Actor(Base):
    __tablename__ = "actor"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str] = mapped_column(String(512))
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    store_ids: Mapped[list] = mapped_column(JSON)
    auth_epoch: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    roles: Mapped[list] = mapped_column(JSON, default=lambda: ["ANALYST", "EXECUTOR"])
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_session"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    session_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"), index=True)
    issued_auth_epoch: Mapped[int] = mapped_column(Integer)
    csrf_token: Mapped[str] = mapped_column(String(128))
    expires_at: Mapped[datetime] = mapped_column(DT, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class FactRecord(Base):
    __tablename__ = "fact_record"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "environment", "source_system", "source_id", "source_version", name="uq_fact_version"
        ),
        Index("ix_fact_scope", "tenant_id", "environment", "store_id", "source_id"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    store_id: Mapped[str] = mapped_column(String(64))
    source_system: Mapped[str] = mapped_column(String(64))
    source_id: Mapped[str] = mapped_column(String(128))
    source_version: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(32))
    payload_ref: Mapped[str] = mapped_column(String(512))
    content_hash: Mapped[str] = mapped_column(String(64))
    observed_at: Mapped[datetime] = mapped_column(DT)
    ingested_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_document"
    __table_args__ = (
        UniqueConstraint("tenant_id", "environment", "document_id", "version", name="uq_knowledge_version"),
        Index("ix_knowledge_scope", "tenant_id", "environment", "policy_family"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    document_id: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(128))
    store_ids: Mapped[list] = mapped_column(JSON)
    kind: Mapped[str] = mapped_column(String(32))
    policy_family: Mapped[str] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(JSON)
    metadata_hash: Mapped[str] = mapped_column(String(64))
    content_ref: Mapped[str] = mapped_column(String(512))
    content_hash: Mapped[str] = mapped_column(String(64))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class AnalysisSnapshot(Base):
    __tablename__ = "analysis_snapshot"
    __table_args__ = (
        UniqueConstraint("tenant_id", "environment", "manifest_hash", name="uq_snapshot_manifest"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    scope_hash: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str] = mapped_column(String(64))
    manifest_json: Mapped[dict] = mapped_column(JSON)
    manifest_hash: Mapped[str] = mapped_column(String(64))
    as_of: Mapped[datetime] = mapped_column(DT)
    policy_release_id: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class AnalysisRun(Base):
    __tablename__ = "analysis_run"
    __table_args__ = (
        UniqueConstraint("tenant_id", "environment", "actor_id", "key_hash", name="uq_analysis_idempotency"),
        Index("ix_analysis_actor", "actor_id", "created_at"),
        Index("ix_analysis_state", "state"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"))
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    scope_hash: Mapped[str] = mapped_column(String(64))
    auth_epoch: Mapped[int] = mapped_column(Integer)
    request_hash: Mapped[str] = mapped_column(String(64))
    key_hash: Mapped[str] = mapped_column(String(64))
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("analysis_snapshot.id"))
    capability_release_id: Mapped[str] = mapped_column(String(128))
    provider_mode: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(24), default="PENDING")
    runtime_json: Mapped[dict] = mapped_column(JSON)
    row_version: Mapped[int] = mapped_column(Integer, default=1)
    started_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    result_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    result_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class AgentTask(Base):
    __tablename__ = "agent_task"
    __table_args__ = (
        UniqueConstraint("analysis_id", "plan_version", "node_key", name="uq_task_node"),
        Index("ix_task_claim", "state", "available_at", "lease_until"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analysis_run.id"))
    plan_version: Mapped[int] = mapped_column(Integer, default=1)
    node_key: Mapped[str] = mapped_column(String(64))
    agent_id: Mapped[str] = mapped_column(String(32))
    task_type: Mapped[str] = mapped_column(String(24))
    mode: Mapped[str] = mapped_column(String(16), default="DIRECT")
    state: Mapped[str] = mapped_column(String(24))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    input_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    output_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    completion_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    round_reserved: Mapped[bool] = mapped_column(Boolean, default=False)
    checkpoint: Mapped[dict] = mapped_column(JSON, default=dict)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    available_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class EvidenceItem(Base):
    __tablename__ = "evidence_item"
    __table_args__ = (UniqueConstraint("analysis_id", "locator_hash", name="uq_evidence_source"),)
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analysis_run.id"), index=True)
    source_ref: Mapped[dict] = mapped_column(JSON)
    artifact_ref: Mapped[str] = mapped_column(String(512))
    content_hash: Mapped[str] = mapped_column(String(64))
    locator_hash: Mapped[str] = mapped_column(String(64))
    metric_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_event"
    __table_args__ = (
        Index("ix_audit_analysis", "analysis_id", "created_at"),
        Index("ix_audit_actor", "actor_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(64))
    analysis_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64))
    reason_code: Mapped[str] = mapped_column(String(64))
    details_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class GraphCheckpoint(Base):
    __tablename__ = "graph_checkpoint"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analysis_run.id"), index=True)
    thread_id: Mapped[str] = mapped_column(String(128), index=True)
    namespace: Mapped[str] = mapped_column(String(256))
    checkpoint_id: Mapped[str] = mapped_column(String(64), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    metadata_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class GraphWrite(Base):
    __tablename__ = "graph_write"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    checkpoint_key: Mapped[str] = mapped_column(ForeignKey("graph_checkpoint.id"), index=True)
    task_id: Mapped[str] = mapped_column(String(128))
    task_path: Mapped[str] = mapped_column(String(512))
    ordinal: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSON)


class ReplenishmentProposal(Base):
    __tablename__ = "replenishment_proposal"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analysis_run.id"), unique=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    store_id: Mapped[str] = mapped_column(String(64))
    creator_id: Mapped[str] = mapped_column(String(64))
    approver_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(24), default="PENDING_APPROVAL")
    plan: Mapped[dict] = mapped_column(JSON)
    snapshot_ref: Mapped[dict] = mapped_column(JSON)
    scope_json: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class ReplenishmentExecution(Base):
    __tablename__ = "replenishment_execution"
    proposal_id: Mapped[str] = mapped_column(ForeignKey("replenishment_proposal.id"), primary_key=True)
    execution_key: Mapped[str] = mapped_column(String(64), unique=True)
    state: Mapped[str] = mapped_column(String(24))
    receipt: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class WorkspaceRefresh(Base):
    __tablename__ = "workspace_refresh"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"))
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    scope_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="IDLE")
    run_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    trigger: Mapped[str] = mapped_column(String(16), default="scheduled")
    requested_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    next_refresh_at: Mapped[datetime] = mapped_column(DT, index=True)
    progress: Mapped[str] = mapped_column(String(200), default="等待刷新")
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)


class Database:
    def __init__(self, settings):
        self.settings = settings
        url = make_url(settings.mysql_dsn.get_secret_value())
        if url.drivername != "mysql+pymysql" or url.database != settings.demo_database_name:
            raise ValueError("MYSQL_DEMO_DATABASE_REQUIRED")
        self.engine = create_engine(
            url, pool_pre_ping=True, isolation_level="READ COMMITTED", connect_args={"connect_timeout": 3}
        )
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def uow(self):
        with self.sessions() as session:
            with session.begin():
                yield session

    def migrate(self):
        from alembic.config import Config
        from alembic import command

        root = Path(__file__).resolve().parents[3]
        cfg = Config(str(root / "alembic.ini"))
        with self.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
