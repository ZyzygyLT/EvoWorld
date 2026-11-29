"""F7-G.1 durable global clock contract tests."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

import worldsim.server.db as db
from worldsim.server.global_clock import (
    GlobalClockBacklogPending,
    GlobalClockLeaseLost,
    GlobalClockNotAdministrator,
    GlobalClockService,
    GlobalClockTimeRegression,
)
from worldsim.server.db import (
    SimulationClock,
    SimulationClockChange,
    SimulationClockTick,
    UserRow,
)


@pytest.fixture
def clock_env(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'global-clock.db'}",
        connect_args={"check_same_thread": False},
    )
    db.ensure_schema(engine)
    sessions = sessionmaker(bind=engine)
    service = GlobalClockService(sessions)
    try:
        yield engine, sessions, service
    finally:
        engine.dispose()


def set_clock(sessions, **values):
    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        for key, value in values.items():
            setattr(clock, key, value)
        session.commit()


def add_admin(sessions, *, is_admin=True):
    with sessions() as session:
        row = UserRow(
            username=f"clock-admin-{int(is_admin)}",
            pw_hash="x",
            created_at="2026-11-28 00:00:00",
            is_admin=int(is_admin),
        )
        session.add(row)
        session.commit()
        return int(row.id)


def fake_database_time(monkeypatch, service, now_us):
    monkeypatch.setattr(service, "_database_now_us", lambda _session: now_us)


def test_schema_initializes_singleton_once_and_never_resets_it(clock_env):
    engine, sessions, service = clock_env
    first = service.snapshot()
    assert first.interval_seconds == 60
    assert first.next_tick_interval_seconds == 60
    assert first.last_issued_sequence == 0
    assert first.next_tick_at_us == first.epoch_at_us + 60_000_000

    set_clock(
        sessions,
        interval_seconds=45,
        next_tick_at_us=first.next_tick_at_us + 123,
        last_issued_sequence=9,
        fencing_token=7,
    )
    db.ensure_schema(engine)
    second = service.snapshot()
    assert second.interval_seconds == 45
    assert second.next_tick_at_us == first.next_tick_at_us + 123
    assert second.last_issued_sequence == 9
    assert second.fencing_token == 7

    with sessions() as session:
        assert session.scalar(select(SimulationClock.id)) == 1
        assert len(session.scalars(select(SimulationClock)).all()) == 1


def test_clock_history_rejects_update_and_delete_at_database_boundary(clock_env):
    _engine, sessions, _service = clock_env
    with sessions() as session:
        session.add(SimulationClockTick(
            sequence=1,
            scheduled_at_us=1_000_000,
            issued_at_us=1_100_000,
            schedule_interval_seconds=60,
        ))
        admin = UserRow(
            username="clock-history-admin",
            pw_hash="x",
            created_at="2026-11-29 00:00:00",
            is_admin=1,
        )
        session.add(admin)
        session.flush()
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

    with sessions() as session:
        with pytest.raises(Exception, match="append-only"):
            session.execute(text(
                "UPDATE simulation_clock_ticks SET issued_at_us = 7 WHERE sequence = 1"
            ))
            session.commit()
        session.rollback()
        with pytest.raises(Exception, match="append-only"):
            session.execute(text(
                "DELETE FROM simulation_clock_ticks WHERE sequence = 1"
            ))
            session.commit()
        session.rollback()
        with pytest.raises(Exception, match="append-only"):
            session.execute(text(
                "UPDATE simulation_clock_changes SET reason = 'tampered' WHERE reason = 'test append-only'"
            ))
            session.commit()
        session.rollback()
        with pytest.raises(Exception, match="append-only"):
            session.execute(text(
                "DELETE FROM simulation_clock_changes WHERE reason = 'test append-only'"
            ))
            session.commit()
        session.rollback()


def test_lease_exclusion_expiry_and_monotonic_fencing(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    now = 1_000_000_000
    fake_database_time(monkeypatch, service, now)

    first = service.acquire_lease("process-a", lease_seconds=10)
    assert first is not None
    assert first.fencing_token == 1
    assert first.lease_until_us == now + 10_000_000
    assert service.acquire_lease("process-b", lease_seconds=10) is None

    # Expiration is evaluated by database time; takeover increments fencing.
    fake_database_time(monkeypatch, service, first.lease_until_us)
    second = service.acquire_lease("process-b", lease_seconds=10)
    assert second is not None
    assert second.fencing_token == 2
    assert service.release_lease("process-a", first.fencing_token) is False

    with pytest.raises(GlobalClockLeaseLost):
        service.renew_lease("process-a", first.fencing_token, lease_seconds=10)


def test_same_live_owner_renews_without_changing_fence(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    fake_database_time(monkeypatch, service, 5_000_000_000)
    first = service.acquire_lease("stable-process", lease_seconds=10)
    assert first is not None
    renewed = service.acquire_lease("stable-process", lease_seconds=20)
    assert renewed is not None
    assert renewed.fencing_token == first.fencing_token
    assert renewed.lease_until_us == 5_000_000_000 + 20_000_000


def test_due_ticks_are_contiguous_bounded_and_keep_original_boundaries(
    clock_env, monkeypatch
):
    _engine, sessions, service = clock_env
    now = 121_000_000
    fake_database_time(monkeypatch, service, now)
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=60,
        next_tick_at_us=1_000_000,
        next_tick_interval_seconds=60,
        last_issued_sequence=0,
    )
    lease = service.acquire_lease("leader", lease_seconds=1000)
    assert lease is not None

    first_batch = service.issue_due_ticks(
        "leader", lease.fencing_token, batch_size=2
    )
    second_batch = service.issue_due_ticks(
        "leader", lease.fencing_token, batch_size=2
    )
    assert [tick.sequence for tick in first_batch] == [1, 2]
    assert [tick.sequence for tick in second_batch] == [3]
    assert [tick.scheduled_at_us for tick in first_batch + second_batch] == [
        1_000_000, 61_000_000, 121_000_000
    ]
    assert all(tick.schedule_interval_seconds == 60
               for tick in first_batch + second_batch)

    snapshot = service.snapshot()
    assert snapshot.last_issued_sequence == 3
    assert snapshot.next_tick_at_us == 181_000_000
    assert service.issue_due_ticks("leader", lease.fencing_token) == []

    with sessions() as session:
        rows = session.scalars(
            select(SimulationClockTick).order_by(SimulationClockTick.sequence)
        ).all()
        assert [row.sequence for row in rows] == [1, 2, 3]


def test_cadence_change_preserves_next_boundary_then_uses_new_interval(
    clock_env, monkeypatch
):
    _engine, sessions, service = clock_env
    now = 10_000_000_000
    next_boundary = now + 20_000_000
    fake_database_time(monkeypatch, service, now)
    admin_id = add_admin(sessions)
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=60,
        next_tick_at_us=next_boundary,
        next_tick_interval_seconds=60,
        last_issued_sequence=5,
    )

    change = service.change_interval(
        admin_user_id=admin_id,
        new_interval_seconds=30,
        reason="reduce processing delay",
    )
    assert change.changed is True
    assert change.old_interval_seconds == 60
    assert change.new_interval_seconds == 30
    assert change.effective_after_sequence == 6
    assert change.effective_at_us == next_boundary

    after_change = service.snapshot()
    assert after_change.interval_seconds == 30
    assert after_change.next_tick_at_us == next_boundary
    assert after_change.next_tick_interval_seconds == 60

    lease = service.acquire_lease("leader", lease_seconds=100)
    assert lease is not None
    fake_database_time(monkeypatch, service, next_boundary)
    tick = service.issue_due_ticks("leader", lease.fencing_token)
    assert len(tick) == 1
    assert tick[0].sequence == 6
    assert tick[0].scheduled_at_us == next_boundary
    assert tick[0].schedule_interval_seconds == 60

    after_tick = service.snapshot()
    assert after_tick.next_tick_at_us == next_boundary + 30_000_000
    assert after_tick.next_tick_interval_seconds == 30

    with sessions() as session:
        history = session.scalars(select(SimulationClockChange)).all()
        assert len(history) == 1
        assert history[0].admin_user_id == admin_id
        assert history[0].old_interval_seconds == 60
        assert history[0].new_interval_seconds == 30
        assert history[0].effective_after_sequence == 6
        assert history[0].effective_at_us == next_boundary
        assert history[0].reason == "reduce processing delay"


def test_cadence_change_refuses_unmaterialized_due_boundaries_without_mutation(
    clock_env, monkeypatch
):
    _engine, sessions, service = clock_env
    now = 20_000_000_000
    fake_database_time(monkeypatch, service, now)
    admin_id = add_admin(sessions)
    set_clock(
        sessions,
        interval_seconds=60,
        next_tick_at_us=now,
        next_tick_interval_seconds=60,
        last_issued_sequence=3,
    )

    with pytest.raises(GlobalClockBacklogPending):
        service.change_interval(
            admin_user_id=admin_id,
            new_interval_seconds=20,
            reason="too early",
        )

    snapshot = service.snapshot()
    assert snapshot.interval_seconds == 60
    assert snapshot.last_issued_sequence == 3
    with sessions() as session:
        assert session.scalar(select(SimulationClockChange.id)) is None


def test_cadence_change_requires_persisted_admin_and_valid_inputs(
    clock_env, monkeypatch
):
    _engine, sessions, service = clock_env
    now = 30_000_000_000
    fake_database_time(monkeypatch, service, now)
    non_admin_id = add_admin(sessions, is_admin=False)
    admin_id = add_admin(sessions, is_admin=True)

    with pytest.raises(GlobalClockNotAdministrator):
        service.change_interval(
            admin_user_id=non_admin_id,
            new_interval_seconds=30,
            reason="not allowed",
        )
    with pytest.raises(ValueError):
        service.change_interval(
            admin_user_id=admin_id,
            new_interval_seconds=True,
            reason="bool is not an integer cadence",
        )
    with pytest.raises(ValueError):
        service.change_interval(
            admin_user_id=admin_id,
            new_interval_seconds=0,
            reason="zero is invalid",
        )
    with pytest.raises(ValueError):
        service.change_interval(
            admin_user_id=admin_id,
            new_interval_seconds=30,
            reason="   ",
        )




def test_lease_expiring_during_tick_issuance_rolls_back(clock_env, monkeypatch):
    _engine, sessions, service = clock_env
    initial_now = 90_000_000_000
    fake_database_time(monkeypatch, service, initial_now)
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=1,
        next_tick_at_us=initial_now - 2_000_000,
        next_tick_interval_seconds=1,
        last_issued_sequence=0,
    )
    lease = service.acquire_lease("short-lived-leader", lease_seconds=1)
    assert lease is not None

    # The first DB-time read validates the lease; the second simulates the
    # lease expiring while the batch is being prepared, just before COMMIT.
    reads = iter((initial_now, lease.lease_until_us))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )
    with pytest.raises(GlobalClockLeaseLost):
        service.issue_due_ticks("short-lived-leader", lease.fencing_token)

    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 0
        assert clock.next_tick_at_us == initial_now - 2_000_000
        assert session.scalars(select(SimulationClockTick)).all() == []

def test_concurrent_independent_sessions_grant_only_one_live_lease(clock_env):
    """Separate connections racing for the same SQLite lease have one winner."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _engine, _sessions, service = clock_env
    contenders = 8
    barrier = Barrier(contenders)

    def acquire(index):
        barrier.wait(timeout=5)
        return service.acquire_lease(f"process-{index}", lease_seconds=30)

    with ThreadPoolExecutor(max_workers=contenders) as pool:
        results = list(pool.map(acquire, range(contenders)))

    winners = [lease for lease in results if lease is not None]
    assert len(winners) == 1
    snapshot = service.snapshot()
    assert snapshot.lease_owner == winners[0].owner
    assert snapshot.fencing_token == winners[0].fencing_token
    assert snapshot.lease_until_us == winners[0].lease_until_us


def test_stale_or_invalid_fencing_tokens_cannot_mutate_clock(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    fake_database_time(monkeypatch, service, 40_000_000_000)
    lease = service.acquire_lease("current", lease_seconds=100)
    assert lease is not None

    with pytest.raises(ValueError):
        service.issue_due_ticks("current", True)
    with pytest.raises(GlobalClockLeaseLost):
        service.issue_due_ticks("stale", lease.fencing_token)
    assert service.release_lease("current", lease.fencing_token) is True
    assert service.snapshot().lease_owner is None



def test_backlog_larger_than_batch_is_drained_contiguously(clock_env, monkeypatch):
    _engine, sessions, service = clock_env
    now = 501_000_000
    fake_database_time(monkeypatch, service, now)
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=1,
        next_tick_at_us=1_000_000,
        next_tick_interval_seconds=1,
        last_issued_sequence=0,
    )
    lease = service.acquire_lease("backlog-leader", lease_seconds=1000)
    assert lease is not None

    first = service.issue_due_ticks(
        "backlog-leader", lease.fencing_token, batch_size=500
    )
    assert len(first) == 500
    middle = service.snapshot()
    assert middle.last_issued_sequence == 500
    assert middle.next_tick_at_us == 501_000_000

    second = service.issue_due_ticks(
        "backlog-leader", lease.fencing_token, batch_size=500
    )
    assert [tick.sequence for tick in first + second] == list(range(1, 502))
    assert [tick.scheduled_at_us for tick in first + second] == [
        n * 1_000_000 for n in range(1, 502)
    ]
    assert len(second) == 1
    assert service.snapshot().last_issued_sequence == 501

    with sessions() as session:
        rows = session.scalars(
            select(SimulationClockTick).order_by(SimulationClockTick.sequence)
        ).all()
        assert len(rows) == 501
        assert [row.sequence for row in rows] == list(range(1, 502))


def test_tick_batch_commit_failure_rolls_back_rows_and_cursor(
    clock_env, monkeypatch
):
    from sqlalchemy.orm import Session

    _engine, sessions, service = clock_env
    now = 600_000_000
    fake_database_time(monkeypatch, service, now)
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=1,
        next_tick_at_us=1_000_000,
        next_tick_interval_seconds=1,
        last_issued_sequence=0,
    )
    lease = service.acquire_lease("rollback-leader", lease_seconds=1000)
    assert lease is not None

    def fail_commit(_session):
        raise RuntimeError("injected commit failure")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="injected commit failure"):
        service.issue_due_ticks("rollback-leader", lease.fencing_token)

    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.last_issued_sequence == 0
        assert clock.next_tick_at_us == 1_000_000
        assert session.scalars(select(SimulationClockTick)).all() == []


def test_legacy_sqlite_world_rows_survive_clock_and_additive_migration(tmp_path):
    """A pre-F7 schema keeps its worlds while additive columns are introduced."""
    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy-worlds.db'}")
    try:
        with legacy_engine.begin() as connection:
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
                "VALUES (7, 'legacy-owner', 'hash', '2024-01-01')"
            )
            connection.exec_driver_sql(
                "INSERT INTO worlds (id, seed, width, height, months_simulated, "
                "land_pct, state_json, created_at, name, mode, season_years, "
                "season_over, enabled_races_json) VALUES "
                "(41, 123, 40, 30, 900, 0.42, '{}', '2024-01-02', "
                "'Surviving world', 'single', 300, 0, '')"
            )

        db.ensure_schema(legacy_engine)
        with legacy_engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT id, seed, name, status, visibility, deleted_at, "
                    "next_operation_sequence, owner_user_id "
                    "FROM worlds WHERE id = 41"
                )
            ).mappings().one()
            assert row["id"] == 41
            assert row["seed"] == 123
            assert row["name"] == "Surviving world"
            assert row["status"] == "legacy"
            assert row["visibility"] == "public"
            assert row["deleted_at"] is None
            assert row["next_operation_sequence"] == 1
            assert row["owner_user_id"] is None
            assert connection.scalar(
                text("SELECT COUNT(*) FROM simulation_clock")
            ) == 1
    finally:
        legacy_engine.dispose()



def test_backward_then_forward_database_clock_preserves_and_drains_boundaries(
    clock_env, monkeypatch
):
    _engine, sessions, service = clock_env
    fake_database_time(monkeypatch, service, 5_000_000)
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=10,
        next_tick_at_us=10_000_000,
        next_tick_interval_seconds=10,
        last_issued_sequence=0,
    )
    lease = service.acquire_lease("clock-jump-leader", lease_seconds=100)
    assert lease is not None

    # A backward wall-clock jump cannot rewind the durable schedule or issue
    # a future boundary.
    fake_database_time(monkeypatch, service, 4_000_000)
    assert service.issue_due_ticks("clock-jump-leader", lease.fencing_token) == []
    assert service.snapshot().next_tick_at_us == 10_000_000
    assert service.snapshot().last_issued_sequence == 0

    # A later forward jump drains every elapsed boundary in order.
    fake_database_time(monkeypatch, service, 35_000_000)
    issued = service.issue_due_ticks("clock-jump-leader", lease.fencing_token)
    assert [tick.sequence for tick in issued] == [1, 2, 3]
    assert [tick.scheduled_at_us for tick in issued] == [
        10_000_000, 20_000_000, 30_000_000
    ]
    assert service.snapshot().next_tick_at_us == 40_000_000


def test_cadence_change_commit_failure_rolls_back_clock_and_audit(
    clock_env, monkeypatch
):
    from sqlalchemy.orm import Session

    _engine, sessions, service = clock_env
    now = 70_000_000_000
    fake_database_time(monkeypatch, service, now)
    admin_id = add_admin(sessions)
    set_clock(
        sessions,
        interval_seconds=60,
        next_tick_at_us=now + 20_000_000,
        next_tick_interval_seconds=60,
        last_issued_sequence=5,
    )

    def fail_commit(_session):
        raise RuntimeError("injected cadence commit failure")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="injected cadence commit failure"):
        service.change_interval(
            admin_user_id=admin_id,
            new_interval_seconds=30,
            reason="rollback verification",
        )

    with sessions() as session:
        clock = session.get(SimulationClock, 1)
        assert clock is not None
        assert clock.interval_seconds == 60
        assert clock.next_tick_at_us == now + 20_000_000
        assert clock.next_tick_interval_seconds == 60
        assert session.scalars(select(SimulationClockChange)).all() == []


def test_lease_acquisition_revalidates_time_before_commit(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    reads = iter((5_000_000, 7_000_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )

    lease = service.acquire_lease("slow-acquirer", lease_seconds=10)

    assert lease is not None
    assert lease.lease_until_us == 17_000_000


def test_lease_acquisition_rejects_database_clock_regression(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    reads = iter((5_000_000, 4_000_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )

    with pytest.raises(GlobalClockTimeRegression, match="lease acquisition"):
        service.acquire_lease("regressing-acquirer", lease_seconds=10)

    snapshot = service.snapshot()
    assert snapshot.lease_owner is None
    assert snapshot.fencing_token == 0


def test_lease_renewal_rejects_expiry_before_commit(clock_env, monkeypatch):
    _engine, sessions, service = clock_env
    fake_database_time(monkeypatch, service, 1_000_000)
    lease = service.acquire_lease("slow-renewer", lease_seconds=1)
    assert lease is not None
    assert lease.lease_until_us == 2_000_000

    reads = iter((1_500_000, 2_000_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )
    with pytest.raises(GlobalClockLeaseLost, match="expired before renewal"):
        service.renew_lease(
            "slow-renewer", lease.fencing_token, lease_seconds=10
        )

    snapshot = service.snapshot()
    assert snapshot.lease_owner == "slow-renewer"
    assert snapshot.fencing_token == lease.fencing_token
    assert snapshot.lease_until_us == 2_000_000


def test_tick_issuance_rolls_back_if_database_clock_regresses_before_commit(
    clock_env, monkeypatch
):
    _engine, sessions, service = clock_env
    initial_now = 3_500_000
    set_clock(
        sessions,
        epoch_at_us=0,
        interval_seconds=1,
        next_tick_at_us=1_000_000,
        next_tick_interval_seconds=1,
        last_issued_sequence=0,
    )
    fake_database_time(monkeypatch, service, initial_now)
    lease = service.acquire_lease("regressing-clock-leader", lease_seconds=10)
    assert lease is not None

    reads = iter((3_500_000, 1_500_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )
    with pytest.raises(GlobalClockTimeRegression):
        service.issue_due_ticks("regressing-clock-leader", lease.fencing_token)

    snapshot = service.snapshot()
    assert snapshot.last_issued_sequence == 0
    assert snapshot.next_tick_at_us == 1_000_000
    with sessions() as session:
        assert session.scalars(select(SimulationClockTick)).all() == []


def test_lease_renewal_rejects_database_clock_regression(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    fake_database_time(monkeypatch, service, 1_000_000)
    lease = service.acquire_lease("regressing-clock-renewer", lease_seconds=10)
    assert lease is not None

    reads = iter((2_000_000, 1_500_000))
    monkeypatch.setattr(
        service, "_database_now_us", lambda _session: next(reads)
    )
    with pytest.raises(GlobalClockTimeRegression):
        service.renew_lease(
            "regressing-clock-renewer", lease.fencing_token, lease_seconds=10
        )


def test_release_expired_matching_lease_is_idempotent_until_takeover(clock_env, monkeypatch):
    _engine, _sessions, service = clock_env
    fake_database_time(monkeypatch, service, 10_000_000)
    expired = service.acquire_lease("expired-but-current", lease_seconds=5)
    assert expired is not None

    # Expiration alone does not change the fencing identity. The exact
    # owner/token may release its stale row; this cannot authorize work.
    fake_database_time(monkeypatch, service, expired.lease_until_us)
    assert service.release_lease("expired-but-current", expired.fencing_token) is True
    snapshot = service.snapshot()
    assert snapshot.lease_owner is None
    assert snapshot.lease_until_us is None

    replacement = service.acquire_lease("replacement", lease_seconds=5)
    assert replacement is not None
    assert replacement.fencing_token == expired.fencing_token + 1
    assert service.release_lease("expired-but-current", expired.fencing_token) is False
    assert service.snapshot().lease_owner == "replacement"
