"""Layer 2 of the SQL safety model: strict ``sqlglot`` AST validation.

Only a single ``SELECT`` (or a ``UNION`` whose leaves are all ``SELECT``) is
allowed. The validator rejects DML/DDL, writable CTEs, locking clauses,
``SELECT INTO``, dangerous PostgreSQL functions, stacked statements, and
missing or excessive ``LIMIT`` clauses. It never opens a database session.
"""

from __future__ import annotations

from typing import Final, cast

from sqlglot import exp, parse
from sqlglot.errors import ParseError

__all__ = [
    "FORBIDDEN_PG_FUNCTIONS",
    "MAX_DIAGNOSTIC_LIMIT",
    "SqlGuardViolationError",
    "validate_select",
]

MAX_DIAGNOSTIC_LIMIT: Final = 100

# Documented in docs/SECURITY_AND_PERF.md, plus related server-side functions
# that can block, mutate, or exfiltrate data even from a SELECT statement.
FORBIDDEN_PG_FUNCTIONS: Final[frozenset[str]] = frozenset(
    {
        "dblink",
        "dblink_exec",
        "lo_export",
        "lo_import",
        "nextval",
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_advisory_unlock",
        "pg_advisory_unlock_all",
        "pg_advisory_xact_lock",
        "pg_advisory_xact_lock_shared",
        "pg_backup_start",
        "pg_backup_stop",
        "pg_cancel_backend",
        "pg_create_logical_replication_slot",
        "pg_create_physical_replication_slot",
        "pg_create_restore_point",
        "pg_drop_replication_slot",
        "pg_export_snapshot",
        "pg_logical_emit_message",
        "pg_ls_dir",
        "pg_notify",
        "pg_promote",
        "pg_read_binary_file",
        "pg_read_file",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_start_backup",
        "pg_stat_file",
        "pg_stat_reset",
        "pg_stat_reset_archiver",
        "pg_stat_reset_backend",
        "pg_stat_reset_bgwriter",
        "pg_stat_reset_checkpointer",
        "pg_stat_reset_io",
        "pg_stat_reset_logical_replication_worker",
        "pg_stat_reset_replication_origin",
        "pg_stat_reset_replication_slot",
        "pg_stat_reset_shared",
        "pg_stat_reset_single_function_counters",
        "pg_stat_reset_single_table_counters",
        "pg_stat_reset_slru",
        "pg_stat_reset_subscription_stats",
        "pg_stat_reset_wal",
        "pg_stat_reset_wal_receiver",
        "pg_stop_backup",
        "pg_switch_wal",
        "pg_terminate_backend",
        "pg_try_advisory_lock",
        "pg_try_advisory_lock_shared",
        "pg_try_advisory_xact_lock",
        "pg_try_advisory_xact_lock_shared",
        "set_config",
        "setval",
    }
)

_FORBIDDEN_NODE_TYPES: Final[tuple[type[object], ...]] = (
    exp.DML,
    exp.DDL,
    exp.Command,
    exp.Copy,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Grant,
    exp.Set,
    exp.Pragma,
    exp.Analyze,
    exp.Lock,
    exp.Into,
    exp.Use,
    exp.LoadData,
    exp.Refresh,
    exp.Comment,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
)


class SqlGuardViolationError(ValueError):
    """Raised when diagnostic SQL fails the AST allowlist."""

    def __init__(self, message: str, *, violation: str = "SQL_GUARD_VIOLATION") -> None:
        super().__init__(message)
        self.violation = violation


def validate_select(sql: str, *, max_limit: int = MAX_DIAGNOSTIC_LIMIT) -> str:
    """Validate one read-only diagnostic statement and return its source text.

    Args:
        sql: The candidate SQL string.
        max_limit: Maximum permitted ``LIMIT``. Must be between 1 and 100.

    Raises:
        SqlGuardViolationError: If the statement is not a single safe SELECT.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SqlGuardViolationError(
            "SQL must contain exactly one non-empty statement.",
            violation="EMPTY_SQL",
        )
    if not 1 <= max_limit <= MAX_DIAGNOSTIC_LIMIT:
        raise ValueError(f"max_limit must be between 1 and {MAX_DIAGNOSTIC_LIMIT}.")

    try:
        statements = parse(sql, read="postgres")
    except (ParseError, ValueError) as exc:
        raise SqlGuardViolationError(
            f"SQL could not be parsed as PostgreSQL: {exc}",
            violation="PARSE_ERROR",
        ) from exc

    if len(statements) != 1:
        raise SqlGuardViolationError(
            "SQL must contain exactly one statement; stacked statements are forbidden.",
            violation="STACKED_STATEMENTS",
        )

    statement = statements[0]
    if statement is None:
        raise SqlGuardViolationError(
            "SQL must contain exactly one non-empty statement.",
            violation="EMPTY_SQL",
        )
    parsed_statement = cast(exp.Expression, statement)

    if not _is_allowed_root(parsed_statement):
        raise SqlGuardViolationError(
            "Only SELECT statements and UNIONs of SELECTs are allowed.",
            violation="NON_SELECT",
        )

    for node in parsed_statement.walk():
        _reject_forbidden_node(cast(exp.Expression, node))

    _validate_limit(parsed_statement, max_limit=max_limit)
    return sql.strip()


def _is_allowed_root(statement: exp.Expression) -> bool:
    """Return True for a SELECT or a UNION tree whose leaves are SELECTs."""
    if isinstance(statement, exp.Select) and type(statement) is exp.Select:
        return True
    if isinstance(statement, exp.Union) and type(statement) is exp.Union:
        return _union_branches_are_selects(statement)
    return False


def _union_branches_are_selects(statement: exp.Union) -> bool:
    """Recursively verify that every UNION leaf is a plain SELECT."""
    for branch in (statement.this, statement.expression):
        if isinstance(branch, exp.Select) and type(branch) is exp.Select:
            continue
        if (
            isinstance(branch, exp.Union)
            and type(branch) is exp.Union
            and _union_branches_are_selects(branch)
        ):
            continue
        return False
    return True


def _reject_forbidden_node(node: exp.Expression) -> None:
    """Raise when an AST node represents a write, lock, or other unsafe operation."""
    if isinstance(node, exp.Into):
        raise SqlGuardViolationError(
            "SELECT INTO is not allowed.",
            violation="SELECT_INTO",
        )
    if isinstance(node, exp.Lock):
        raise SqlGuardViolationError(
            "Locking clauses (FOR UPDATE/SHARE) are not allowed.",
            violation="LOCKING_CLAUSE",
        )
    if isinstance(node, (exp.DML, exp.DDL)):
        raise SqlGuardViolationError(
            "Write and DDL statements are not allowed.",
            violation="WRITE_STATEMENT",
        )
    if isinstance(node, _FORBIDDEN_NODE_TYPES):
        raise SqlGuardViolationError(
            f"Statement type {type(node).__name__} is not allowed.",
            violation="FORBIDDEN_STATEMENT",
        )
    if isinstance(node, exp.Func):
        function_name = _function_name(node)
        if function_name in FORBIDDEN_PG_FUNCTIONS:
            raise SqlGuardViolationError(
                f"Forbidden PostgreSQL function: {function_name}.",
                violation="FORBIDDEN_FUNCTION",
            )


def _function_name(node: exp.Func) -> str:
    """Return a lowercase unqualified function name for allowlist checks."""
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return str(node.sql_name()).lower()


def _validate_limit(statement: exp.Expression, *, max_limit: int) -> None:
    """Require a literal, non-negative LIMIT no greater than ``max_limit``."""
    limit = statement.args.get("limit")
    if limit is None:
        raise SqlGuardViolationError(
            f"Diagnostic SQL must include an explicit LIMIT <= {max_limit}.",
            violation="MISSING_LIMIT",
        )
    if isinstance(limit, exp.Fetch):
        raise SqlGuardViolationError(
            f"Diagnostic SQL LIMIT must be an integer literal between 0 and {max_limit}.",
            violation="INVALID_LIMIT",
        )

    expression = limit.expression
    if not isinstance(expression, exp.Literal) or not expression.is_int:
        raise SqlGuardViolationError(
            f"Diagnostic SQL LIMIT must be an integer literal between 0 and {max_limit}.",
            violation="INVALID_LIMIT",
        )

    try:
        value = int(expression.this)
    except (TypeError, ValueError) as exc:
        raise SqlGuardViolationError(
            f"Diagnostic SQL LIMIT must be an integer literal between 0 and {max_limit}.",
            violation="INVALID_LIMIT",
        ) from exc

    if value < 0 or value > max_limit:
        raise SqlGuardViolationError(
            f"Diagnostic SQL LIMIT must be an integer literal between 0 and {max_limit}.",
            violation="LIMIT_TOO_HIGH",
        )
