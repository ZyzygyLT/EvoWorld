"""Independent process coordinator for the durable global simulation clock.

This daemon owns only the global clock lease and durable tick issuance. It
never executes worlds, starts runners, or participates in the HTTP lifespan.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import signal
from dataclasses import dataclass
from enum import Enum
from typing import Callable
from uuid import uuid4

from worldsim.server.db import SessionLocal
from worldsim.server.global_clock import (
    GlobalClockLease,
    GlobalClockLeaseLost,
    GlobalClockService,
)

logger = logging.getLogger("worldsim.global_clock_coordinator")


class CoordinatorState(str, Enum):
    NEW = "new"
    STARTING = "starting"
    FOLLOWER = "follower"
    LEADER = "leader"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True)
class CoordinatorConfig:
    lease_seconds: int = 30
    renew_interval_seconds: float = 8.0
    follower_poll_seconds: float = 3.0
    idle_poll_seconds: float = 1.0
    batch_size: int = 500

    def __post_init__(self) -> None:
        if type(self.lease_seconds) is not int or self.lease_seconds <= 0:
            raise ValueError("lease_seconds must be a positive integer")
        if type(self.batch_size) is not int or self.batch_size <= 0:
            raise ValueError("batch_size must be a positive integer")
        for name in (
            "renew_interval_seconds",
            "follower_poll_seconds",
            "idle_poll_seconds",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{name} must be a finite positive number")
        if self.renew_interval_seconds >= self.lease_seconds:
            raise ValueError("renew interval must be shorter than lease duration")


class GlobalClockCoordinator:
    """Async lifecycle around synchronous, transactionally-safe clock methods.

    Every SQLAlchemy operation runs in a worker thread. Shielding retains and
    waits for an in-flight operation if the coroutine is cancelled; cancellation
    of the waiter is never mistaken for cancellation of the database call.
    """

    def __init__(
        self,
        service: GlobalClockService,
        *,
        owner: str | None = None,
        config: CoordinatorConfig | None = None,
    ) -> None:
        self.service = service
        self.owner = owner or str(uuid4())
        if not self.owner.strip() or len(self.owner) > 36:
            raise ValueError("owner must be a non-empty identifier of at most 36 chars")
        self.config = config or CoordinatorConfig()
        self.state = CoordinatorState.NEW
        self._lease: GlobalClockLease | None = None
        self._stop_event = asyncio.Event()
        self._inflight: asyncio.Task | None = None
        self._run_task: asyncio.Task | None = None
        self._last_error: str | None = None

    @property
    def fencing_token(self) -> int | None:
        return self._lease.fencing_token if self._lease else None

    @property
    def is_leader(self) -> bool:
        return self.state is CoordinatorState.LEADER and self._lease is not None

    def request_stop(self) -> None:
        self._stop_event.set()

    async def _db_call(self, function: Callable, *args, **kwargs):
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        self._inflight = task
        try:
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # asyncio.to_thread cannot stop the underlying thread. Convert
                # task cancellation into an orderly stop request, retain the
                # DB task, and return its result so the caller can record a
                # lease acquired during the race and release it in finally.
                self._stop_event.set()
                return await asyncio.shield(task)
        finally:
            if self._inflight is task:
                self._inflight = None

    async def _wait_or_stop(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
            return True
        except TimeoutError:
            return self._stop_event.is_set()

    async def run(self) -> None:
        if self.state is not CoordinatorState.NEW:
            raise RuntimeError("coordinator can only be run once")
        self._run_task = asyncio.current_task()
        self.state = CoordinatorState.STARTING
        loop = asyncio.get_running_loop()
        renew_at = 0.0
        cancellation_pending = False
        try:
            while not self._stop_event.is_set():
                if self._lease is None:
                    try:
                        lease = await self._db_call(
                            self.service.acquire_lease,
                            self.owner,
                            lease_seconds=self.config.lease_seconds,
                        )
                        self._last_error = None
                        if lease is None:
                            self.state = CoordinatorState.FOLLOWER
                            await self._wait_or_stop(self.config.follower_poll_seconds)
                            continue
                        self._lease = lease
                        self.state = CoordinatorState.LEADER
                        renew_at = loop.time() + self.config.renew_interval_seconds
                        logger.info(
                            "global clock leadership acquired owner=%s fencing_token=%s",
                            self.owner,
                            lease.fencing_token,
                        )
                        # Cancellation may have arrived while acquire_lease
                        # was running in its worker thread. Keep the returned
                        # lease so finally can release this exact owner/token.
                        if self._stop_event.is_set():
                            break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self._last_error = repr(exc)
                        self.state = CoordinatorState.FOLLOWER
                        logger.exception("global clock lease acquisition failed")
                        await self._wait_or_stop(self.config.follower_poll_seconds)
                        continue

                lease = self._lease
                if lease is None:
                    continue

                try:
                    if loop.time() >= renew_at:
                        renewed = await self._db_call(
                            self.service.renew_lease,
                            lease.owner,
                            lease.fencing_token,
                            lease_seconds=self.config.lease_seconds,
                        )
                        self._lease = renewed
                        renew_at = loop.time() + self.config.renew_interval_seconds

                    # Do not start a new issuance after a stop/cancellation
                    # request; the in-flight renewal has already completed.
                    if self._stop_event.is_set():
                        break

                    issued = await self._db_call(
                        self.service.issue_due_ticks,
                        lease.owner,
                        lease.fencing_token,
                        batch_size=self.config.batch_size,
                    )
                    self._last_error = None
                    if issued and len(issued) >= self.config.batch_size:
                        # Drain backlog in bounded batches, checking renewal
                        # deadline on every pass; never skip/coalesce ticks.
                        continue
                    delay = min(
                        self.config.idle_poll_seconds,
                        max(0.01, renew_at - loop.time()),
                    )
                    await self._wait_or_stop(delay)
                except asyncio.CancelledError:
                    raise
                except GlobalClockLeaseLost as exc:
                    self._last_error = repr(exc)
                    logger.warning("global clock lease lost owner=%s: %s", self.owner, exc)
                    self._lease = None
                    self.state = CoordinatorState.FOLLOWER
                except Exception as exc:
                    # A COMMIT exception can be ambiguous. Drop local authority,
                    # reacquire through the DB, then retry against durable state.
                    self._last_error = repr(exc)
                    logger.exception("global clock leader operation failed; reacquiring")
                    self._lease = None
                    self.state = CoordinatorState.FOLLOWER
                    await self._wait_or_stop(self.config.follower_poll_seconds)
        except asyncio.CancelledError:
            cancellation_pending = True
            self._stop_event.set()
            raise
        except BaseException:
            self.state = CoordinatorState.FAILED
            raise
        finally:
            prior_state = self.state
            self.state = CoordinatorState.STOPPING
            lease = self._lease
            try:
                if lease is not None:
                    released = await self._db_call(
                        self.service.release_lease,
                        lease.owner,
                        lease.fencing_token,
                    )
                    if not released:
                        logger.info(
                            "global clock lease was already expired or superseded "
                            "owner=%s fencing_token=%s",
                            lease.owner,
                            lease.fencing_token,
                        )
                self._lease = None
                if prior_state is CoordinatorState.FAILED:
                    self.state = CoordinatorState.FAILED
                else:
                    self.state = CoordinatorState.STOPPED
            except BaseException:
                self._lease = None
                self.state = CoordinatorState.FAILED
                logger.exception("global clock coordinator shutdown was incomplete")
                # A graceful stop request must not turn failed lease
                # release into a successful process exit. Preserve an already
                # propagating task cancellation, but surface ordinary shutdown
                # failures so an external supervisor can detect them.
                if not cancellation_pending:
                    raise


def _positive_env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _positive_env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return value


async def _serve() -> None:
    config = CoordinatorConfig(
        lease_seconds=_positive_env_int("WORLDSIM_CLOCK_LEASE_SECONDS", 30),
        renew_interval_seconds=_positive_env_float("WORLDSIM_CLOCK_RENEW_SECONDS", 8.0),
        follower_poll_seconds=_positive_env_float("WORLDSIM_CLOCK_FOLLOWER_POLL_SECONDS", 3.0),
        idle_poll_seconds=_positive_env_float("WORLDSIM_CLOCK_IDLE_POLL_SECONDS", 1.0),
        batch_size=_positive_env_int("WORLDSIM_CLOCK_BATCH_SIZE", 500),
    )
    coordinator = GlobalClockCoordinator(GlobalClockService(SessionLocal), config=config)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, coordinator.request_stop)
        except NotImplementedError:
            # Platforms without asyncio signal handlers still support Ctrl-C.
            pass
    await coordinator.run()


def main() -> None:
    logging.basicConfig(
        level=os.getenv("WORLDSIM_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
