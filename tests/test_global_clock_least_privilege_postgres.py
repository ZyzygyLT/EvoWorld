"""Least-privilege PostgreSQL role integration test for the global clock."""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from worldsim.server import db
from worldsim.server.db import UserRow
from worldsim.server.global_clock import GlobalClockService


@pytest.fixture
def restricted_clock_service():
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    admin_engine = create_engine(url, pool_pre_ping=True)
    db.ensure_schema(admin_engine)
    # Isolate this test from the durable clock state left by earlier tests.
    # A due frontier proves the runtime role can INSERT a tick.
    with admin_engine.begin() as conn:
        now_us = conn.exec_driver_sql(
            "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
        ).scalar_one()
        conn.execute(text(
            "UPDATE simulation_clock SET "
            "next_tick_at_us = :next_tick, next_tick_interval_seconds = interval_seconds, "
            "lease_owner = NULL, lease_until_us = NULL "
            "WHERE id = 1"
        ), {"next_tick": int(now_us) - 1_000_000})
    role = f"clock_rt_{uuid4().hex[:16]}"
    password = uuid4().hex
    try:
        with admin_engine.begin() as conn:
            database = conn.exec_driver_sql("SELECT current_database()").scalar_one()
            conn.exec_driver_sql(
                f'CREATE ROLE "{role}" LOGIN PASSWORD \'{password}\''
            )
            conn.exec_driver_sql(
                f'GRANT CONNECT ON DATABASE "{database}" TO "{role}"'
            )
            conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA public TO "{role}"')
            conn.exec_driver_sql(
                f'GRANT SELECT ON TABLE simulation_clock TO "{role}"'
            )
            conn.exec_driver_sql(
                f'GRANT UPDATE (lease_owner, lease_until_us, fencing_token, updated_at_us, '
                f'last_issued_sequence, next_tick_at_us, next_tick_interval_seconds, interval_seconds) '
                f'ON TABLE simulation_clock TO "{role}"'
            )
            conn.exec_driver_sql(
                f'GRANT SELECT, INSERT ON TABLE simulation_clock_ticks TO "{role}"'
            )
            conn.exec_driver_sql(
                f'GRANT SELECT, INSERT ON TABLE simulation_clock_changes TO "{role}"'
            )
            conn.exec_driver_sql(
                f'GRANT USAGE, SELECT ON SEQUENCE simulation_clock_changes_id_seq TO "{role}"'
            )
            conn.exec_driver_sql(
                f'GRANT SELECT (id, is_admin) ON TABLE users TO "{role}"'
            )

        runtime_url = make_url(url).set(username=role, password=password)
        runtime_engine = create_engine(runtime_url, pool_pre_ping=True)
        sessions = sessionmaker(bind=runtime_engine)
        yield admin_engine, runtime_engine, sessions, role
        runtime_engine.dispose()
    finally:
        with admin_engine.begin() as conn:
            conn.exec_driver_sql(f'DROP OWNED BY "{role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{role}"')
        admin_engine.dispose()


def test_postgresql_clock_runtime_role_has_only_required_privileges(
    restricted_clock_service,
):
    admin_engine, _runtime_engine, sessions, role = restricted_clock_service
    service = GlobalClockService(sessions)

    service.snapshot()
    lease = service.acquire_lease(f"restricted-{role}", lease_seconds=60)
    assert lease is not None
    service.renew_lease(lease.owner, lease.fencing_token, lease_seconds=60)
    issued = service.issue_due_ticks(lease.owner, lease.fencing_token)
    assert len(issued) == 1  # Prove INSERT works under the restricted runtime role.
    service.release_lease(lease.owner, lease.fencing_token)

    with admin_engine.begin() as conn:
        admin = UserRow(
            username=f"restricted-admin-{uuid4()}",
            pw_hash="test-only",
            created_at="2026-11-29T00:00:00Z",
            is_admin=1,
        )
        from sqlalchemy.orm import Session
        with Session(bind=conn) as session:
            session.add(admin)
            session.flush()
            admin_id = admin.id
            session.commit()

    assert service.change_interval(
        admin_user_id=admin_id,
        new_interval_seconds=61,
        reason="least privilege integration",
    ).changed

    forbidden = (
        "UPDATE simulation_clock_ticks SET issued_at_us = issued_at_us WHERE sequence = 1",
        "DELETE FROM simulation_clock_ticks",
        "UPDATE simulation_clock_changes SET reason = reason",
        "DELETE FROM simulation_clock_changes",
        "TRUNCATE simulation_clock_ticks",
        "CREATE TABLE forbidden_runtime_ddl (id INTEGER)",
        "UPDATE users SET is_admin = 0",
        "SELECT pw_hash FROM users LIMIT 1",
    )
    # Each statement gets its own transaction. Otherwise the first PostgreSQL
    # permission error aborts the transaction and later statements only test
    # PostgreSQL's "current transaction is aborted" behavior.
    for statement in forbidden:
        with sessions() as session:
            with pytest.raises(DBAPIError):
                session.execute(text(statement))
            session.rollback()

    with sessions() as session:
        grants = session.execute(text(
            "SELECT has_table_privilege(current_user, 'simulation_clock', 'UPDATE'), "
            "has_column_privilege(current_user, 'simulation_clock', 'lease_owner', 'UPDATE'), "
            "has_column_privilege(current_user, 'simulation_clock', 'epoch_at_us', 'UPDATE'), "
            "has_table_privilege(current_user, 'simulation_clock_ticks', 'DELETE'), "
            "has_table_privilege(current_user, 'simulation_clock_ticks', 'TRUNCATE'), "
            "has_table_privilege(current_user, 'simulation_clock_changes', 'UPDATE'), "
            "has_table_privilege(current_user, 'users', 'UPDATE')"
        )).one()
        assert grants == (False, True, False, False, False, False, False)
