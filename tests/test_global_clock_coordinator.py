"""Lifecycle tests for the isolated F7-G.1 global clock daemon."""
from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass

import pytest

from worldsim.server.global_clock import GlobalClockLease, GlobalClockLeaseLost
from worldsim.server.global_clock_coordinator import (
    CoordinatorConfig,
    CoordinatorState,
    GlobalClockCoordinator,
)


@dataclass
class FakeService:
    acquisitions: list
    renewals: list
    issuances: list
    releases: list

    def acquire_lease(self, owner, *, lease_seconds):
        self.acquisitions.append((owner, lease_seconds))
        return GlobalClockLease(owner, len(self.acquisitions), 9999999999999999)

    def renew_lease(self, owner, token, *, lease_seconds):
        self.renewals.append((owner, token, lease_seconds))
        return GlobalClockLease(owner, token, 9999999999999999)

    def issue_due_ticks(self, owner, token, *, batch_size):
        self.issuances.append((owner, token, batch_size))
        return []

    def release_lease(self, owner, token):
        self.releases.append((owner, token))
        return True


def make_service():
    return FakeService([], [], [], [])


def test_coordinator_acquires_renews_issues_and_releases():
    async def scenario():
        service = make_service()
        coordinator = GlobalClockCoordinator(
            service,
            owner="test-daemon",
            config=CoordinatorConfig(
                lease_seconds=1,
                renew_interval_seconds=0.05,
                follower_poll_seconds=0.01,
                idle_poll_seconds=0.01,
                batch_size=10,
            ),
        )
        task = asyncio.create_task(coordinator.run())
        for _ in range(100):
            if service.renewals and service.issuances:
                break
            await asyncio.sleep(0.005)
        coordinator.request_stop()
        await asyncio.wait_for(task, timeout=2)

        assert coordinator.state is CoordinatorState.STOPPED
        assert service.acquisitions[0] == ("test-daemon", 1)
        assert service.renewals
        assert service.issuances
        assert service.releases == [("test-daemon", 1)]

    asyncio.run(scenario())


def test_graceful_shutdown_surfaces_lease_release_failure():
    async def scenario():
        class FailingReleaseService(FakeService):
            def release_lease(self, owner, token):
                self.releases.append((owner, token))
                raise RuntimeError("database unavailable during lease release")

        service = FailingReleaseService([], [], [], [])
        coordinator = GlobalClockCoordinator(
            service,
            owner="release-failure-daemon",
            config=CoordinatorConfig(
                lease_seconds=2,
                renew_interval_seconds=0.5,
                follower_poll_seconds=0.01,
                idle_poll_seconds=0.01,
                batch_size=10,
            ),
        )
        task = asyncio.create_task(coordinator.run())
        for _ in range(100):
            if service.issuances:
                break
            await asyncio.sleep(0.005)
        assert service.issuances
        coordinator.request_stop()

        with pytest.raises(
            RuntimeError, match="database unavailable during lease release"
        ):
            await asyncio.wait_for(task, timeout=2)

        assert service.releases == [("release-failure-daemon", 1)]
        assert coordinator.state is CoordinatorState.FAILED

    asyncio.run(scenario())


def test_follower_retries_until_leader_then_stops_cleanly():
    async def scenario():
        class ContendedService(FakeService):
            def acquire_lease(self, owner, *, lease_seconds):
                self.acquisitions.append((owner, lease_seconds))
                if len(self.acquisitions) == 1:
                    return None
                return GlobalClockLease(owner, 7, 9999999999999999)

        service = ContendedService([], [], [], [])
        coordinator = GlobalClockCoordinator(
            service,
            owner="follower-daemon",
            config=CoordinatorConfig(
                lease_seconds=1,
                renew_interval_seconds=0.2,
                follower_poll_seconds=0.01,
                idle_poll_seconds=0.01,
                batch_size=10,
            ),
        )
        task = asyncio.create_task(coordinator.run())
        for _ in range(100):
            if service.issuances:
                break
            await asyncio.sleep(0.005)
        coordinator.request_stop()
        await asyncio.wait_for(task, timeout=2)

        assert len(service.acquisitions) >= 2
        assert service.issuances
        assert service.releases == [("follower-daemon", 7)]
        assert coordinator.state is CoordinatorState.STOPPED

    asyncio.run(scenario())


def test_lease_loss_discards_local_token_and_reacquires():
    async def scenario():
        class LosingService(FakeService):
            def renew_lease(self, owner, token, *, lease_seconds):
                self.renewals.append((owner, token, lease_seconds))
                if len(self.renewals) == 1:
                    raise GlobalClockLeaseLost("superseded")
                return GlobalClockLease(owner, token, 9999999999999999)

            def acquire_lease(self, owner, *, lease_seconds):
                self.acquisitions.append((owner, lease_seconds))
                return GlobalClockLease(owner, len(self.acquisitions), 9999999999999999)

        service = LosingService([], [], [], [])
        coordinator = GlobalClockCoordinator(
            service,
            owner="takeover-daemon",
            config=CoordinatorConfig(
                lease_seconds=1,
                renew_interval_seconds=0.02,
                follower_poll_seconds=0.005,
                idle_poll_seconds=0.005,
                batch_size=10,
            ),
        )
        task = asyncio.create_task(coordinator.run())
        for _ in range(200):
            if len(service.acquisitions) >= 2 and service.issuances:
                break
            await asyncio.sleep(0.005)
        coordinator.request_stop()
        await asyncio.wait_for(task, timeout=2)

        assert len(service.acquisitions) >= 2
        assert coordinator.state is CoordinatorState.STOPPED

    asyncio.run(scenario())


def test_cancel_waits_for_inflight_thread_call_and_returns_its_result():
    async def scenario():
        entered = threading.Event()
        release = threading.Event()

        def blocking_call():
            entered.set()
            release.wait(timeout=2)
            return "finished"

        coordinator = GlobalClockCoordinator(make_service())
        task = asyncio.create_task(coordinator._db_call(blocking_call))
        await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0.02)
        assert not task.done()
        release.set()
        assert await task == "finished"
        assert coordinator._stop_event.is_set()

    asyncio.run(scenario())


def test_cancel_during_lease_acquisition_releases_the_acquired_lease():
    async def scenario():
        entered = threading.Event()
        release = threading.Event()

        class BlockingAcquireService(FakeService):
            def acquire_lease(self, owner, *, lease_seconds):
                entered.set()
                release.wait(timeout=2)
                return super().acquire_lease(owner, lease_seconds=lease_seconds)

        service = BlockingAcquireService([], [], [], [])
        coordinator = GlobalClockCoordinator(
            service,
            owner="cancel-during-acquire",
            config=CoordinatorConfig(
                lease_seconds=2,
                renew_interval_seconds=0.5,
                follower_poll_seconds=0.01,
                idle_poll_seconds=0.01,
                batch_size=10,
            ),
        )
        task = asyncio.create_task(coordinator.run())
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0.02)
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, timeout=2)

        assert service.acquisitions == [("cancel-during-acquire", 2)]
        assert service.issuances == []
        assert service.releases == [("cancel-during-acquire", 1)]
        assert coordinator.state is CoordinatorState.STOPPED

    asyncio.run(scenario())


def test_config_rejects_renewal_not_shorter_than_lease():
    with pytest.raises(ValueError):
        CoordinatorConfig(lease_seconds=10, renew_interval_seconds=10)



@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_config_rejects_non_finite_poll_intervals(value):
    with pytest.raises(ValueError, match="finite positive"):
        CoordinatorConfig(renew_interval_seconds=value)


def test_float_environment_parser_rejects_non_finite_values(monkeypatch):
    from worldsim.server.global_clock_coordinator import _positive_env_float

    for value in ("nan", "inf", "-inf"):
        monkeypatch.setenv("WORLDSIM_TEST_FLOAT", value)
        with pytest.raises(ValueError, match="finite and positive"):
            _positive_env_float("WORLDSIM_TEST_FLOAT", 1.0)


def test_coordinator_recovers_from_ambiguous_committed_tick_ack():
    """Coordinator reacquires and retries after commit success but lost ACK."""
    async def scenario():
        class CommitAckLostService(FakeService):
            def __init__(self):
                super().__init__([], [], [], [])
                self.committed_sequences = []
                self.lost_ack = False

            def issue_due_ticks(self, owner, token, *, batch_size):
                self.issuances.append((owner, token, batch_size))
                if not self.lost_ack:
                    self.lost_ack = True
                    # Model the durable DB transaction having committed before
                    # the client receives a transport/driver exception.
                    self.committed_sequences.append(1)
                    raise ConnectionError("COMMIT acknowledgement lost")
                # The retry reads the durable cursor: sequence 1 is already
                # committed, so there is no due work to publish again.
                return []

        service = CommitAckLostService()
        coordinator = GlobalClockCoordinator(
            service,
            owner="ack-loss-daemon",
            config=CoordinatorConfig(
                lease_seconds=2,
                renew_interval_seconds=0.5,
                follower_poll_seconds=0.005,
                idle_poll_seconds=0.005,
                idle_poll_seconds=0.005,
                batch_size=1,
            ),
        )
        task = asyncio.create_task(coordinator.run())
        try:
            async def wait_for_retry():
                while len(service.issuances) < 2:
                    await asyncio.sleep(0.005)
            await asyncio.wait_for(wait_for_retry(), timeout=2)
        finally:
            coordinator.request_stop()
            await asyncio.wait_for(task, timeout=2)

        assert service.lost_ack is True
        assert len(service.acquisitions) >= 2
        assert len(service.issuances) >= 2
        assert service.issuances[0][1] == 1
        assert service.issuances[1][1] == 2
        assert service.committed_sequences == [1]
        assert coordinator.state is CoordinatorState.STOPPED

    asyncio.run(scenario())
