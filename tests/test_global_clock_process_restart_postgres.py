"""Real OS-process restart coverage for the durable PostgreSQL global clock."""
from __future__ import annotations

import multiprocessing
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

import worldsim.server.db as db
from worldsim.server.db import SimulationClock, SimulationClockTick
from worldsim.server.global_clock import GlobalClockService


def _issue_then_crash(database_url: str, result_connection) -> None:
    """Commit one due boundary, then exit without Python cleanup."""
    engine = create_engine(database_url, pool_pre_ping=True)
    service = GlobalClockService(sessionmaker(bind=engine))
    try:
        lease = service.acquire_lease("process-before-crash", lease_seconds=3600)
        if lease is None:
            result_connection.send("lease-not-acquired")
            os._exit(2)
        ticks = service.issue_due_ticks(lease.owner, lease.fencing_token, batch_size=1)
        result_connection.send((lease.fencing_token, [tick.sequence for tick in ticks]))
        # Deliberately bypass finally blocks, engine disposal, and graceful shutdown.
        os._exit(0)
    except BaseException as exc:
        result_connection.send(repr(exc))
        os._exit(3)


def test_postgresql_real_process_crash_and_restart_preserve_committed_backlog():
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True)
    try:
        db.ensure_schema(engine)
        sessions = sessionmaker(bind=engine)
        with sessions() as session:
            now_us = int(session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            clock.epoch_at_us = 0
            clock.interval_seconds = 60
            # Exactly one boundary is due for the crashing worker. The next
            # boundary is advanced into the overdue window after the crash,
            # modelling downtime without relying on CI execution speed.
            clock.next_tick_at_us = now_us - 1_000_000
            clock.next_tick_interval_seconds = 60
            clock.last_issued_sequence = 0
            clock.lease_owner = None
            clock.lease_until_us = None
            clock.fencing_token = 0
            session.execute(text("TRUNCATE TABLE simulation_clock_ticks"))
            session.commit()

        context = multiprocessing.get_context("spawn")
        receive_result, send_result = context.Pipe(duplex=False)
        process = context.Process(
            target=_issue_then_crash,
            args=(engine.url.render_as_string(hide_password=False), send_result),
        )
        process.start()
        send_result.close()
        process.join(timeout=30)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
            pytest.fail("crashing clock process did not terminate")
        assert process.exitcode == 0
        assert receive_result.poll(5), "crashing process did not report its committed result"
        crashed_result = receive_result.recv()
        receive_result.close()
        assert crashed_result == (1, [1]), crashed_result

        # Verify the first process's committed tick survived its abrupt exit.
        with sessions() as session:
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert [row.sequence for row in rows] == [1]
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            # Model downtime deterministically: expire the old lease and make
            # the next scheduled boundary due using PostgreSQL's current time.
            now_after_crash_us = int(session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
            clock.lease_until_us = 1
            clock.next_tick_at_us = now_after_crash_us - 1
            session.commit()

        restarted = GlobalClockService(sessions)
        lease = restarted.acquire_lease("process-after-restart", lease_seconds=60)
        assert lease is not None
        assert lease.fencing_token == 2
        remaining = restarted.issue_due_ticks(
            lease.owner, lease.fencing_token, batch_size=10
        )
        assert [tick.sequence for tick in remaining] == [2]
        snapshot = restarted.snapshot()
        assert snapshot.last_issued_sequence == 2
        with sessions() as session:
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert [row.sequence for row in rows] == [1, 2]
    finally:
        engine.dispose()


def _flush_then_crash_before_commit(
    database_url: str, owner: str, fencing_token: int, result_connection
) -> None:
    """Flush a tick and cursor update, then die before SQL COMMIT."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    engine = create_engine(database_url, pool_pre_ping=True)
    service = GlobalClockService(sessionmaker(bind=engine))

    def crash_after_flush(session, _flush_context):
        if any(isinstance(row, SimulationClockTick) for row in session.new):
            result_connection.send("tick-flushed-before-commit")
            # Simulate abrupt process death after SQL statements reached
            # PostgreSQL but before the transaction's COMMIT is issued.
            os._exit(0)

    event.listen(Session, "after_flush", crash_after_flush)
    try:
        service.issue_due_ticks(owner, fencing_token, batch_size=1)
    except BaseException as exc:
        result_connection.send(repr(exc))
        os._exit(3)


def test_postgresql_process_crash_after_flush_before_commit_rolls_back():
    """Uncommitted tick rows and cursor changes must vanish after worker death."""
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True)
    try:
        db.ensure_schema(engine)
        sessions = sessionmaker(bind=engine)
        with sessions() as session:
            now_us = int(session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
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

        service = GlobalClockService(sessions)
        lease = service.acquire_lease("crash-before-commit", lease_seconds=3600)
        assert lease is not None

        context = multiprocessing.get_context("spawn")
        receive_result, send_result = context.Pipe(duplex=False)
        process = context.Process(
            target=_flush_then_crash_before_commit,
            args=(
                engine.url.render_as_string(hide_password=False),
                lease.owner,
                lease.fencing_token,
                send_result,
            ),
        )
        process.start()
        send_result.close()
        process.join(timeout=30)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
            pytest.fail("pre-commit crash process did not terminate")
        assert process.exitcode == 0
        assert receive_result.poll(5), "worker did not confirm that tick SQL was flushed"
        assert receive_result.recv() == "tick-flushed-before-commit"
        receive_result.close()

        # PostgreSQL must roll back both the flushed INSERT and singleton
        # cursor UPDATE when the process/socket disappears before COMMIT.
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.last_issued_sequence == 0
            assert clock.next_tick_at_us == now_us - 1_000_000
            assert session.scalar(
                select(func.count()).select_from(SimulationClockTick)
            ) == 0
            clock.lease_until_us = 1
            session.commit()

        replacement = service.acquire_lease("after-pre-commit-crash", lease_seconds=60)
        assert replacement is not None
        assert replacement.fencing_token == lease.fencing_token + 1
        issued = service.issue_due_ticks(
            replacement.owner, replacement.fencing_token, batch_size=1
        )
        assert [tick.sequence for tick in issued] == [1]
        assert service.snapshot().last_issued_sequence == 1
    finally:
        engine.dispose()
