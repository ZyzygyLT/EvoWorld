"""Durable global simulation clock primitives (F7-G.1).

This module owns only global time, immutable tick issuance, cadence changes,
and the coordinator lease. It does not execute worlds or schedule per-world
work; those responsibilities are introduced by later F7-G stages.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
from uuid import uuid4

from sqlalchemy import select, text

from worldsim.server.db import (
    SimulationClock,
    SimulationClockChange,
    SimulationClockTick,
    UserRow,
)


class GlobalClockError(RuntimeError):
    """Base error for durable global-clock operations."""


class GlobalClockNotInitialized(GlobalClockError):
    """The schema migration did not initialize the singleton clock row."""


class GlobalClockLeaseLost(GlobalClockError):
    """The caller no longer owns the current durable coordinator lease."""


class GlobalClockTimeRegression(GlobalClockError):
    """The database clock moved backwards during a time-sensitive transaction."""


class GlobalClockBacklogPending(GlobalClockError):
    """A cadence change cannot pass unmaterialized boundaries."""


class GlobalClockNotAdministrator(GlobalClockError):
    """The requested cadence change has no authenticated administrator."""


@dataclass(frozen=True)
class GlobalClockLease:
    owner: str
    fencing_token: int
    lease_until_us: int


@dataclass(frozen=True)
class GlobalClockSnapshot:
    epoch_at_us: int
    interval_seconds: int
    next_tick_at_us: int
    next_tick_interval_seconds: int
    last_issued_sequence: int
    lease_owner: str | None
    lease_until_us: int | None
    fencing_token: int


@dataclass(frozen=True)
class IssuedGlobalTick:
    sequence: int
    scheduled_at_us: int
    issued_at_us: int
    schedule_interval_seconds: int


@dataclass(frozen=True)
class CadenceChange:
    old_interval_seconds: int
    new_interval_seconds: int
    effective_after_sequence: int
    effective_at_us: int
    changed: bool


class GlobalClockService:
    """Transactional service for the singleton global clock.

    The database is the sole time source. SQLite writes use BEGIN IMMEDIATE;
    PostgreSQL uses SELECT ... FOR UPDATE. No in-process lock is authoritative.
    """

    def __init__(self, session_factory: Callable):
        self.session_factory = session_factory
        # The durable singleton row is initialized by ensure_schema();
        # cadence defaults belong to the database schema, not this service.

    @staticmethod
    def _validate_positive_int(value: int, name: str) -> None:
        # bool is an int subclass; accepting True as one second is a bug.
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")

    @staticmethod
    def _validate_fencing_token(value: int) -> None:
        if type(value) is not int or value <= 0:
            raise ValueError("fencing_token must be a positive integer")

    @staticmethod
    def _rollback_after_error(session) -> None:
        """Best-effort cleanup without masking the original transaction error.

        A failure reported after COMMIT may arrive when SQLAlchemy has already
        closed the transaction. In that case rollback itself raises; preserve
        the original exception so callers can treat the outcome as ambiguous
        and safely retry against the durable cursor.
        """
        try:
            session.rollback()
        except Exception:
            # The transaction may already be committed or otherwise closed.
            # Session.close() in the caller's finally block still releases it.
            pass

    @staticmethod
    def _begin_serialized(session) -> None:
        if session.get_bind().dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))

    @staticmethod
    def _database_now_us(session) -> int:
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            value = session.scalar(text(
                "SELECT CAST(strftime('%s', 'now') AS BIGINT) * 1000000 + "
                "CAST(substr(strftime('%f', 'now'), 4, 3) AS BIGINT) * 1000"
            ))
        elif dialect == "postgresql":
            value = session.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            ))
        else:
            raise RuntimeError(
                f"global clock does not support database dialect {dialect!r}"
            )
        if value is None:
            raise RuntimeError("database did not return a UTC clock value")
        return int(value)

    def _locked_clock(self, session) -> SimulationClock:
        statement = (
            select(SimulationClock)
            .where(SimulationClock.id == 1)
            .with_for_update()
        )
        clock = session.execute(statement).scalar_one_or_none()
        if clock is None:
            raise GlobalClockNotInitialized(
                "simulation_clock singleton missing; run ensure_schema() first"
            )
        return clock

    @staticmethod
    def _snapshot(clock: SimulationClock) -> GlobalClockSnapshot:
        return GlobalClockSnapshot(
            epoch_at_us=int(clock.epoch_at_us),
            interval_seconds=int(clock.interval_seconds),
            next_tick_at_us=int(clock.next_tick_at_us),
            next_tick_interval_seconds=int(clock.next_tick_interval_seconds),
            last_issued_sequence=int(clock.last_issued_sequence),
            lease_owner=clock.lease_owner,
            lease_until_us=(
                int(clock.lease_until_us)
                if clock.lease_until_us is not None else None
            ),
            fencing_token=int(clock.fencing_token),
        )

    def snapshot(self) -> GlobalClockSnapshot:
        with self.session_factory() as session:
            clock = session.get(SimulationClock, 1)
            if clock is None:
                raise GlobalClockNotInitialized(
                    "simulation_clock singleton missing; run ensure_schema() first"
                )
            return self._snapshot(clock)

    def acquire_lease(
        self, owner: str | None = None, *, lease_seconds: int = 15
    ) -> GlobalClockLease | None:
        """Acquire an expired/free lease or renew the same live owner.

        A new owner (including the same owner after expiry) increments the
        durable fencing token. A competing live owner receives None.
        """
        self._validate_positive_int(lease_seconds, "lease_seconds")
        if owner is None:
            owner = str(uuid4())
        if not isinstance(owner, str) or not owner.strip() or len(owner) > 36:
            raise ValueError("owner must be a non-empty identifier of at most 36 chars")

        session = self.session_factory()
        try:
            self._begin_serialized(session)
            clock = self._locked_clock(session)
            # Anchor the decision to DB time only after obtaining the
            # singleton row lock. Re-read immediately before mutating the row:
            # lock waits or transaction work must not let us renew an owner
            # whose lease expired while this acquisition was in progress.
            decision_now_us = self._database_now_us(session)
            commit_now_us = self._database_now_us(session)
            if commit_now_us < decision_now_us:
                raise GlobalClockTimeRegression(
                    "database clock moved backwards during lease acquisition"
                )
            old_owner = clock.lease_owner
            old_lease_until = (
                int(clock.lease_until_us)
                if clock.lease_until_us is not None else None
            )
            old_lease_is_live = (
                old_owner is not None
                and old_lease_until is not None
                and old_lease_until > commit_now_us
            )
            if old_lease_is_live and old_owner != owner:
                session.rollback()
                return None
            if not (old_lease_is_live and old_owner == owner):
                clock.fencing_token = int(clock.fencing_token) + 1
            clock.lease_owner = owner
            clock.lease_until_us = commit_now_us + lease_seconds * 1_000_000
            clock.updated_at_us = commit_now_us
            token = int(clock.fencing_token)
            lease_until_us = int(clock.lease_until_us)
            session.commit()
            return GlobalClockLease(owner, token, lease_until_us)
        except BaseException:
            self._rollback_after_error(session)
            raise
        finally:
            session.close()

    def renew_lease(
        self, owner: str, fencing_token: int, *, lease_seconds: int = 15
    ) -> GlobalClockLease:
        self._validate_positive_int(lease_seconds, "lease_seconds")
        self._validate_fencing_token(fencing_token)
        session = self.session_factory()
        try:
            self._begin_serialized(session)
            clock = self._locked_clock(session)
            now_us = self._database_now_us(session)
            if (
                clock.lease_owner != owner
                or int(clock.fencing_token) != fencing_token
                or clock.lease_until_us is None
                or int(clock.lease_until_us) <= now_us
            ):
                raise GlobalClockLeaseLost("cannot renew an expired or superseded lease")
            # Renewal is valid only if the existing lease is still live
            # immediately before commit. Never revive an expired lease with
            # the same fencing token after a slow transaction.
            commit_now_us = self._database_now_us(session)
            if commit_now_us < now_us:
                raise GlobalClockTimeRegression(
                    "database clock moved backwards during lease renewal"
                )
            if int(clock.lease_until_us) <= commit_now_us:
                raise GlobalClockLeaseLost(
                    "lease expired before renewal could commit"
                )
            clock.lease_until_us = commit_now_us + lease_seconds * 1_000_000
            clock.updated_at_us = commit_now_us
            lease_until_us = int(clock.lease_until_us)
            session.commit()
            return GlobalClockLease(owner, fencing_token, lease_until_us)
        except BaseException:
            self._rollback_after_error(session)
            raise
        finally:
            session.close()

    def release_lease(self, owner: str, fencing_token: int) -> bool:
        """Release only the exact current owner/token pair; stale release is inert."""
        self._validate_fencing_token(fencing_token)
        session = self.session_factory()
        try:
            self._begin_serialized(session)
            clock = self._locked_clock(session)
            if (
                clock.lease_owner != owner
                or int(clock.fencing_token) != fencing_token
            ):
                session.rollback()
                return False
            now_us = self._database_now_us(session)
            clock.lease_owner = None
            clock.lease_until_us = None
            clock.updated_at_us = now_us
            session.commit()
            return True
        except BaseException:
            self._rollback_after_error(session)
            raise
        finally:
            session.close()

    def issue_due_ticks(
        self,
        owner: str,
        fencing_token: int,
        *,
        batch_size: int = 500,
    ) -> list[IssuedGlobalTick]:
        """Materialize a bounded contiguous batch of every currently due tick."""
        self._validate_positive_int(batch_size, "batch_size")
        self._validate_fencing_token(fencing_token)
        session = self.session_factory()
        try:
            self._begin_serialized(session)
            clock = self._locked_clock(session)
            now_us = self._database_now_us(session)
            if (
                clock.lease_owner != owner
                or int(clock.fencing_token) != fencing_token
                or clock.lease_until_us is None
                or int(clock.lease_until_us) <= now_us
            ):
                raise GlobalClockLeaseLost("only the current live leader may issue ticks")

            issued: list[IssuedGlobalTick] = []
            next_at = int(clock.next_tick_at_us)
            next_interval = int(clock.next_tick_interval_seconds)
            interval = int(clock.interval_seconds)
            sequence = int(clock.last_issued_sequence)

            while next_at <= now_us and len(issued) < batch_size:
                sequence += 1
                session.add(SimulationClockTick(
                    sequence=sequence,
                    scheduled_at_us=next_at,
                    issued_at_us=now_us,
                    schedule_interval_seconds=next_interval,
                ))
                issued.append(IssuedGlobalTick(
                    sequence=sequence,
                    scheduled_at_us=next_at,
                    issued_at_us=now_us,
                    schedule_interval_seconds=next_interval,
                ))
                next_at += interval * 1_000_000
                next_interval = interval

            if issued:
                clock.last_issued_sequence = sequence
                clock.next_tick_at_us = next_at
                clock.next_tick_interval_seconds = next_interval
                clock.updated_at_us = now_us

                # The row lock prevents a successor from taking over while
                # this transaction is open, but it does not extend the lease.
                # Recheck DB time immediately before commit so a long batch
                # cannot publish ticks after its leadership lease expired.
                commit_now_us = self._database_now_us(session)
                if commit_now_us < now_us:
                    raise GlobalClockTimeRegression(
                        "database clock moved backwards during tick issuance"
                    )
                if (
                    clock.lease_owner != owner
                    or int(clock.fencing_token) != fencing_token
                    or clock.lease_until_us is None
                    or int(clock.lease_until_us) <= commit_now_us
                ):
                    raise GlobalClockLeaseLost(
                        "leader lease expired before global ticks could commit"
                    )

            session.commit()
            return issued
        except BaseException:
            self._rollback_after_error(session)
            raise
        finally:
            session.close()

    def change_interval(
        self,
        *,
        admin_user_id: int,
        new_interval_seconds: int,
        reason: str,
    ) -> CadenceChange:
        """Persist an audited cadence change after the already-scheduled tick.

        The caller supplies the authenticated principal ID; this service also
        verifies the durable is_admin flag so route mistakes cannot bypass it.
        A due-but-not-yet-issued boundary blocks the change until materialized.
        """
        self._validate_positive_int(new_interval_seconds, "new_interval_seconds")
        if type(admin_user_id) is not int or admin_user_id <= 0:
            raise GlobalClockNotAdministrator("administrator identity is required")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must not be empty")

        session = self.session_factory()
        try:
            self._begin_serialized(session)
            clock = self._locked_clock(session)
            # Keep the runtime role's column-level grant minimal: loading the
            # full ORM entity would SELECT password and profile columns too.
            is_admin = session.execute(
                select(UserRow.is_admin).where(UserRow.id == admin_user_id)
            ).scalar_one_or_none()
            if is_admin is None or not bool(is_admin):
                raise GlobalClockNotAdministrator("administrator privileges required")

            now_us = self._database_now_us(session)
            if int(clock.next_tick_at_us) <= now_us:
                raise GlobalClockBacklogPending(
                    "materialize all due global ticks before changing cadence"
                )

            old_interval = int(clock.interval_seconds)
            effective_after = int(clock.last_issued_sequence) + 1
            effective_at = int(clock.next_tick_at_us)
            if old_interval == new_interval_seconds:
                session.rollback()
                return CadenceChange(
                    old_interval, new_interval_seconds,
                    effective_after, effective_at, False,
                )

            session.add(SimulationClockChange(
                admin_user_id=admin_user_id,
                requested_at_us=now_us,
                old_interval_seconds=old_interval,
                new_interval_seconds=new_interval_seconds,
                effective_after_sequence=effective_after,
                effective_at_us=effective_at,
                reason=reason.strip(),
            ))
            # Preserve the already-scheduled boundary and the interval that
            # produced it. The new interval applies only after that tick.
            clock.interval_seconds = new_interval_seconds
            clock.updated_at_us = now_us
            session.commit()
            return CadenceChange(
                old_interval, new_interval_seconds,
                effective_after, effective_at, True,
            )
        except BaseException:
            self._rollback_after_error(session)
            raise
        finally:
            session.close()
