"""F7-G durable world-clock and offline catch-up tests."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from worldsim.server.db import Base, WorldRow
from worldsim.server import runner as runnermod
from worldsim.server.runner import WorldRunner


class _Engine:
    def __init__(self):
        self.month = 0
        self.paused = False


def test_catch_up_processes_every_elapsed_month_without_visual_ticks(monkeypatch):
    now_us = 1_500_000
    monkeypatch.setattr(
        runnermod.time, "time_ns", lambda: now_us * 1000
    )
    engine = _Engine()
    runner = WorldRunner(
        1, 7, 32, 32, engine=engine, operation_service=object(),
        last_tick_at_us=1_000_000, tick_interval_us=100_000,
    )
    runner.paused = False
    calls = []

    def durable_tick():
        calls.append(engine.month + 1)
        engine.month += 1
        return True

    monkeypatch.setattr(runner, "_tick_durable", durable_tick)

    advanced = asyncio.run(runner._advance_due_ticks())

    assert advanced is True
    assert calls == [1, 2, 3, 4, 5]
    assert engine.month == 5
    assert runner.last_tick_at_us == now_us


def test_catch_up_yields_between_bounded_batches(monkeypatch):
    now_us = 26_000_000
    monkeypatch.setattr(
        runnermod.time, "time_ns", lambda: now_us * 1000
    )
    engine = _Engine()
    runner = WorldRunner(
        2, 8, 32, 32, engine=engine, operation_service=object(),
        last_tick_at_us=1_000_000, tick_interval_us=100_000,
    )
    runner.paused = False

    def durable_tick():
        engine.month += 1
        return True

    monkeypatch.setattr(runner, "_tick_durable", durable_tick)

    advanced = asyncio.run(runner._advance_due_ticks())

    assert advanced is True
    assert engine.month == 250
    assert runner.last_tick_at_us == 26_000_000


def test_catch_up_stops_on_first_durable_failure_without_skipping_time(monkeypatch):
    now_us = 1_500_000
    monkeypatch.setattr(
        runnermod.time, "time_ns", lambda: now_us * 1000
    )
    engine = _Engine()
    runner = WorldRunner(
        3, 9, 32, 32, engine=engine, operation_service=object(),
        last_tick_at_us=1_000_000, tick_interval_us=100_000,
    )
    runner.paused = False
    calls = 0

    def durable_tick():
        nonlocal calls
        calls += 1
        if calls == 2:
            runner.paused = True
            return False
        engine.month += 1
        return True

    monkeypatch.setattr(runner, "_tick_durable", durable_tick)

    advanced = asyncio.run(runner._advance_due_ticks())

    assert advanced is True
    assert calls == 2
    assert engine.month == 1
    assert runner.last_tick_at_us == 1_100_000


def test_paused_world_never_accumulates_catch_up_debt(monkeypatch):
    now_us = 9_000_000
    monkeypatch.setattr(
        runnermod.time, "time_ns", lambda: now_us * 1000
    )
    engine = _Engine()
    runner = WorldRunner(
        4, 10, 32, 32, engine=engine, operation_service=object(),
        last_tick_at_us=1_000_000, tick_interval_us=100_000,
    )
    runner.paused = True

    advanced = asyncio.run(runner._advance_due_ticks())

    assert advanced is False
    assert engine.month == 0
    assert runner.last_tick_at_us == 1_000_000



def _clock_db(tmp_path, status="paused"):
    engine = create_engine(f"sqlite:///{tmp_path / 'clock.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as session:
        session.add(WorldRow(
            id=77, seed=1, width=32, height=32, months_simulated=0,
            land_pct=50.0, state_json="{}", created_at="2026-01-01",
            name="clock-test", status=status, last_tick_at_us=1_000_000,
            tick_interval_us=500_000,
        ))
        session.commit()
    return engine, Session


def test_owner_speed_change_persists_rate_and_reanchors_paused_world(tmp_path, monkeypatch):
    engine_db, Session = _clock_db(tmp_path, status="paused")
    try:
        now_us = 8_000_000
        monkeypatch.setattr(
            runnermod.time, "time_ns", lambda: now_us * 1000
        )
        runner = WorldRunner(
            77, 1, 32, 32, engine=_Engine(), operation_service=object(),
            last_tick_at_us=1_000_000, tick_interval_us=500_000,
        )
        runner.paused = True

        asyncio.run(runner.set_speed(2, session_factory=Session))

        with Session() as session:
            row = session.get(WorldRow, 77)
            assert row.tick_interval_us == 250_000
            assert row.last_tick_at_us == now_us
        assert runner.speed == 2
        assert runner.tick_interval_us == 250_000
        assert runner.last_tick_at_us == now_us
    finally:
        engine_db.dispose()


def test_owner_speed_change_preserves_fractional_month_progress(tmp_path, monkeypatch):
    engine_db, Session = _clock_db(tmp_path, status="running")
    try:
        now_us = 1_200_000
        monkeypatch.setattr(
            runnermod.time, "time_ns", lambda: now_us * 1000
        )
        runner = WorldRunner(
            77, 1, 32, 32, engine=_Engine(), operation_service=object(),
            last_tick_at_us=1_000_000, tick_interval_us=500_000,
        )
        runner.paused = False

        async def no_due_ticks():
            return False

        runner._advance_due_ticks = no_due_ticks
        asyncio.run(runner.set_speed(2, session_factory=Session))

        with Session() as session:
            row = session.get(WorldRow, 77)
            assert row.tick_interval_us == 250_000
            assert row.last_tick_at_us == 1_100_000
        assert runner.last_tick_at_us == 1_100_000
    finally:
        engine_db.dispose()


def test_speed_change_fails_closed_if_running_world_is_paused_after_tick_error(tmp_path):
    engine_db, Session = _clock_db(tmp_path, status="running")
    try:
        runner = WorldRunner(
            77, 1, 32, 32, engine=_Engine(), operation_service=object(),
            last_tick_at_us=1_000_000, tick_interval_us=500_000,
        )
        runner.paused = True

        with pytest.raises(RuntimeError, match="durable tick failure"):
            asyncio.run(runner.set_speed(2, session_factory=Session))

        with Session() as session:
            row = session.get(WorldRow, 77)
            assert row.tick_interval_us == 500_000
            assert row.last_tick_at_us == 1_000_000
    finally:
        engine_db.dispose()
