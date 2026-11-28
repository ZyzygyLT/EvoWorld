"""F7-G durable world-clock and offline catch-up tests."""

from __future__ import annotations

import pytest

from worldsim.server import runner as runnermod
from worldsim.server.runner import WorldRunner


class _Engine:
    def __init__(self):
        self.month = 0
        self.paused = False


@pytest.mark.asyncio
async def test_catch_up_processes_every_elapsed_month_without_visual_ticks(monkeypatch):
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

    advanced = await runner._advance_due_ticks()

    assert advanced is True
    assert calls == [1, 2, 3, 4, 5]
    assert engine.month == 5
    assert runner.last_tick_at_us == now_us


@pytest.mark.asyncio
async def test_catch_up_yields_between_bounded_batches(monkeypatch):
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

    advanced = await runner._advance_due_ticks()

    assert advanced is True
    assert engine.month == 250
    assert runner.last_tick_at_us == 26_000_000


@pytest.mark.asyncio
async def test_catch_up_stops_on_first_durable_failure_without_skipping_time(monkeypatch):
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

    advanced = await runner._advance_due_ticks()

    assert advanced is True
    assert calls == 2
    assert engine.month == 1
    assert runner.last_tick_at_us == 1_100_000


@pytest.mark.asyncio
async def test_paused_world_never_accumulates_catch_up_debt(monkeypatch):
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

    advanced = await runner._advance_due_ticks()

    assert advanced is False
    assert engine.month == 0
    assert runner.last_tick_at_us == 1_000_000
