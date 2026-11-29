"""PostgreSQL integration coverage for F7-G.1.

The CI PostgreSQL service is an ephemeral database dedicated to this job.
These tests exercise real PostgreSQL DDL, advisory-lock schema startup,
row-lock lease arbitration, durable tick issuance, cadence changes, and
fencing across independent SQLAlchemy sessions.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import sessionmaker

import worldsim.server.db as db
from worldsim.server.db import (
    SimulationClock,
    SimulationClockChange,
    SimulationClockTick,
    UserRow,
)
from worldsim.server.global_clock import (
    GlobalClockLeaseLost,
    GlobalClockService,
)


@pytest.fixture(scope="module")
def postgres_clock_env():
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=10)
    try:
        # Deliberately race independent startup connections against a fresh
        # ephemeral PostgreSQL database. ensure_schema owns the advisory lock.
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _n: db.ensure_schema(engine), range(4)))

        sessions = sessionmaker(bind=engine)
        yield engine, sessions, GlobalClockService(sessions)
    finally:
        engine.dispose()


def test_postgresql_schema_lease_ticks_cadence_and_fencing(postgres_clock_env):
    engine, sessions, service = postgres_clock_env

    with sessions() as session:
        assert session.scalar(
            select(func.count()).select_from(SimulationClock)
        ) == 1
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.interval_seconds == 60
        assert clock.next_tick_interval_seconds == 60
        assert clock.last_issued_sequence == 0
        assert clock.next_tick_at_us == clock.epoch_at_us + 60_000_000

        # Keep this integration test deterministic while using PostgreSQL's
        # actual clock to choose a due window.
        now_us = int(session.scalar(text(
            "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
        )))
        clock.epoch_at_us = 0
        clock.interval_seconds = 60
        clock.next_tick_at_us = now_us - 120_000_000
        clock.next_tick_interval_seconds = 60
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(delete(SimulationClockTick))
        session.execute(delete(SimulationClockChange))
        admin = UserRow(
            username="f7-g1-postgres-admin",
            pw_hash="test-only",
            created_at="2026-11-28T00:00:00Z",
            is_admin=1,
        )
        session.add(admin)
        session.commit()
        admin_id = int(admin.id)

    contenders = 8
    barrier = Barrier(contenders)

    def acquire(index: int):
        barrier.wait(timeout=10)
        return service.acquire_lease(f"pg-worker-{index}", lease_seconds=120)

    with ThreadPoolExecutor(max_workers=contenders) as pool:
        results = list(pool.map(acquire, range(contenders)))

    winners = [lease for lease in results if lease is not None]
    assert len(winners) == 1
    leader = winners[0]
    snapshot = service.snapshot()
    assert snapshot.lease_owner == leader.owner
    assert snapshot.fencing_token == leader.fencing_token == 1

    # Two independent sessions race to issue the same due boundaries.
    # The singleton row lock must serialize them: one emits the contiguous
    # batch and the other observes no remaining due work.
    issuer_barrier = Barrier(2)

    def issue(_index: int):
        issuer_barrier.wait(timeout=10)
        return service.issue_due_ticks(leader.owner, leader.fencing_token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = list(pool.map(issue, range(2)))

    issued = [tick for batch in batches for tick in batch]
    assert sorted(tick.sequence for tick in issued) == [1, 2, 3]
    assert sorted(tick.scheduled_at_us for tick in issued) == [
        min(tick.scheduled_at_us for tick in issued),
        min(tick.scheduled_at_us for tick in issued) + 60_000_000,
        min(tick.scheduled_at_us for tick in issued) + 120_000_000,
    ]
    assert sorted(len(batch) for batch in batches) == [0, 3]
    assert service.snapshot().last_issued_sequence == 3

    # Cadence change keeps the already-scheduled next boundary and only
    # changes the interval used after that boundary.
    before_change = service.snapshot()
    change = service.change_interval(
        admin_user_id=admin_id,
        new_interval_seconds=30,
        reason="PostgreSQL integration test",
    )
    assert change.changed is True
    after_change = service.snapshot()
    assert after_change.interval_seconds == 30
    assert after_change.next_tick_at_us == before_change.next_tick_at_us
    assert after_change.next_tick_interval_seconds == 60

    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.lease_until_us = 1
        session.commit()

    replacement = service.acquire_lease("pg-replacement", lease_seconds=120)
    assert replacement is not None
    assert replacement.fencing_token == leader.fencing_token + 1
    with pytest.raises(GlobalClockLeaseLost):
        service.issue_due_ticks(leader.owner, leader.fencing_token)

    with sessions() as session:
        assert session.scalar(
            select(func.count()).select_from(SimulationClockTick)
        ) == 3
        history = session.scalars(select(SimulationClockChange)).all()
        assert len(history) == 1
        assert history[0].admin_user_id == admin_id
        assert history[0].old_interval_seconds == 60
        assert history[0].new_interval_seconds == 30

    # A second migration pass must preserve live clock state and history.
    before_restart = service.snapshot()
    db.ensure_schema(engine)
    after_restart = service.snapshot()
    assert after_restart == before_restart



def test_postgresql_expired_lease_rolls_back_tick_batch(
    postgres_clock_env, monkeypatch
):
    _engine, sessions, service = postgres_clock_env
    now_us = 1_000_000_000_000
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.epoch_at_us = 0
        clock.interval_seconds = 1
        clock.next_tick_at_us = now_us - 2_000_000
        clock.next_tick_interval_seconds = 1
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(delete(SimulationClockTick))
        session.commit()

    reads = iter((now_us, now_us, now_us + 1_000_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )
    lease = service.acquire_lease("pg-expiring-leader", lease_seconds=1)
    assert lease is not None
    assert lease.lease_until_us == now_us + 1_000_000

    with pytest.raises(GlobalClockLeaseLost):
        service.issue_due_ticks("pg-expiring-leader", lease.fencing_token)

    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 0
        assert clock.next_tick_at_us == now_us - 2_000_000
        assert session.scalar(
            select(func.count()).select_from(SimulationClockTick)
        ) == 0
