from __future__ import annotations

import pytest

from app.safety.sql_guard import SqlGuardViolationError, validate_select


@pytest.mark.unit
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 LIMIT 1",
        "SELECT * FROM orders LIMIT 20",
        "SELECT * FROM orders LIMIT 100",
        "SELECT * FROM orders LIMIT 0",
        "SELECT * FROM orders LIMIT 1 OFFSET 50",
        "SELECT * FROM orders WHERE id = :id LIMIT 1",
        "SELECT * FROM orders WHERE id = $1 LIMIT 1",
        "WITH x AS (SELECT 1 AS one) SELECT * FROM x LIMIT 10",
        "WITH x AS (SELECT 1 AS one), y AS (SELECT 2 AS two) SELECT * FROM x CROSS JOIN y LIMIT 10",
        "SELECT 1 UNION SELECT 2 LIMIT 5",
        "SELECT 1 UNION SELECT 2 UNION SELECT 3 LIMIT 5",
        "SELECT * FROM pg_stat_activity LIMIT 20",
        "SELECT current_setting('transaction_read_only') AS read_only LIMIT 1",
        "SELECT pg_blocking_pids(123) AS blocking_pids LIMIT 1",
        "SELECT 1 LIMIT 1;",
    ],
)
def test_accepts_safe_read_only_selects(sql: str) -> None:
    assert validate_select(sql) == sql.strip()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("sql", "match"),
    [
        ("DROP TABLE orders", "Only SELECT"),
        ("DELETE FROM orders", "Only SELECT"),
        ("UPDATE orders SET status = 'X'", "Only SELECT"),
        ("INSERT INTO orders (id) VALUES ('x')", "Only SELECT"),
        ("TRUNCATE orders", "Only SELECT"),
        ("ALTER TABLE orders ADD COLUMN x INT", "Only SELECT"),
        ("CREATE TABLE x (id INT)", "Only SELECT"),
        (
            "MERGE INTO orders o USING orders s ON o.id = s.id WHEN MATCHED THEN DELETE",
            "Only SELECT",
        ),
        ("EXPLAIN SELECT 1 LIMIT 1", "Only SELECT"),
        ("COPY orders TO STDOUT", "Only SELECT"),
        ("SELECT 1; DROP TABLE orders", "exactly one"),
        ("SELECT 1 LIMIT 1; SELECT 2", "exactly one"),
        ("SELECT 1 LIMIT 1;;", "exactly one"),
        ("/* diagnostic */ SELECT 1 LIMIT 1; -- trailing comment", "exactly one"),
        ("SELECT 1 LIMIT 1; ; DROP TABLE orders", "exactly one"),
        (
            "WITH x AS (DELETE FROM orders RETURNING id) SELECT * FROM x LIMIT 1",
            "Write and DDL",
        ),
        (
            "WITH x AS (UPDATE orders SET status = 'X' RETURNING id) SELECT * FROM x LIMIT 1",
            "Write and DDL",
        ),
        (
            "WITH x AS (INSERT INTO orders (id) VALUES ('x') RETURNING id) SELECT * FROM x LIMIT 1",
            "Write and DDL",
        ),
        ("SELECT * FROM orders LIMIT 1 FOR UPDATE", "Locking"),
        ("SELECT * FROM orders LIMIT 1 FOR SHARE", "Locking"),
        ("SELECT * FROM orders LIMIT 1 FOR NO KEY UPDATE", "Locking"),
        ("SELECT * FROM orders LIMIT 1 FOR KEY SHARE", "Locking"),
        ("SELECT * FROM orders LIMIT 1 FOR UPDATE SKIP LOCKED", "Locking"),
        ("SELECT * FROM orders LIMIT 1 FOR UPDATE NOWAIT", "Locking"),
        ("SELECT * FROM orders LIMIT 1 FOR UPDATE OF orders", "Locking"),
        ("SELECT * INTO temp_orders FROM orders LIMIT 1", "SELECT INTO"),
        ("SELECT pg_sleep(5) LIMIT 1", "pg_sleep"),
        ('SELECT "pg_sleep"(5) LIMIT 1', "pg_sleep"),
        ("SELECT pg_catalog.pg_sleep(5) LIMIT 1", "pg_sleep"),
        ("SELECT pg_sleep_for('5 seconds') LIMIT 1", "pg_sleep_for"),
        ("SELECT pg_sleep_until('2026-01-01') LIMIT 1", "pg_sleep_until"),
        ("SELECT pg_terminate_backend(123) LIMIT 1", "pg_terminate_backend"),
        ("SELECT pg_cancel_backend(123) LIMIT 1", "pg_cancel_backend"),
        ("SELECT pg_read_file('/etc/passwd') LIMIT 1", "pg_read_file"),
        ("SELECT pg_read_binary_file('/etc/passwd') LIMIT 1", "pg_read_binary_file"),
        ("SELECT pg_ls_dir('.') LIMIT 1", "pg_ls_dir"),
        ("SELECT pg_stat_file('/etc/passwd') LIMIT 1", "pg_stat_file"),
        ("SELECT lo_import('/etc/passwd') LIMIT 1", "lo_import"),
        ("SELECT lo_export(1, '/tmp/x') LIMIT 1", "lo_export"),
        ("SELECT dblink_exec('x', 'y') LIMIT 1", "dblink_exec"),
        ("SELECT set_config('a', 'b', true) LIMIT 1", "set_config"),
        ("SELECT nextval('x') LIMIT 1", "nextval"),
        ("SELECT setval('x', 1) LIMIT 1", "setval"),
        ("SELECT pg_advisory_lock(1) LIMIT 1", "pg_advisory_lock"),
        ("SELECT pg_try_advisory_xact_lock(1) LIMIT 1", "pg_try_advisory_xact_lock"),
        ("SELECT pg_reload_conf() LIMIT 1", "pg_reload_conf"),
        ("SELECT pg_switch_wal() LIMIT 1", "pg_switch_wal"),
        ("SELECT * FROM orders", "explicit LIMIT"),
        ("SELECT 1 UNION SELECT 2", "explicit LIMIT"),
        ("SELECT * FROM orders LIMIT 101", "LIMIT"),
        ("SELECT * FROM orders LIMIT 500", "LIMIT"),
        ("SELECT * FROM orders LIMIT 100.5", "LIMIT"),
        ("SELECT * FROM orders LIMIT NULL", "LIMIT"),
        ("SELECT * FROM orders LIMIT ALL", "LIMIT"),
        ("SELECT * FROM orders LIMIT -1", "LIMIT"),
        ("SELECT * FROM orders LIMIT :limit", "LIMIT"),
        ("SELECT * FROM orders LIMIT 1 + 1", "LIMIT"),
        ("SELECT * FROM orders LIMIT (SELECT 1)", "LIMIT"),
        ("SELECT * FROM orders FETCH FIRST 5 ROWS ONLY", "LIMIT"),
        ("SELECT 1 EXCEPT SELECT 2 LIMIT 1", "Only SELECT"),
        ("SELECT 1 INTERSECT SELECT 2 LIMIT 1", "Only SELECT"),
        ("", "exactly one"),
        ("-- only a comment", "exactly one"),
    ],
)
def test_rejects_unsafe_sql(sql: str, match: str) -> None:
    with pytest.raises(SqlGuardViolationError, match=match):
        validate_select(sql)


@pytest.mark.unit
def test_guard_returns_specific_violation_codes() -> None:
    with pytest.raises(SqlGuardViolationError) as exc_info:
        validate_select("SELECT * FROM orders")

    assert exc_info.value.violation == "MISSING_LIMIT"


@pytest.mark.unit
def test_custom_max_limit_is_enforced() -> None:
    assert validate_select("SELECT 1 LIMIT 10", max_limit=10) == "SELECT 1 LIMIT 10"

    with pytest.raises(SqlGuardViolationError, match="LIMIT"):
        validate_select("SELECT 1 LIMIT 11", max_limit=10)


@pytest.mark.unit
def test_invalid_max_limit_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_limit"):
        validate_select("SELECT 1 LIMIT 1", max_limit=0)

    with pytest.raises(ValueError, match="max_limit"):
        validate_select("SELECT 1 LIMIT 1", max_limit=101)
