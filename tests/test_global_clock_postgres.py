"""PostgreSQL integration coverage for F7-G.1.

The CI PostgreSQL service is an ephemeral database dedicated to this job.
These tests exercise real PostgreSQL DDL, advisory-lock schema startup,
row-lock lease arbitration, durable tick issuance, cadence changes, and
fencing across independent SQLAlchemy sessions.
"""
from __future__ import annotations

import asyncio
import multiprocessing
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock, Thread
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import DBAPIError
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
    GlobalClockTimeRegression,
)
from worldsim.server.global_clock_coordinator import (
    CoordinatorConfig,
    CoordinatorState,
    GlobalClockCoordinator,
)


def _postgres_process_acquire(database_url, owner, barrier, results):
    """Acquire through a fresh engine in an independent OS process."""
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        sessions = sessionmaker(bind=engine)
        service = GlobalClockService(sessions)
        barrier.wait(timeout=20)
        lease = service.acquire_lease(owner, lease_seconds=120)
        results.put((owner, lease.fencing_token if lease else None, None))
    except BaseException as exc:
        results.put((owner, None, repr(exc)))
        raise
    finally:
        engine.dispose()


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
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks, simulation_clock_changes"))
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



def test_postgresql_clock_history_rejects_update_and_delete(postgres_clock_env):
    _engine, sessions, _service = postgres_clock_env
    with sessions() as session:
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks, simulation_clock_changes"))
        admin = UserRow(
            username=f"clock-history-{uuid4()}",
            pw_hash="test-only",
            created_at="2026-11-29T00:00:00Z",
            is_admin=1,
        )
        session.add(admin)
        session.flush()
        session.add(SimulationClockTick(
            sequence=1,
            scheduled_at_us=1_000_000,
            issued_at_us=1_100_000,
            schedule_interval_seconds=60,
        ))
        session.add(SimulationClockChange(
            admin_user_id=admin.id,
            requested_at_us=1_100_000,
            old_interval_seconds=60,
            new_interval_seconds=30,
            effective_after_sequence=1,
            effective_at_us=2_000_000,
            reason="test append-only",
        ))
        session.commit()

    statements = (
        "UPDATE simulation_clock_ticks SET issued_at_us = 7 WHERE sequence = 1",
        "DELETE FROM simulation_clock_ticks WHERE sequence = 1",
        "UPDATE simulation_clock_changes SET reason = 'tampered' WHERE reason = 'test append-only'",
        "DELETE FROM simulation_clock_changes WHERE reason = 'test append-only'",
    )
    for statement in statements:
        with sessions() as session:
            with pytest.raises(Exception, match="append-only"):
                session.execute(text(statement))
                session.commit()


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
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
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



def test_postgresql_legacy_world_rows_survive_additive_migration(
    postgres_clock_env,
):
    engine, _sessions, _service = postgres_clock_env
    schema = f"f7g1_migration_{uuid4().hex}"
    with engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

    migration_engine = create_engine(
        engine.url,
        connect_args={"options": f"-csearch_path={schema}"},
    )
    try:
        with migration_engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE users ("
                "id INTEGER PRIMARY KEY, username VARCHAR UNIQUE, "
                "pw_hash VARCHAR, created_at VARCHAR)"
            )
            connection.exec_driver_sql(
                "CREATE TABLE worlds ("
                "id INTEGER PRIMARY KEY, seed INTEGER, width INTEGER, height INTEGER, "
                "months_simulated INTEGER, land_pct FLOAT, state_json TEXT, "
                "created_at VARCHAR, name VARCHAR, mode VARCHAR, "
                "season_years INTEGER, season_over INTEGER, enabled_races_json VARCHAR)"
            )
            connection.exec_driver_sql(
                "INSERT INTO users (id, username, pw_hash, created_at) "
                "VALUES (71, 'pg-legacy-owner', 'hash', '2024-01-01')"
            )
            connection.exec_driver_sql(
                "INSERT INTO worlds (id, seed, width, height, months_simulated, "
                "land_pct, state_json, created_at, name, mode, season_years, "
                "season_over, enabled_races_json) VALUES "
                "(91, 456, 50, 35, 1200, 0.38, '{}', '2024-01-02', "
                "'Postgres legacy world', 'single', 300, 0, '')"
            )

        db.ensure_schema(migration_engine)
        with migration_engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT id, seed, name, status, visibility, deleted_at, "
                    "next_operation_sequence, owner_user_id "
                    "FROM worlds WHERE id = 91"
                )
            ).mappings().one()
            assert row["id"] == 91
            assert row["seed"] == 456
            assert row["name"] == "Postgres legacy world"
            assert row["status"] == "legacy"
            assert row["visibility"] == "public"
            assert row["deleted_at"] is None
            assert row["next_operation_sequence"] == 1
            assert row["owner_user_id"] is None
            assert connection.scalar(
                text("SELECT COUNT(*) FROM simulation_clock")
            ) == 1
    finally:
        migration_engine.dispose()
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')


def test_postgresql_lease_acquire_and_renewal_revalidate_commit_time(
    postgres_clock_env, monkeypatch
):
    _engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.commit()

    acquisition_times = iter((5_000_000, 7_000_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(acquisition_times)
    )
    lease = service.acquire_lease("pg-slow-acquirer", lease_seconds=10)
    assert lease is not None
    assert lease.lease_until_us == 17_000_000

    renewal_times = iter((16_000_000, 17_000_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(renewal_times)
    )
    with pytest.raises(GlobalClockLeaseLost, match="expired before renewal"):
        service.renew_lease(
            "pg-slow-acquirer", lease.fencing_token, lease_seconds=10
        )

    snapshot = service.snapshot()
    assert snapshot.lease_owner == "pg-slow-acquirer"
    assert snapshot.fencing_token == lease.fencing_token
    assert snapshot.lease_until_us == 17_000_000


def test_postgresql_clock_backward_forward_jumps_preserve_boundaries(
    postgres_clock_env, monkeypatch
):
    _engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.epoch_at_us = 0
        clock.interval_seconds = 10
        clock.next_tick_at_us = 10_000_000
        clock.next_tick_interval_seconds = 10
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: 5_000_000
    )
    lease = service.acquire_lease("pg-clock-jump", lease_seconds=100)
    assert lease is not None

    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: 4_000_000
    )
    assert service.issue_due_ticks("pg-clock-jump", lease.fencing_token) == []
    assert service.snapshot().next_tick_at_us == 10_000_000

    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: 35_000_000
    )
    issued = service.issue_due_ticks("pg-clock-jump", lease.fencing_token)
    assert [tick.sequence for tick in issued] == [1, 2, 3]
    assert [tick.scheduled_at_us for tick in issued] == [
        10_000_000, 20_000_000, 30_000_000
    ]
    assert service.snapshot().next_tick_at_us == 40_000_000


def test_postgresql_service_restart_reacquires_and_drains_durable_backlog(
    postgres_clock_env, monkeypatch
):
    engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.epoch_at_us = 0
        clock.interval_seconds = 1
        clock.next_tick_at_us = 1_000_000
        clock.next_tick_interval_seconds = 1
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: 1_500_000
    )
    first_lease = service.acquire_lease("pg-before-restart", lease_seconds=1)
    assert first_lease is not None
    first_batch = service.issue_due_ticks(
        first_lease.owner, first_lease.fencing_token, batch_size=1
    )
    assert [tick.sequence for tick in first_batch] == [1]

    # Simulate a new application process: schema startup is idempotent and a
    # fresh service object must recover from the persisted cursor and lease.
    db.ensure_schema(engine)
    restarted_service = GlobalClockService(sessions)
    monkeypatch.setattr(
        restarted_service, "_database_now_us", lambda _session: 3_500_000
    )
    second_lease = restarted_service.acquire_lease(
        "pg-after-restart", lease_seconds=10
    )
    assert second_lease is not None
    assert second_lease.fencing_token == first_lease.fencing_token + 1

    remaining = restarted_service.issue_due_ticks(
        second_lease.owner, second_lease.fencing_token
    )
    assert [tick.sequence for tick in remaining] == [2, 3]
    assert [tick.scheduled_at_us for tick in remaining] == [
        2_000_000, 3_000_000
    ]
    snapshot = restarted_service.snapshot()
    assert snapshot.last_issued_sequence == 3
    assert snapshot.next_tick_at_us == 4_000_000
    with sessions() as session:
        rows = session.scalars(
            select(SimulationClockTick).order_by(SimulationClockTick.sequence)
        ).all()
        assert [row.sequence for row in rows] == [1, 2, 3]


def test_postgresql_rejects_clock_regression_inside_lease_and_tick_transactions(
    postgres_clock_env, monkeypatch
):
    _engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.epoch_at_us = 0
        clock.interval_seconds = 1
        clock.next_tick_at_us = 1_000_000
        clock.next_tick_interval_seconds = 1
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: 3_500_000
    )
    lease = service.acquire_lease("pg-regressing-clock", lease_seconds=10)
    assert lease is not None

    issue_reads = iter((3_500_000, 1_500_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(issue_reads)
    )
    with pytest.raises(GlobalClockTimeRegression):
        service.issue_due_ticks("pg-regressing-clock", lease.fencing_token)

    renewal_reads = iter((2_000_000, 1_500_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(renewal_reads)
    )
    with pytest.raises(GlobalClockTimeRegression):
        service.renew_lease(
            "pg-regressing-clock", lease.fencing_token, lease_seconds=10
        )

    snapshot = service.snapshot()
    assert snapshot.last_issued_sequence == 0
    assert snapshot.next_tick_at_us == 1_000_000
    assert snapshot.lease_until_us == lease.lease_until_us
    with sessions() as session:
        assert session.scalars(select(SimulationClockTick)).all() == []


def test_postgresql_release_expired_matching_lease_is_inert_after_takeover(
    postgres_clock_env, monkeypatch
):
    _engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.commit()

    now_us = 10_000_000
    monkeypatch.setattr(service, "_database_now_us", lambda _session: now_us)
    expired = service.acquire_lease("pg-expired-but-current", lease_seconds=5)
    assert expired is not None

    # Matching expired owner/token may clear its row before a successor takes
    # over. The successor receives a higher fence; the old pair is then inert.
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: expired.lease_until_us
    )
    assert service.release_lease("pg-expired-but-current", expired.fencing_token) is True

    replacement = service.acquire_lease("pg-replacement-after-release", lease_seconds=5)
    assert replacement is not None
    assert replacement.fencing_token == expired.fencing_token + 1
    assert service.release_lease("pg-expired-but-current", expired.fencing_token) is False
    snapshot = service.snapshot()
    assert snapshot.lease_owner == "pg-replacement-after-release"
    assert snapshot.fencing_token == replacement.fencing_token


def test_postgresql_independent_processes_contend_for_one_durable_lease(
    postgres_clock_env,
):
    """Separate OS processes must still elect exactly one lease owner."""
    engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.commit()

    context = multiprocessing.get_context("spawn")
    contenders = 4
    barrier = context.Barrier(contenders)
    results = context.Queue()
    database_url = engine.url.render_as_string(hide_password=False)
    processes = [
        context.Process(
            target=_postgres_process_acquire,
            args=(database_url, f"pg-process-{index}", barrier, results),
        )
        for index in range(contenders)
    ]
    for process in processes:
        process.start()

    observed = []
    try:
        for _ in range(contenders):
            observed.append(results.get(timeout=40))
    finally:
        for process in processes:
            process.join(timeout=10)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)

    assert all(process.exitcode == 0 for process in processes)
    assert all(error is None for _owner, _token, error in observed), observed
    winners = [(owner, token) for owner, token, _error in observed if token is not None]
    assert len(winners) == 1, observed
    winner_owner, winner_token = winners[0]
    snapshot = service.snapshot()
    assert snapshot.lease_owner == winner_owner
    assert snapshot.fencing_token == winner_token == 1




def test_postgresql_deferred_constraint_failure_at_commit_rolls_back_tick_batch(
    postgres_clock_env,
):
    """A real PostgreSQL COMMIT-time error must roll back ticks and cursor."""
    _engine, sessions, service = postgres_clock_env
    trigger_name = f"f7g1_fail_commit_{uuid4().hex}"
    function_name = f"f7g1_fail_commit_fn_{uuid4().hex}"
    with sessions() as session:
        now_us = service._database_now_us(session)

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
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    lease = service.acquire_lease(str(uuid4()), lease_seconds=60)
    assert lease is not None

    try:
        with sessions() as session:
            session.execute(text(
                f"CREATE FUNCTION {function_name}() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN "
                "RAISE EXCEPTION 'injected deferred commit failure'; "
                "END; $$"
            ))
            session.execute(text(
                f"CREATE CONSTRAINT TRIGGER {trigger_name} "
                "AFTER INSERT ON simulation_clock_ticks "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
                f"EXECUTE FUNCTION {function_name}()"
            ))
            session.commit()

        with pytest.raises(Exception, match="injected deferred commit failure"):
            service.issue_due_ticks(lease.owner, lease.fencing_token)

        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.last_issued_sequence == 0
            assert clock.next_tick_at_us == now_us - 2_000_000
            assert session.scalar(
                select(func.count()).select_from(SimulationClockTick)
            ) == 0
    finally:
        with sessions() as session:
            session.execute(text(
                f"DROP TRIGGER IF EXISTS {trigger_name} ON simulation_clock_ticks"
            ))
            session.execute(text(f"DROP FUNCTION IF EXISTS {function_name}()"))
            session.commit()



def test_postgresql_commit_ack_loss_retry_does_not_duplicate_tick(
    postgres_clock_env
):
    """A committed batch with a lost client acknowledgement remains idempotent."""
    from sqlalchemy.orm import Session

    _engine, sessions, service = postgres_clock_env
    with sessions() as session:
        now_us = service._database_now_us(session)
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.epoch_at_us = 0
        clock.interval_seconds = 60
        clock.next_tick_at_us = now_us - 1_000_000
        clock.next_tick_interval_seconds = 60
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    owner = str(uuid4())
    lease = service.acquire_lease(owner, lease_seconds=120)
    assert lease is not None

    def mark_tick_flush(session, _flush_context, _instances):
        if any(isinstance(row, SimulationClockTick) for row in session.new):
            session.info["f7g1_tick_commit_ack_loss"] = True

    def lose_ack_after_commit(session):
        if session.info.pop("f7g1_tick_commit_ack_loss", False):
            # after_commit runs only after PostgreSQL has durably committed.
            # Raising here models the caller losing the successful ACK.
            raise RuntimeError("simulated lost COMMIT acknowledgement")

    event.listen(Session, "before_flush", mark_tick_flush)
    event.listen(Session, "after_commit", lose_ack_after_commit)
    try:
        with pytest.raises(RuntimeError, match="lost COMMIT acknowledgement"):
            service.issue_due_ticks(owner, lease.fencing_token, batch_size=1)
    finally:
        event.remove(Session, "before_flush", mark_tick_flush)
        event.remove(Session, "after_commit", lose_ack_after_commit)

    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 1
        assert clock.next_tick_at_us > now_us
        rows = session.scalars(
            select(SimulationClockTick).order_by(SimulationClockTick.sequence)
        ).all()
        assert [row.sequence for row in rows] == [1]

    # Retrying after an ambiguous client result must observe the durable cursor
    # and must not insert the already committed sequence a second time.
    retry = service.issue_due_ticks(owner, lease.fencing_token, batch_size=1)
    assert retry == []
    with sessions() as session:
        assert session.scalar(
            select(func.count()).select_from(SimulationClockTick)
        ) == 1
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 1



class _CommitAckDroppingProxy:
    """One-connection TCP proxy that drops the server response to COMMIT."""

    def __init__(self, upstream_host: str, upstream_port: int):
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.commit_forwarded = Event()
        self.ack_dropped = Event()
        self.error: BaseException | None = None
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self.port = int(self._listener.getsockname()[1])
        self._thread = Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, _exc_type, _exc, _traceback):
        try:
            self._listener.close()
        except OSError:
            pass
        self._thread.join(timeout=5)

    def _serve(self):
        client = upstream = None
        gate = Lock()
        try:
            self._listener.settimeout(10)
            client, _address = self._listener.accept()
            upstream = socket.create_connection(
                (self.upstream_host, self.upstream_port), timeout=10
            )
            client.settimeout(10)
            upstream.settimeout(10)

            def client_to_server():
                scan_tail = b""
                while True:
                    payload = client.recv(65536)
                    if not payload:
                        return
                    scan = (scan_tail + payload).upper()
                    # Serialize the flag with server->client forwarding. Once
                    # COMMIT has been forwarded, no response byte can escape
                    # before the drop flag becomes visible to the other thread.
                    with gate:
                        upstream.sendall(payload)
                        if b"COMMIT" in scan:
                            self.commit_forwarded.set()
                    scan_tail = scan[-16:]

            def server_to_client():
                while True:
                    payload = upstream.recv(65536)
                    if not payload:
                        return
                    with gate:
                        if self.commit_forwarded.is_set():
                            self.ack_dropped.set()
                            return
                        client.sendall(payload)

            sender = Thread(target=client_to_server, daemon=True)
            receiver = Thread(target=server_to_client, daemon=True)
            sender.start()
            receiver.start()
            receiver.join(timeout=15)
            if receiver.is_alive():
                raise TimeoutError("PostgreSQL did not respond after proxied COMMIT")
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                upstream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sender.join(timeout=2)
        except BaseException as exc:
            self.error = exc
            self.ack_dropped.set()
        finally:
            for connection in (client, upstream):
                if connection is not None:
                    try:
                        connection.close()
                    except OSError:
                        pass


def test_postgresql_real_tcp_commit_ack_loss_retry_does_not_duplicate_tick(
    postgres_clock_env,
):
    """Drop the actual PostgreSQL COMMIT response after forwarding COMMIT."""
    engine, sessions, service = postgres_clock_env
    with sessions() as session:
        now_us = service._database_now_us(session)
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.epoch_at_us = 0
        clock.interval_seconds = 60
        clock.next_tick_at_us = now_us - 1_000_000
        clock.next_tick_interval_seconds = 60
        clock.last_issued_sequence = 0
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    owner = str(uuid4())
    lease = service.acquire_lease(owner, lease_seconds=120)
    assert lease is not None

    with _CommitAckDroppingProxy(engine.url.host or "127.0.0.1", engine.url.port or 5432) as proxy:
        proxied_engine = create_engine(
            engine.url.set(host="127.0.0.1", port=proxy.port),
            connect_args={"sslmode": "disable"},
            pool_pre_ping=False,
        )
        try:
            proxied_sessions = sessionmaker(bind=proxied_engine)
            proxied_service = GlobalClockService(proxied_sessions)
            with pytest.raises(DBAPIError):
                proxied_service.issue_due_ticks(
                    owner, lease.fencing_token, batch_size=1
                )
            assert proxy.commit_forwarded.is_set(), (
                "the proxy did not observe and forward PostgreSQL COMMIT"
            )
            assert proxy.ack_dropped.is_set(), (
                f"the proxy did not drop the COMMIT response: {proxy.error!r}"
            )
            assert proxy.error is None, repr(proxy.error)
        finally:
            proxied_engine.dispose()

    # The server's COMMIT response was dropped only after PostgreSQL had
    # processed it. A fresh connection must see both durable writes.
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 1
        rows = session.scalars(
            select(SimulationClockTick).order_by(SimulationClockTick.sequence)
        ).all()
        assert [row.sequence for row in rows] == [1]

    # Retrying with the original owner/token observes the advanced cursor and
    # cannot publish a duplicate sequence.
    assert service.issue_due_ticks(
        owner, lease.fencing_token, batch_size=1
    ) == []
    with sessions() as session:
        assert session.scalar(
            select(func.count()).select_from(SimulationClockTick)
        ) == 1
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 1



class _PartitionableClockService:
    """Inject a coordinator-to-PostgreSQL connectivity outage at the DB boundary."""

    def __init__(self, service):
        self.service = service
        self.partitioned = False
        self.partition_seen = Event()

    def _call(self, method, *args, **kwargs):
        if self.partitioned:
            self.partition_seen.set()
            raise ConnectionError("simulated PostgreSQL network partition")
        return getattr(self.service, method)(*args, **kwargs)

    def acquire_lease(self, *args, **kwargs):
        return self._call("acquire_lease", *args, **kwargs)

    def renew_lease(self, *args, **kwargs):
        return self._call("renew_lease", *args, **kwargs)

    def issue_due_ticks(self, *args, **kwargs):
        return self._call("issue_due_ticks", *args, **kwargs)

    def release_lease(self, *args, **kwargs):
        return self._call("release_lease", *args, **kwargs)


def test_postgresql_coordinator_partition_recovery_cannot_resume_stale_leadership(
    postgres_clock_env, monkeypatch
):
    """A partitioned coordinator must rejoin as follower after another leader takes over."""
    _engine, sessions, service = postgres_clock_env
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        clock.lease_owner = None
        clock.lease_until_us = None
        clock.fencing_token = 0
        session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
        session.commit()

    database_now = [10_000_000]
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: database_now[0]
    )
    partitionable = _PartitionableClockService(service)
    coordinator = GlobalClockCoordinator(
        partitionable,
        config=CoordinatorConfig(
            lease_seconds=2,
            renew_interval_seconds=0.05,
            follower_poll_seconds=0.01,
            idle_poll_seconds=0.01,
            batch_size=1,
        ),
    )

    async def scenario():
        task = asyncio.create_task(coordinator.run())
        successor = None
        try:
            async def wait_for_state(expected):
                async def poll():
                    while coordinator.state is not expected:
                        await asyncio.sleep(0.005)
                await asyncio.wait_for(poll(), timeout=3)

            await wait_for_state(CoordinatorState.LEADER)
            original = service.snapshot()
            original_owner = original.lease_owner
            original_token = original.fencing_token
            assert original_owner is not None
            assert original_token == 1

            # Simulate a PostgreSQL path outage and let the durable lease expire.
            partitionable.partitioned = True
            database_now[0] += 3_000_000
            await asyncio.wait_for(
                asyncio.to_thread(partitionable.partition_seen.wait, 3),
                timeout=4,
            )
            await wait_for_state(CoordinatorState.FOLLOWER)

            # A second host/process reaches PostgreSQL and takes the expired lease.
            successor = service.acquire_lease(
                "pg-partition-successor", lease_seconds=5
            )
            assert successor is not None
            assert successor.fencing_token == original_token + 1

            # The old coordinator reconnects, but must observe the successor.
            partitionable.partitioned = False
            await asyncio.sleep(0.08)
            snapshot = service.snapshot()
            assert snapshot.lease_owner == successor.owner
            assert snapshot.fencing_token == successor.fencing_token
            assert coordinator.state is CoordinatorState.FOLLOWER
            with pytest.raises(GlobalClockLeaseLost):
                service.issue_due_ticks(original_owner, original_token, batch_size=1)
        finally:
            coordinator.request_stop()
            await asyncio.wait_for(task, timeout=5)
            if successor is not None:
                service.release_lease(successor.owner, successor.fencing_token)

    asyncio.run(scenario())
