"""PostgreSQL logical backup/restore verification for the durable global clock."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from worldsim.server import db
from worldsim.server.db import SimulationClockTick
from worldsim.server.global_clock import GlobalClockService


def _run_pg_tool(command: list[str], *, password: str, input_bytes: bytes | None = None):
    env = os.environ.copy()
    env["PGPASSWORD"] = password
    return subprocess.run(
        command,
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=True,
    )


def _database_url(base_url, database: str) -> str:
    return base_url.set(database=database).render_as_string(hide_password=False)


def test_postgresql_custom_dump_restore_preserves_clock_history_and_fencing():
    """A real pg_dump/pg_restore round-trip must preserve clock authority.

    The source and restore targets are isolated temporary databases on the
    PostgreSQL 16 CI service. The test also proves restored append-only
    triggers remain installed and an expired pre-backup lease can be fenced.
    """
    raw_url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not raw_url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")
    assert shutil.which("pg_dump"), "pg_dump client is required for restore verification"
    assert shutil.which("pg_restore"), "pg_restore client is required for restore verification"

    base_url = make_url(raw_url)
    assert base_url.host and base_url.username
    source_name = f"clock_backup_src_{uuid.uuid4().hex[:12]}"
    target_name = f"clock_backup_dst_{uuid.uuid4().hex[:12]}"
    admin_url = base_url.set(database="postgres")
    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    source_engine = None
    target_engine = None
    created_databases: list[str] = []

    try:
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'CREATE DATABASE "{source_name}"'))
            created_databases.append(source_name)
            conn.execute(text(f'CREATE DATABASE "{target_name}"'))
            created_databases.append(target_name)

        source_engine = create_engine(_database_url(base_url, source_name), pool_pre_ping=True)
        target_engine = create_engine(_database_url(base_url, target_name), pool_pre_ping=True)
        db.ensure_schema(source_engine)
        source_sessions = sessionmaker(bind=source_engine)
        source_service = GlobalClockService(source_sessions)

        # Materialize three durable boundaries so the backup contains real
        # history and a non-zero cursor, not merely an empty initialized DB.
        with source_engine.begin() as conn:
            now_us = int(conn.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
            conn.execute(
                text("UPDATE simulation_clock SET epoch_at_us = :epoch, "
                     "next_tick_at_us = :due WHERE id = 1"),
                {"epoch": now_us - 180_000_001, "due": now_us - 120_000_001},
            )
        old_lease = source_service.acquire_lease("pre-backup-owner", lease_seconds=60)
        assert old_lease is not None
        issued = source_service.issue_due_ticks(
            old_lease.owner, old_lease.fencing_token, batch_size=10
        )
        assert [tick.sequence for tick in issued] == [1, 2, 3]

        # A backup can capture a lease from a process that no longer exists.
        # Make that lease expired before backup; restore must preserve its
        # fencing counter and allow a new owner to take over safely.
        with source_engine.begin() as conn:
            conn.execute(
                text("UPDATE simulation_clock SET lease_until_us = "
                     "(EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT - 1 "
                     "WHERE id = 1")
            )
        source_snapshot = source_service.snapshot()
        with source_sessions() as session:
            source_ticks = [
                (row.sequence, row.scheduled_at_us, row.issued_at_us,
                 row.schedule_interval_seconds)
                for row in session.scalars(
                    select(SimulationClockTick).order_by(SimulationClockTick.sequence)
                )
            ]

        dump_command = [
            "pg_dump", "--format=custom", "--no-owner", "--no-acl",
            "--host", base_url.host,
            "--port", str(base_url.port or 5432),
            "--username", base_url.username,
            "--dbname", source_name,
        ]
        dump = _run_pg_tool(
            dump_command, password=base_url.password or ""
        ).stdout
        assert dump.startswith(b"PGDMP"), "pg_dump did not produce a custom-format archive"

        restore_command = [
            "pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
            "--host", base_url.host,
            "--port", str(base_url.port or 5432),
            "--username", base_url.username,
            "--dbname", target_name,
        ]
        _run_pg_tool(
            restore_command, password=base_url.password or "", input_bytes=dump
        )

        restored_sessions = sessionmaker(bind=target_engine)
        restored_service = GlobalClockService(restored_sessions)
        assert restored_service.snapshot() == source_snapshot
        with restored_sessions() as session:
            restored_ticks = [
                (row.sequence, row.scheduled_at_us, row.issued_at_us,
                 row.schedule_interval_seconds)
                for row in session.scalars(
                    select(SimulationClockTick).order_by(SimulationClockTick.sequence)
                )
            ]
        assert restored_ticks == source_ticks

        # Verify both append-only trigger installations survived the restore.
        with target_engine.connect() as conn:
            for table in ("simulation_clock_ticks", "simulation_clock_changes"):
                trigger_count = conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_trigger "
                        "WHERE tgrelid = to_regclass(:table) AND NOT tgisinternal"
                    ),
                    {"table": table},
                )
                assert trigger_count >= 1, f"append-only trigger missing on {table}"

        # The restored stale owner cannot act as leader; a new lease increments
        # the durable fencing token and leaves the restored history unchanged.
        replacement = restored_service.acquire_lease(
            f"restored-{uuid.uuid4()}", lease_seconds=30
        )
        assert replacement is not None
        assert replacement.fencing_token == source_snapshot.fencing_token + 1
        with restored_sessions() as session:
            assert [
                row.sequence for row in session.scalars(
                    select(SimulationClockTick).order_by(SimulationClockTick.sequence)
                )
            ] == [1, 2, 3]
    finally:
        if source_engine is not None:
            source_engine.dispose()
        if target_engine is not None:
            target_engine.dispose()
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for database_name in reversed(created_databases):
                conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :database AND pid <> pg_backend_pid()"
                    ),
                    {"database": database_name},
                )
                conn.execute(text(f'DROP DATABASE IF EXISTS "{database_name}"'))
        admin_engine.dispose()
