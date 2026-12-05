from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

__all__ = [
    "Incident",
    "IncidentLog",
    "PatchAuditLog",
    "SopRunbook",
    "TriageRun",
]

_SEARCH_VECTOR_EXPRESSION = (
    "setweight(to_tsvector('english', coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('english', coalesce(content_markdown, '')), 'B')"
)


class Incident(Base):
    """Support incident opened against a supply-chain failure."""

    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint("severity IN ('P1', 'P2', 'P3')"),
        CheckConstraint("status IN ('OPEN', 'TRIAGING', 'PATCH_READY', 'RESOLVED')"),
        Index("idx_incidents_status_sla", "status", "sla_due_at"),
        Index("idx_incidents_correlation", "correlation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    incident_key: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    scenario_code: Mapped[str | None] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(4), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=text("'OPEN'"),
    )
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    error_code: Mapped[str] = mapped_column(String(64), nullable=False)
    sla_due_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IncidentLog(Base):
    """Structured application log correlated to an incident."""

    __tablename__ = "incident_logs"
    __table_args__ = (
        CheckConstraint("level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')"),
        Index(
            "idx_incident_logs_incident_created",
            "incident_id",
            desc("created_at"),
        ),
        Index("idx_incident_logs_corr", "correlation_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("incidents.id", ondelete="SET NULL"),
    )
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    service: Mapped[str] = mapped_column(String(40), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    event: Mapped[str] = mapped_column(String(80), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class SopRunbook(Base):
    """Runbook with hybrid full-text and pgvector search columns."""

    __tablename__ = "sop_runbooks"
    __table_args__ = (
        Index("idx_sop_fts", "search_vector", postgresql_using="gin"),
        Index(
            "idx_sop_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    runbook_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    error_codes: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        server_default=text("'{}'::text[]"),
    )
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(_SEARCH_VECTOR_EXPRESSION, persisted=True),
    )
    embedding: Mapped[list[float] | None] = mapped_column(Vector(384))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class TriageRun(Base):
    """Immutable record of one five-node LangGraph triage execution."""

    __tablename__ = "triage_runs"
    __table_args__ = (
        CheckConstraint("critic_status IN ('APPROVED_FOR_DRYRUN', 'BLOCKED_UNSAFE')"),
        Index("idx_triage_runs_incident", "incident_id", desc("created_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
    )
    llm_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    llm_model: Mapped[str] = mapped_column(String(80), nullable=False)
    diagnostic_results: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    blast_radius: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    retrieved_runbooks: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    triage_plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    critic_status: Mapped[str] = mapped_column(String(32), nullable=False)
    critic_notes: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("''"),
    )
    duration_ms: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )


class PatchAuditLog(Base):
    """Immutable audit record for every approved patch execution."""

    __tablename__ = "patch_audit_log"
    __table_args__ = (Index("idx_patch_audit_incident", "incident_id", desc("applied_at")),)

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    incident_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("incidents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    triage_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("triage_runs.id", ondelete="SET NULL"),
    )
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    executed_sql_summary: Mapped[str] = mapped_column(Text, nullable=False)
    before_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    after_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    rollback_strategy: Mapped[str] = mapped_column(Text, nullable=False)
    operator_note: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("''"),
    )
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("NOW()"),
    )
