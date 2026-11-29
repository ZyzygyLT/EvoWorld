"""Real OS-process restart coverage for the durable PostgreSQL global clock."""
from __future__ import annotations

import multiprocessing
import os
import subprocess
import select as socket_select
import socket
import socketserver
import threading

from sqlalchemy.engine import make_url
import sys
import time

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



def _wait_for_tick_sequence(sessions, sequence: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with sessions() as session:
            current = session.scalar(
                select(func.count()).select_from(SimulationClockTick)
                .where(SimulationClockTick.sequence >= sequence)
            )
        if current:
            return True
        time.sleep(0.05)
    return False


def test_postgresql_real_coordinator_process_crash_and_fresh_daemon_restart():
    """Exercise the installed daemon entrypoint across an abrupt OS-process death."""
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True)
    first = second = None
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

        child_env = os.environ.copy()
        child_env["WORLDSIM_DB"] = engine.url.render_as_string(hide_password=False)
        child_env["WORLDSIM_CLOCK_LEASE_SECONDS"] = "2"
        child_env["WORLDSIM_CLOCK_RENEW_SECONDS"] = "0.4"
        child_env["WORLDSIM_CLOCK_FOLLOWER_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_IDLE_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_BATCH_SIZE"] = "1"

        first = subprocess.Popen(
            [sys.executable, "-m", "worldsim.server.global_clock_coordinator"],
            env=child_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert _wait_for_tick_sequence(sessions, 1), (
            "first daemon did not issue the first durable tick"
        )
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            first_owner = clock.lease_owner
            first_token = clock.fencing_token
            assert first_owner
            assert first_token == 1

        # SIGKILL bypasses the daemon's graceful release path. The durable
        # lease must expire before a fresh OS process can become leader.
        first.kill()
        first.wait(timeout=10)
        with sessions() as session:
            now_us = int(session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.lease_until_us is not None
            remaining_us = max(0, clock.lease_until_us - now_us)

        if remaining_us:
            time.sleep(remaining_us / 1_000_000 + 0.1)

        # Simulate that one more scheduled boundary elapsed while the daemon
        # was down. Keep the expired owner/token intact to exercise real
        # fencing-token takeover by the restarted process.
        with sessions() as session:
            now_us = int(session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.lease_owner == first_owner
            assert clock.fencing_token == first_token
            clock.next_tick_at_us = now_us - 1
            session.commit()

        second = subprocess.Popen(
            [sys.executable, "-m", "worldsim.server.global_clock_coordinator"],
            env=child_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert _wait_for_tick_sequence(sessions, 2), (
            "restarted daemon did not issue the next durable tick"
        )
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert clock is not None
            assert [row.sequence for row in rows] == [1, 2]
            assert clock.last_issued_sequence == 2
            assert clock.fencing_token == first_token + 1
            assert clock.lease_owner
            assert clock.lease_owner != first_owner
    finally:
        for process in (first, second):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=10)
        engine.dispose()



def test_postgresql_coordinator_sigterm_releases_lease_cleanly():
    """A supervisor SIGTERM must stop the daemon and release its lease."""
    import signal

    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True)
    process = None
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

        child_env = os.environ.copy()
        child_env["WORLDSIM_DB"] = engine.url.render_as_string(hide_password=False)
        child_env["WORLDSIM_CLOCK_LEASE_SECONDS"] = "30"
        child_env["WORLDSIM_CLOCK_RENEW_SECONDS"] = "8"
        child_env["WORLDSIM_CLOCK_FOLLOWER_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_IDLE_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_BATCH_SIZE"] = "1"

        process = subprocess.Popen(
            [sys.executable, "-m", "worldsim.server.global_clock_coordinator"],
            env=child_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert _wait_for_tick_sequence(sessions, 1), (
            "daemon did not issue a tick before graceful shutdown"
        )
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.lease_owner
            owner = clock.lease_owner
            token = clock.fencing_token

        process.send_signal(signal.SIGTERM)
        process.wait(timeout=10)
        assert process.returncode == 0

        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.last_issued_sequence == 1
            assert clock.fencing_token == token
            assert clock.lease_owner is None
            assert clock.lease_until_us is None
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert [row.sequence for row in rows] == [1]
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        engine.dispose()


def test_postgresql_two_real_coordinators_elect_one_leader():
    """Two independent daemon processes must share one durable leadership slot."""
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    engine = create_engine(url, pool_pre_ping=True)
    first = second = None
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

        child_env = os.environ.copy()
        child_env["WORLDSIM_DB"] = engine.url.render_as_string(hide_password=False)
        child_env["WORLDSIM_CLOCK_LEASE_SECONDS"] = "3"
        child_env["WORLDSIM_CLOCK_RENEW_SECONDS"] = "0.5"
        child_env["WORLDSIM_CLOCK_FOLLOWER_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_IDLE_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_BATCH_SIZE"] = "1"

        command = [
            sys.executable, "-m", "worldsim.server.global_clock_coordinator"
        ]
        first = subprocess.Popen(
            command, env=child_env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        second = subprocess.Popen(
            command, env=child_env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        assert _wait_for_tick_sequence(sessions, 1), (
            "neither daemon issued the first due tick"
        )
        # Keep both processes alive across several follower polls and a lease
        # renewal. The singleton must retain one owner/token and one tick.
        time.sleep(1.0)
        assert first.poll() is None
        assert second.poll() is None
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert clock is not None
            assert clock.lease_owner
            assert clock.fencing_token == 1
            assert clock.last_issued_sequence == 1
            assert [row.sequence for row in rows] == [1]
    finally:
        for process in (first, second):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=10)
        engine.dispose()



class _PostgresTcpPartitionProxy:
    """A controllable TCP path to PostgreSQL for one isolated daemon."""

    def __init__(self, target_host: str, target_port: int):
        self._blocked = threading.Event()
        self._lock = threading.Lock()
        self._connections: set[socket.socket] = set()
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                client = self.request
                if proxy._blocked.is_set():
                    return
                try:
                    upstream = socket.create_connection(
                        (target_host, target_port), timeout=5
                    )
                except OSError:
                    return
                with proxy._lock:
                    proxy._connections.update((client, upstream))
                try:
                    client.setblocking(True)
                    upstream.setblocking(True)
                    while not proxy._blocked.is_set():
                        readable, _, _ = socket_select.select(
                            (client, upstream), (), (), 0.1
                        )
                        for source in readable:
                            payload = source.recv(65536)
                            if not payload:
                                return
                            destination = upstream if source is client else client
                            destination.sendall(payload)
                except (OSError, ValueError):
                    return
                finally:
                    with proxy._lock:
                        proxy._connections.discard(client)
                        proxy._connections.discard(upstream)
                    for connection in (client, upstream):
                        try:
                            connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        connection.close()

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="postgres-partition-proxy",
            daemon=True,
        )
        self._thread.start()

    def partition(self) -> None:
        self._blocked.set()
        with self._lock:
            connections = tuple(self._connections)
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass

    def heal(self) -> None:
        self._blocked.clear()

    def close(self) -> None:
        self.partition()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def test_postgresql_real_network_partition_fences_old_coordinator():
    """A partitioned leader loses its lease; a successor fences it after healing."""
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    database_url = make_url(url)
    engine = create_engine(url, pool_pre_ping=True)
    proxy = None
    first = second = None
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

        proxy = _PostgresTcpPartitionProxy(
            database_url.host or "127.0.0.1",
            database_url.port or 5432,
        )
        isolated_url = database_url.set(
            host="127.0.0.1", port=proxy.port
        ).render_as_string(hide_password=False)

        child_env = os.environ.copy()
        child_env["WORLDSIM_CLOCK_LEASE_SECONDS"] = "2"
        child_env["WORLDSIM_CLOCK_RENEW_SECONDS"] = "0.3"
        child_env["WORLDSIM_CLOCK_FOLLOWER_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_IDLE_POLL_SECONDS"] = "0.05"
        child_env["WORLDSIM_CLOCK_BATCH_SIZE"] = "1"

        isolated_env = child_env.copy()
        isolated_env["WORLDSIM_DB"] = isolated_url
        first = subprocess.Popen(
            [sys.executable, "-m", "worldsim.server.global_clock_coordinator"],
            env=isolated_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert _wait_for_tick_sequence(sessions, 1), (
            "isolated coordinator did not issue its first durable tick"
        )
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            first_owner = clock.lease_owner
            first_token = clock.fencing_token
            assert first_owner
            assert first_token == 1

        # Cut the actual TCP path used by the first daemon. Its process remains
        # alive, but all established DB sockets are severed and new ones denied.
        proxy.partition()

        # Let a real scheduled boundary become due while the first daemon is
        # unable to renew or issue. This is a controlled clock-row fixture,
        # not a simulated network error.
        with sessions() as session:
            now_us = int(session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            )))
            clock = session.get(SimulationClock, 1)
            assert clock is not None
            assert clock.lease_owner == first_owner
            assert clock.fencing_token == first_token
            clock.next_tick_at_us = now_us - 1
            session.commit()

        direct_env = child_env.copy()
        direct_env["WORLDSIM_DB"] = url
        second = subprocess.Popen(
            [sys.executable, "-m", "worldsim.server.global_clock_coordinator"],
            env=direct_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert _wait_for_tick_sequence(sessions, 2, timeout=15), (
            "successor did not take over and issue the due tick after lease expiry"
        )
        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert clock is not None
            assert [row.sequence for row in rows] == [1, 2]
            assert clock.last_issued_sequence == 2
            assert clock.fencing_token == first_token + 1
            successor_owner = clock.lease_owner
            assert successor_owner
            assert successor_owner != first_owner

        # Heal the path while the old process is still alive. Its old authority
        # must not be usable, even if it reconnects and retries an old write.
        proxy.heal()
        stale_service = GlobalClockService(sessions)
        from worldsim.server.global_clock import GlobalClockLeaseLost

        with pytest.raises(GlobalClockLeaseLost):
            stale_service.issue_due_ticks(
                first_owner, first_token, batch_size=1
            )

        with sessions() as session:
            clock = session.get(SimulationClock, 1)
            rows = session.scalars(
                select(SimulationClockTick).order_by(SimulationClockTick.sequence)
            ).all()
            assert clock is not None
            assert clock.lease_owner == successor_owner
            assert clock.fencing_token == first_token + 1
            assert [row.sequence for row in rows] == [1, 2]
        assert first.poll() is None, "partitioned coordinator exited instead of surviving"
    finally:
        for process in (first, second):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=10)
        if proxy is not None:
            proxy.close()
        engine.dispose()
