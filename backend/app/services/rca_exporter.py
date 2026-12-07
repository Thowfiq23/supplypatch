"""Audit-ready Markdown RCA exporter for SupplyPatch incidents.

The report is assembled deterministically from persisted evidence only: the
incident row, its correlated structured logs, the latest triage run (or the run
referenced by the applied patch audit row), and the immutable patch audit log.
No LLM call is made during export.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select

from app.copilot.diagnostics import DIAGNOSTIC_TEMPLATES
from app.core.database import readonly_session_factory
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.models import Incident, IncidentLog, PatchAuditLog, TriageRun
from app.schemas.triage import BlastRadius, TriagePlanOutput

__all__ = [
    "RcaReport",
    "export_rca",
    "render_rca_markdown",
]

logger = get_logger(__name__)

_MAX_LOG_ROWS = 50
_MAX_SQL_ROWS = 20
_MAX_SNAPSHOT_CHARS = 12_000

_SQL_BY_TEMPLATE: Final[dict[str, str]] = {
    template.code: template.sql.strip() for template in DIAGNOSTIC_TEMPLATES
}

_ACTION_FOLLOW_UPS: Final[dict[str, str]] = {
    "RELEASE_STALE_LOCK_AND_REQUEUE": (
        "Monitor the allocation worker for renewed lock contention and confirm every "
        "requeued order reaches a terminal allocation state."
    ),
    "RECONCILE_ALLOCATED_INVENTORY": (
        "Re-run the ATP invariant diagnostic and confirm the recorded allocation still "
        "matches the true open allocation."
    ),
    "PATCH_AND_REPLAY_DLQ": (
        "Verify the replayed orders reached the downstream OMS and that no duplicate "
        "external order references were created."
    ),
    "REROUTE_ORDER_WAREHOUSE": (
        "Confirm the alternate warehouse accepted the allocation and the order SLA "
        "countdown is healthy."
    ),
    "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE": (
        "Schedule the recommended composite index migration during a low-traffic window "
        "and confirm the dispatch monitor checkpoint advances."
    ),
}


@dataclass(frozen=True, slots=True)
class RcaReport:
    """One rendered RCA document ready for an HTTP download response."""

    incident_key: str
    filename: str
    markdown: str
    generated_at: datetime


async def export_rca(
    incident_id: UUID,
    *,
    now: datetime | None = None,
) -> RcaReport:
    """Load persisted evidence and render the Markdown RCA for one incident.

    Raises:
        NotFoundError: If the incident does not exist.
        ConflictError: If no triage run exists or its persisted plan is corrupt.
    """
    generated_at = _utc_now(now)

    async with readonly_session_factory() as session:
        incident = await session.get(Incident, incident_id)
        if incident is None:
            raise NotFoundError(
                "Incident was not found.",
                details={"incident_id": str(incident_id)},
            )

        audit_log = (
            await session.execute(
                select(PatchAuditLog)
                .where(PatchAuditLog.incident_id == incident_id)
                .order_by(PatchAuditLog.applied_at.desc(), PatchAuditLog.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        triage_run: TriageRun | None = None
        if audit_log is not None and audit_log.triage_run_id is not None:
            triage_run = await session.get(TriageRun, audit_log.triage_run_id)
        if triage_run is None:
            triage_run = (
                await session.execute(
                    select(TriageRun)
                    .where(TriageRun.incident_id == incident_id)
                    .order_by(TriageRun.created_at.desc(), TriageRun.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        if triage_run is None:
            raise ConflictError(
                "No triage run exists for this incident; RCA export requires triage evidence.",
                details={"incident_id": str(incident_id)},
            )

        plan = _parse_plan(triage_run)
        logs = list(
            (
                await session.execute(
                    select(IncidentLog)
                    .where(IncidentLog.incident_id == incident_id)
                    .order_by(IncidentLog.created_at, IncidentLog.id)
                    .limit(_MAX_LOG_ROWS)
                )
            )
            .scalars()
            .all()
        )

    markdown = render_rca_markdown(
        incident=incident,
        triage_run=triage_run,
        plan=plan,
        audit_log=audit_log,
        logs=logs,
        generated_at=generated_at,
    )
    logger.info(
        "rca.exported",
        incident_id=str(incident_id),
        incident_key=incident.incident_key,
        triage_run_id=str(triage_run.id),
        audit_id=str(audit_log.id) if audit_log is not None else None,
        character_count=len(markdown),
    )
    return RcaReport(
        incident_key=incident.incident_key,
        filename=f"RCA-{incident.incident_key}.md",
        markdown=markdown,
        generated_at=generated_at,
    )


def render_rca_markdown(
    *,
    incident: Incident,
    triage_run: TriageRun,
    plan: TriagePlanOutput,
    audit_log: PatchAuditLog | None,
    logs: Sequence[IncidentLog],
    generated_at: datetime,
) -> str:
    """Render the eight-section audit-ready RCA Markdown document."""
    lines: list[str] = [
        f"# Root Cause Analysis — {incident.incident_key}",
        "",
        _table_header("Field", "Value"),
        _table_divider(2),
        _table_row("Incident", incident.incident_key),
        _table_row("Title", incident.title),
        _table_row("Severity", incident.severity),
        _table_row("Status", incident.status),
        _table_row("Correlation ID", incident.correlation_id),
        _table_row("Error Code", incident.error_code),
        _table_row("SLA Due", _format_dt(incident.sla_due_at)),
        _table_row("Created", _format_dt(incident.created_at)),
        _table_row("Resolved", _format_dt(incident.resolved_at)),
        _table_row("Triage Run", str(triage_run.id)),
        _table_row("Generated", _format_dt(generated_at)),
        "",
    ]

    lines.extend(_summary_section(incident, plan, audit_log))
    lines.extend(_timeline_section(incident, triage_run, audit_log, logs))
    lines.extend(_root_cause_section(plan))
    lines.extend(_blast_radius_section(triage_run))
    lines.extend(_sql_evidence_section(triage_run))
    lines.extend(_cited_sops_section(triage_run, plan))
    lines.extend(_applied_patch_section(audit_log))
    lines.extend(_follow_up_section(plan, audit_log))

    lines.extend(
        [
            "---",
            "",
            f"_Generated by SupplyPatch at {_format_dt(generated_at)}._",
            "",
        ]
    )
    return "\n".join(lines)


def _summary_section(
    incident: Incident,
    plan: TriagePlanOutput,
    audit_log: PatchAuditLog | None,
) -> list[str]:
    """Render the executive summary and remediation outcome."""
    remediation = plan.remediation
    lines = [
        "## 1. Summary",
        "",
        f"**{incident.title}**",
        "",
        incident.description,
        "",
        f"**Root cause:** {plan.root_cause}",
        "",
        f"**Remediation:** `{remediation.action_type}` — {remediation.explanation}",
        "",
    ]
    if audit_log is None:
        lines.append(
            "**Outcome:** No patch has been applied yet. The approved remediation remains "
            "pending human confirmation."
        )
    else:
        lines.append(
            f"**Outcome:** Patch audit `{audit_log.id}` was applied at "
            f"{_format_dt(audit_log.applied_at)} and the incident was resolved."
        )
    lines.append("")
    return lines


def _timeline_section(
    incident: Incident,
    triage_run: TriageRun,
    audit_log: PatchAuditLog | None,
    logs: Sequence[IncidentLog],
) -> list[str]:
    """Render a chronological timeline of incident, triage, and patch events."""
    events: list[tuple[datetime, str, str]] = [
        (incident.created_at, "Incident opened", f"{incident.incident_key} — {incident.title}"),
        (
            triage_run.created_at,
            "Triage run completed",
            f"{triage_run.critic_status} · {triage_run.llm_provider}/{triage_run.llm_model}",
        ),
    ]
    for log in logs:
        events.append((log.created_at, log.event, log.message))
    if audit_log is not None:
        events.append(
            (
                audit_log.applied_at,
                "Patch applied",
                f"{audit_log.action_type} · audit {audit_log.id}",
            )
        )
    if incident.resolved_at is not None:
        events.append(
            (
                incident.resolved_at,
                "Incident resolved",
                f"SLA due {_format_dt(incident.sla_due_at)}",
            )
        )
    events.sort(key=lambda event: _sort_key(event[0]))

    lines = [
        "## 2. Timeline",
        "",
        _table_header("Timestamp (UTC)", "Event", "Detail"),
        _table_divider(3),
    ]
    for timestamp, event, detail in events:
        lines.append(_table_row(_format_dt(timestamp), event, detail))
    lines.append("")
    return lines


def _root_cause_section(plan: TriagePlanOutput) -> list[str]:
    """Render the root cause and its contributing factors."""
    lines = [
        "## 3. Root Cause vs. Contributing Factors",
        "",
        "### Root Cause",
        "",
        plan.root_cause,
        "",
        "### Contributing Factors",
        "",
    ]
    if plan.contributing_factors:
        lines.extend(f"- {factor}" for factor in plan.contributing_factors)
    else:
        lines.append("- None recorded.")
    lines.append("")
    return lines


def _blast_radius_section(triage_run: TriageRun) -> list[str]:
    """Render the persisted blast-radius estimate."""
    blast_radius = _blast_radius(triage_run)
    lines = [
        "## 4. Blast Radius",
        "",
        _table_header("Metric", "Value"),
        _table_divider(2),
        _table_row("Affected orders", _join_or_none(blast_radius.affected_order_ids)),
        _table_row("Affected warehouses", _join_or_none(blast_radius.affected_warehouses)),
        _table_row("Affected SKUs", _join_or_none(blast_radius.affected_skus)),
        _table_row("Impacted units", blast_radius.impacted_units),
        _table_row("SLA breach imminent", blast_radius.sla_breach_imminent),
        "",
    ]
    return lines


def _sql_evidence_section(triage_run: TriageRun) -> list[str]:
    """Render every persisted diagnostic query and its result table."""
    queries = _diagnostic_queries(triage_run)
    lines = ["## 5. SQL Evidence", ""]
    if not queries:
        lines.extend(["No diagnostic queries were persisted for this triage run.", ""])
        return lines

    for index, query in enumerate(queries, start=1):
        code = _text(query.get("template_code")) or f"query-{index}"
        title = _text(query.get("title")) or code
        status = _text(query.get("status")) or "unknown"
        lines.extend([f"### {index}. `{code}` — {title}", "", f"- Status: `{status}`"])

        error = _text(query.get("error"))
        if error is not None:
            lines.append(f"- Error: {error}")

        result = query.get("result")
        if not isinstance(result, Mapping):
            lines.extend(["- No query result was persisted.", ""])
            continue

        row_count = _int_value(result.get("row_count"))
        duration_ms = _float_value(result.get("duration_ms"))
        truncated = bool(result.get("truncated", False))
        lines.append(
            f"- Rows: {row_count} · Duration: {_format_duration(duration_ms)} · "
            f"Truncated: {_yes_no(truncated)}"
        )

        sql = _SQL_BY_TEMPLATE.get(code)
        if sql is not None:
            lines.extend(["", "```sql", sql, "```"])

        columns = _string_list(result.get("columns"))
        rows = _row_list(result.get("rows"))
        if columns and rows:
            lines.extend(["", _table_header(*columns), _table_divider(len(columns))])
            for row in rows[:_MAX_SQL_ROWS]:
                lines.append(_table_row(*(row.get(column) for column in columns)))
            if len(rows) > _MAX_SQL_ROWS:
                lines.append(
                    f"\n_{len(rows) - _MAX_SQL_ROWS} additional row(s) omitted from the report._"
                )
        elif status == "ok":
            lines.extend(["", "_The query returned no rows._"])
        lines.append("")
    return lines


def _cited_sops_section(triage_run: TriageRun, plan: TriagePlanOutput) -> list[str]:
    """Render the retrieved SOP excerpts cited by the triage plan."""
    runbooks = _runbooks(triage_run)
    lines = ["## 6. Cited SOPs", ""]
    if not runbooks:
        codes = ", ".join(f"`{code}`" for code in plan.cited_runbook_codes)
        lines.extend(
            [
                f"The triage plan cited {codes}, but the runbook excerpts were not persisted.",
                "",
            ]
        )
        return lines

    for runbook in runbooks:
        code = _text(runbook.get("runbook_code")) or "UNKNOWN"
        title = _text(runbook.get("title")) or code
        score = _float_value(runbook.get("score"))
        content = _text(runbook.get("content_markdown"))
        lines.extend([f"### `{code}` — {title}", ""])
        if score is not None:
            lines.extend([f"- Hybrid relevance score: {score:.2f}", ""])
        lines.extend([content or "_Runbook content was not captured._", ""])
    return lines


def _applied_patch_section(audit_log: PatchAuditLog | None) -> list[str]:
    """Render the committed patch, its before/after snapshots, and rollback plan."""
    lines = ["## 7. Applied Patch Diff", ""]
    if audit_log is None:
        lines.extend(["No patch has been applied to this incident yet.", ""])
        return lines

    lines.extend(
        [
            _table_header("Field", "Value"),
            _table_divider(2),
            _table_row("Audit ID", audit_log.id),
            _table_row("Action", f"`{audit_log.action_type}`"),
            _table_row("Applied At", _format_dt(audit_log.applied_at)),
            _table_row("Operator Note", audit_log.operator_note or "—"),
            "",
            f"**SQL summary:** {audit_log.executed_sql_summary}",
            "",
            "### Before Snapshot",
            "",
            "```json",
            _json_block(audit_log.before_snapshot),
            "```",
            "",
            "### After Snapshot",
            "",
            "```json",
            _json_block(audit_log.after_snapshot),
            "```",
            "",
            "### Rollback Strategy",
            "",
            audit_log.rollback_strategy,
            "",
        ]
    )
    return lines


def _follow_up_section(
    plan: TriagePlanOutput,
    audit_log: PatchAuditLog | None,
) -> list[str]:
    """Render deterministic follow-up actions derived from the patch outcome."""
    follow_ups: list[str] = []
    if audit_log is None:
        follow_ups.append(
            "Complete the transactional dry-run, review the before/after diff, and apply "
            "the approved remediation."
        )
    else:
        follow_ups.append(
            "Confirm the patched state remains stable through the next business cycle."
        )
        action_follow_up = _ACTION_FOLLOW_UPS.get(str(audit_log.action_type))
        if action_follow_up is not None:
            follow_ups.append(action_follow_up)
        for skipped in _skipped_entries(audit_log.after_snapshot):
            key = _text(skipped.get("idempotency_key")) or _text(skipped.get("dlq_id")) or "unknown"
            follow_ups.append(
                f"Resolve skipped DLQ payload `{key}` with the missing operator input."
            )

    follow_ups.append(f"Keep the documented rollback ready: {plan.remediation.rollback_strategy}")
    if plan.confidence_score < 0.8:
        follow_ups.append(
            f"Re-review the cited SOPs; the triage confidence score was "
            f"{plan.confidence_score:.2f}."
        )
    follow_ups.append("Share the customer-facing summary and update the incident record.")

    lines = ["## 8. Follow-Up Actions", ""]
    lines.extend(f"- {item}" for item in follow_ups)
    lines.append("")
    return lines


def _parse_plan(triage_run: TriageRun) -> TriagePlanOutput:
    """Parse a persisted plan, converting corruption into a safe 409 response."""
    try:
        return TriagePlanOutput.model_validate(triage_run.triage_plan)
    except PydanticValidationError as exc:
        raise ConflictError(
            "The triage run contains an invalid remediation plan.",
            details={"triage_run_id": str(triage_run.id)},
        ) from exc


def _blast_radius(triage_run: TriageRun) -> BlastRadius:
    """Parse the persisted blast radius, degrading to an empty estimate."""
    try:
        return BlastRadius.model_validate(triage_run.blast_radius)
    except PydanticValidationError:
        return BlastRadius()


def _diagnostic_queries(triage_run: TriageRun) -> list[Mapping[str, Any]]:
    """Return the persisted diagnostic query mappings in execution order."""
    report = triage_run.diagnostic_results
    if not isinstance(report, Mapping):
        return []
    queries = report.get("queries")
    if not isinstance(queries, list):
        return []
    return [query for query in queries if isinstance(query, Mapping)]


def _runbooks(triage_run: TriageRun) -> list[Mapping[str, Any]]:
    """Return the persisted retrieved runbook mappings."""
    payload = triage_run.retrieved_runbooks
    if not isinstance(payload, Mapping):
        return []
    runbooks = payload.get("runbooks")
    if not isinstance(runbooks, list):
        return []
    return [runbook for runbook in runbooks if isinstance(runbook, Mapping)]


def _skipped_entries(after_snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return DLQ entries that a patch intentionally skipped."""
    skipped = after_snapshot.get("skipped_entries")
    if not isinstance(skipped, list):
        return []
    return [entry for entry in skipped if isinstance(entry, Mapping)]


def _table_header(*cells: object) -> str:
    """Render a Markdown table header row."""
    return _table_row(*cells)


def _table_divider(column_count: int) -> str:
    """Render a Markdown table divider row for ``column_count`` columns."""
    return _table_row(*("---" for _ in range(column_count)))


def _table_row(*cells: object) -> str:
    """Render one escaped Markdown table row."""
    return "| " + " | ".join(_cell(cell) for cell in cells) + " |"


def _cell(value: object) -> str:
    """Convert a value into a single Markdown table cell."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return _yes_no(value)
    if isinstance(value, Mapping):
        text = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    elif isinstance(value, (list, tuple)):
        text = ", ".join(_cell(item) for item in value) if value else "—"
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _json_block(value: Mapping[str, Any]) -> str:
    """Render a bounded, deterministic JSON code block body."""
    rendered = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, default=str)
    if len(rendered) > _MAX_SNAPSHOT_CHARS:
        rendered = f"{rendered[:_MAX_SNAPSHOT_CHARS]}\n... (truncated)"
    return rendered


def _join_or_none(values: Sequence[str]) -> str:
    """Join identifiers for a table cell, or render an em dash."""
    return ", ".join(values) if values else "—"


def _string_list(value: object) -> list[str]:
    """Return only string entries from a JSON list."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _row_list(value: object) -> list[Mapping[str, Any]]:
    """Return only mapping entries from a JSON list."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _int_value(value: object) -> int:
    """Coerce a persisted JSON scalar to an integer for display."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _float_value(value: object) -> float | None:
    """Coerce a persisted JSON scalar to a float for display."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _format_duration(duration_ms: float | None) -> str:
    """Format a diagnostic duration for the report."""
    return "—" if duration_ms is None else f"{duration_ms:.2f} ms"


def _yes_no(value: bool) -> str:
    """Render a boolean as a compact yes/no."""
    return "yes" if value else "no"


def _text(value: object) -> str | None:
    """Return a trimmed string or None for non-string/blank values."""
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return None


def _format_dt(value: datetime | None) -> str:
    """Format an aware or naive datetime as a stable UTC string."""
    if value is None:
        return "—"
    normalized = value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.strftime("%Y-%m-%d %H:%M:%S UTC")


def _sort_key(value: datetime) -> datetime:
    """Normalize a datetime for chronological sorting."""
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _utc_now(now: datetime | None) -> datetime:
    """Return an aware UTC datetime, rejecting naive caller input."""
    reference = datetime.now(UTC) if now is None else now
    if reference.tzinfo is None or reference.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return reference.astimezone(UTC)
