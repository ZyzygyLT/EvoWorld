"""Database models for the worldsim server (worlds, predictions, chat).

.. autofunction:: ensure_schema
.. autofunction:: _ensure_challenge_participants_constraints
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import (BigInteger, CheckConstraint, Column, DateTime, Float, ForeignKey, ForeignKeyConstraint, Index, Integer, LargeBinary, String, Text, UniqueConstraint, create_engine, event, inspect, text)
from sqlalchemy.orm import DeclarativeBase, sessionmaker


_schema_logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


class WorldRow(Base):
    __tablename__ = "worlds"

    id = Column(Integer, primary_key=True, autoincrement=True)
    seed = Column(Integer, index=True)
    width = Column(Integer)
    height = Column(Integer)
    months_simulated = Column(Integer)
    land_pct = Column(Float)
    state_json = Column(Text)  # full engine_to_dict snapshot
    created_at = Column(String)
    name = Column(String, default="")
    mode = Column(String, default="single")  # single | league
    season_years = Column(Integer, default=300)  # league: champion at N years
    season_over = Column(Integer, default=0)  # bool flag once the season ends
    enabled_races_json = Column(String, default="")  # JSON list, "" = all
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    sea_level = Column(Float, default=0.2)  # ocean threshold used at generation
    status = Column(String(20), nullable=False, default="running", server_default="running")
    last_checkpoint_at = Column(String, nullable=True)
    checkpoint_count = Column(Integer, nullable=False, default=0, server_default="0")
    visibility = Column(String(7), nullable=False, default="private", server_default="private")
    next_operation_sequence = Column(Integer, nullable=False, default=1, server_default="1")
    deleted_at = Column(DateTime, nullable=True)  # NULL: mundo activo; timestamp: eliminado lógicamente

    __table_args__ = (CheckConstraint("visibility IN ('private', 'public')", name="ck_worlds_visibility"),)


class ClaimRow(Base):
    """Dynasty League: a user claims ONE kingdom in a world."""

    __tablename__ = "claims"

    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, ForeignKey("worlds.id"), index=True)
    kingdom_id = Column(Integer)
    user_token = Column(String, index=True)
    user_name = Column(String)
    month = Column(Integer)  # when the claim was sealed (scoring starts here)
    points = Column(Integer, default=0)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)


class PredictionRow(Base):
    __tablename__ = "predictions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, ForeignKey("worlds.id"), index=True)
    user_token = Column(String, index=True)
    user_name = Column(String)
    kind = Column(String)  # war_victory | era_reach | collapse | rebellion_any | ...
    params_json = Column(String)  # {"kingdom": 0, "era": 2, ...}
    month = Column(Integer)  # month when the prophecy was sealed
    deadline_months = Column(Integer)
    status = Column(String, default="pending")  # pending|won|lost|expired
    points = Column(Integer, default=0)
    resolved_month = Column(Integer, nullable=True)
    resolved_text = Column(String, nullable=True)


class ChatRow(Base):
    __tablename__ = "chat"

    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, ForeignKey("worlds.id"), index=True)
    user_token = Column(String)
    user_name = Column(String)
    text = Column(String)
    month = Column(Integer)  # in-world month when it was said


class UserRow(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, index=True)
    pw_hash = Column(String)  # pbkdf2-sha256(salt, password), hex
    created_at = Column(String)
    is_admin = Column(Integer, nullable=False, default=0, server_default="0")


class SessionRow(Base):
    __tablename__ = "sessions"

    token = Column(String, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    created_at = Column(String)


# Challenge row types (CONTRACTS §17, DEC-F7D)
# These are re-exported from worldsim.server.db so tests can import them


class ChallengeRow(Base):
    __tablename__ = "challenges"
    __table_args__ = (
        CheckConstraint(
            "state IN ('draft','published','enrollment_open','enrollment_closed',"
            "'preparing','running','completed','canceled','disputed','resolved','invalidated')",
            name="ck_challenge_state",
        ),
        ForeignKeyConstraint(
            ["organizer_user_id"], ["users.id"], ondelete="RESTRICT",
            name="fk_challenges_organizer",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    organizer_user_id = Column(Integer, nullable=False)
    name = Column(String, nullable=False)
    config_json = Column(Text, nullable=False)
    rules_version = Column(String, nullable=False)
    duration_ticks = Column(Integer, nullable=False)
    state = Column(String(32), nullable=False, default="draft", server_default="draft")
    created_at = Column(String, nullable=False)
    closed_at = Column(String, nullable=True)
    completed_at = Column(String, nullable=True)


class ChallengeParticipantRow(Base):
    __tablename__ = "challenge_participants"
    __table_args__ = (
        UniqueConstraint("challenge_id", "user_id", name="uq_challenge_participant_user"),
        UniqueConstraint("world_id", name="uq_challenge_participant_world"),
        CheckConstraint(
            "state IN ('inscrito','preparando','ejecutando','finalizado','abandonado')",
            name="ck_challenge_participant_state",
        ),
        CheckConstraint(
            "result_status IS NULL OR result_status IN "
            "('calculated','persisted','verified','confirmed','disputed','invalidated')",
            name="ck_challenge_participant_result_status",
        ),
        CheckConstraint(
            "result_verified IN (0, 1)",
            name="ck_challenge_participant_result_verified",
        ),
        CheckConstraint(
            "result_verified = CASE WHEN result_status IN ('verified','confirmed') THEN 1 ELSE 0 END",
            name="ck_challenge_participant_result_verified_sync",
        ),
        ForeignKeyConstraint(["challenge_id"], ["challenges.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["world_id"], ["worlds.id"]),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    challenge_id = Column(Integer, nullable=False)
    user_id = Column(Integer, nullable=False)
    world_id = Column(Integer, nullable=True)
    public_alias = Column(String, nullable=False)
    state = Column(String(32), nullable=False, default="inscrito", server_default="inscrito")
    joined_at = Column(String, nullable=False)
    result_json = Column(Text, nullable=True)
    result_status = Column(String(32), nullable=True)
    result_verified = Column(Integer, nullable=False, default=0, server_default="0")


class ChallengeOperationRow(Base):
    __tablename__ = "challenge_operations"
    __table_args__ = (
        UniqueConstraint(
            "challenge_id", "actor_user_id", "client_idempotency_key",
            name="uq_challenge_operation_idem",
        ),
        ForeignKeyConstraint(["challenge_id"], ["challenges.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    challenge_id = Column(Integer, nullable=False)
    operation = Column(String(32), nullable=False)
    actor_user_id = Column(Integer, nullable=False)
    client_idempotency_key = Column(String(64), nullable=False)
    request_hash = Column(String(64), nullable=False)
    outcome = Column(String(32), nullable=True)
    created_at = Column(String, nullable=False)


class ChallengeCreationRequestRow(Base):
    __tablename__ = "challenge_creation_requests"
    __table_args__ = (
        UniqueConstraint(
            "actor_user_id", "client_idempotency_key",
            name="uq_challenge_creation_actor_key",
        ),
        UniqueConstraint("challenge_id", name="uq_challenge_creation_challenge"),
        ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        ForeignKeyConstraint(["challenge_id"], ["challenges.id"]),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    actor_user_id = Column(Integer, nullable=False)
    client_idempotency_key = Column(String(64), nullable=False)
    request_hash = Column(String(64), nullable=False)
    challenge_id = Column(Integer, nullable=False)
    created_at = Column(String, nullable=False)



class WorldOperation(Base):
    __tablename__ = "world_operations"
    __table_args__ = (
        UniqueConstraint("world_id", "operation_id", name="uq_world_operation_id"),
        UniqueConstraint("world_id", "operation_sequence", name="uq_world_operation_sequence"),
        UniqueConstraint("world_id", "requesting_user_id", "client_idempotency_key", name="uq_world_operation_idempotency"),
        CheckConstraint("status IN ('pending','executing','confirmed','blocked','failed','canceled')", name="ck_world_operation_status"),
        CheckConstraint("continuity_state IN ('active','blocked','released')", name="ck_world_operation_continuity"),
        CheckConstraint("((status = 'confirmed' AND continuity_state = 'active') OR (status IN ('pending','executing','blocked') AND continuity_state = 'active') OR (status IN ('failed','canceled') AND continuity_state IN ('blocked','released')))", name="ck_world_operation_status_continuity"),
        Index("ix_world_operations_world_id", "world_id"),
        ForeignKeyConstraint(["world_id"], ["worlds.id"], ondelete="CASCADE"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, nullable=False)
    operation_id = Column(String(64), nullable=False)
    operation_sequence = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False)
    continuity_state = Column(String(20), nullable=False)
    created_at = Column(String, nullable=False)
    confirmed_at = Column(String, nullable=True)
    requesting_user_id = Column(Integer, nullable=False)
    client_idempotency_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    engine_version = Column(String(32), nullable=True, default="1.0")
    checkpoint_id = Column(Integer, ForeignKey("world_checkpoints.id"), nullable=True)
    payload_ref = Column(Text, nullable=True)
    rng_state_ref = Column(Text, nullable=True)
    recovery_state = Column(Text, nullable=True)
    initial_checkpoint_id = Column(Integer, ForeignKey("world_checkpoints.id"), nullable=True)
    recovery_attempt_id = Column(String(36), nullable=True)
    recovery_generation = Column(Integer, nullable=False, default=0, server_default="0")


class WorldEvent(Base):
    __tablename__ = "world_events"
    __table_args__ = (
        ForeignKeyConstraint(["world_id"], ["worlds.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["world_id", "operation_id"], ["world_operations.world_id", "world_operations.operation_id"], ondelete="CASCADE", name="fk_world_event_operation"),
        UniqueConstraint("world_id", "operation_id", "position", name="uq_world_event_operation_position"),
        CheckConstraint("position >= 0", name="ck_world_event_position"),
        Index("ix_world_events_world_sequence", "world_id", "operation_sequence"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, nullable=False)
    operation_id = Column(String(64), nullable=False)
    operation_sequence = Column(Integer, nullable=False)
    position = Column(Integer, nullable=False)
    month = Column(Integer, nullable=False)
    event_type = Column(String, nullable=False)
    event_text = Column(String, nullable=False)
    kingdom_ids = Column(Text, nullable=False)
    event_params = Column(Text, nullable=False)
    msg_key = Column(String, nullable=False)
    created_at = Column(String, nullable=False)


class OperationResolution(Base):
    __tablename__ = "operation_resolutions"
    __table_args__ = (
        ForeignKeyConstraint(["world_id"], ["worlds.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["world_id", "operation_id"], ["world_operations.world_id", "world_operations.operation_id"], ondelete="CASCADE", name="fk_operation_resolution_operation"),
        UniqueConstraint("world_id", "operation_id", "idempotency_key", name="uq_operation_resolution_idempotency"),
        CheckConstraint("resolution_type IN ('confirmed_no_effects','continue_with_gap','remain_blocked')", name="ck_operation_resolution_type"),
        Index("ix_operation_resolutions_world_id", "world_id"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, nullable=False)
    operation_id = Column(String(64), nullable=False)
    operation_sequence = Column(Integer, nullable=False)
    admin_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    resolution_type = Column(String(32), nullable=False)
    reason = Column(Text, nullable=False)
    evidence_refs = Column(Text, nullable=True)
    resolution_version = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(String, nullable=False)
    idempotency_key = Column(String(128), nullable=False)


class WorldCheckpoint(Base):
    __tablename__ = "world_checkpoints"
    __table_args__ = (
        UniqueConstraint("world_id", "sequence", name="uq_world_checkpoint_seq"),
        ForeignKeyConstraint(["world_id"], ["worlds.id"], ondelete="CASCADE"),
        Index("ix_world_checkpoints_world_id", "world_id"),
        Index("ix_world_checkpoints_world_month", "world_id", "month"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, nullable=False)
    sequence = Column(Integer, nullable=False)
    month = Column(Integer, nullable=False)
    checkpoint_type = Column(String(20), nullable=False)
    payload = Column(LargeBinary, nullable=False)
    checksum = Column(String(64), nullable=False)
    created_at = Column(String, nullable=False)
    is_valid = Column(Integer, nullable=False, default=1, server_default="1")
    checkpoint_version = Column(Integer, nullable=False, default=2, server_default="2")


class SimulationClock(Base):
    """Durable singleton authority for global simulation time (F7-G.1)."""

    __tablename__ = "simulation_clock"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_simulation_clock_singleton"),
        CheckConstraint("interval_seconds > 0", name="ck_simulation_clock_interval"),
        CheckConstraint(
            "next_tick_interval_seconds > 0",
            name="ck_simulation_clock_next_interval",
        ),
        CheckConstraint(
            "last_issued_sequence >= 0",
            name="ck_simulation_clock_sequence",
        ),
        CheckConstraint("fencing_token >= 0", name="ck_simulation_clock_fence"),
    )

    id = Column(Integer, primary_key=True)
    epoch_at_us = Column(BigInteger, nullable=False)
    interval_seconds = Column(Integer, nullable=False)
    next_tick_at_us = Column(BigInteger, nullable=False)
    next_tick_interval_seconds = Column(Integer, nullable=False)
    last_issued_sequence = Column(BigInteger, nullable=False, default=0, server_default="0")
    lease_owner = Column(String(36), nullable=True)
    lease_until_us = Column(BigInteger, nullable=True)
    fencing_token = Column(BigInteger, nullable=False, default=0, server_default="0")
    updated_at_us = Column(BigInteger, nullable=False)


class SimulationClockTick(Base):
    """Immutable record of one issued global boundary."""

    __tablename__ = "simulation_clock_ticks"
    __table_args__ = (
        UniqueConstraint("scheduled_at_us", name="uq_simulation_clock_tick_boundary"),
        CheckConstraint("sequence > 0", name="ck_simulation_clock_tick_sequence"),
        CheckConstraint(
            "schedule_interval_seconds > 0",
            name="ck_simulation_clock_tick_interval",
        ),
    )

    sequence = Column(BigInteger, primary_key=True)
    scheduled_at_us = Column(BigInteger, nullable=False)
    issued_at_us = Column(BigInteger, nullable=False)
    schedule_interval_seconds = Column(Integer, nullable=False)


class SimulationClockChange(Base):
    """Append-only audit record for an administrative cadence change."""

    __tablename__ = "simulation_clock_changes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["admin_user_id"], ["users.id"],
            name="fk_simulation_clock_change_admin",
        ),
        CheckConstraint(
            "old_interval_seconds > 0 AND new_interval_seconds > 0",
            name="ck_simulation_clock_change_intervals",
        ),
        CheckConstraint(
            "effective_after_sequence >= 0",
            name="ck_simulation_clock_change_sequence",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    admin_user_id = Column(Integer, nullable=False)
    requested_at_us = Column(BigInteger, nullable=False)
    old_interval_seconds = Column(Integer, nullable=False)
    new_interval_seconds = Column(Integer, nullable=False)
    effective_after_sequence = Column(BigInteger, nullable=False)
    effective_at_us = Column(BigInteger, nullable=False)
    reason = Column(Text, nullable=False)


class WorldHighlight(Base):
    """Auditable grant/revocation history for a world's featured status."""

    __tablename__ = "world_highlights"
    __table_args__ = (
        CheckConstraint("is_active IN (0, 1)", name="ck_world_highlights_is_active"),
        ForeignKeyConstraint(
            ["world_id"], ["worlds.id"], ondelete="RESTRICT",
            name="fk_world_highlights_world",
        ),
        Index("ix_world_highlights_world_id", "world_id"),
        Index(
            "uq_world_highlights_active",
            "world_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active = 1"),
        ),
        Index(
            "ix_world_highlights_active_expiry",
            "is_active",
            "expires_at",
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active = 1"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    world_id = Column(Integer, nullable=False)
    admin_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    granted_at = Column(String, nullable=False)
    expires_at = Column(String, nullable=True)
    reason = Column(Text, nullable=False)
    is_active = Column(Integer, nullable=False, default=1, server_default="1")
    revoked_at = Column(String, nullable=True)
    revoked_by_admin_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)



# Persistence: sqlite by default; set WORLDSIM_DB to any SQLAlchemy URL to
# switch (e.g. postgresql+psycopg://user:pass@host/worldsim for PostgreSQL).
_DB_URL = os.environ.get("WORLDSIM_DB")
if _DB_URL:
    engine_db = create_engine(_DB_URL, pool_pre_ping=True)
else:
    DB_PATH = Path(__file__).resolve().parent / "worlds.db"
    engine_db = create_engine(
        f"sqlite:///{DB_PATH}",
        connect_args={"check_same_thread": False},
    )

SessionLocal = sessionmaker(bind=engine_db)
logger = None  # type: ignore

_F7C_TABLES = ("world_operations", "world_events", "operation_resolutions")
_F7C_REQUIRED_COLUMNS = {
    "world_operations": {"world_id", "operation_id", "operation_sequence", "status", "continuity_state", "created_at", "confirmed_at", "requesting_user_id", "client_idempotency_key", "request_hash", "engine_version", "checkpoint_id", "payload_ref", "rng_state_ref", "recovery_state", "initial_checkpoint_id", "recovery_attempt_id", "recovery_generation"},
    "world_events": {"world_id", "operation_id", "operation_sequence", "position", "month", "event_type", "event_text", "kingdom_ids", "event_params", "msg_key", "created_at"},
    "operation_resolutions": {"world_id", "operation_id", "operation_sequence", "admin_user_id", "resolution_type", "reason", "evidence_refs", "resolution_version", "created_at", "idempotency_key"},
}


def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def _configure_engine(target_engine) -> None:
    if target_engine.dialect.name == "sqlite" and not event.contains(target_engine, "connect", _enable_sqlite_foreign_keys):
        event.listen(target_engine, "connect", _enable_sqlite_foreign_keys)


def _replace_empty_legacy_f7c_tables(conn) -> None:
    """Replace obsolete F7-C tables only after proving the complete family empty."""
    inspector = inspect(conn)
    existing = set(inspector.get_table_names())
    obsolete = any(
        table in existing
        and not required.issubset({c["name"] for c in inspector.get_columns(table)})
        for table, required in _F7C_REQUIRED_COLUMNS.items()
    )
    if not obsolete:
        return

    counts = {
        table: int(conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
        if table in existing else 0
        for table in _F7C_TABLES
    }
    if any(counts.values()):
        raise RuntimeError(
            "Cannot migrate legacy F7-C schema: historical rows exist; "
            f"refusing destructive replacement (counts={counts})"
        )

    for table in ("world_events", "operation_resolutions", "world_operations"):
        if table in existing:
            conn.execute(text(f'DROP TABLE "{table}"'))



_F7D_TABLES = (
    "challenges",
    "challenge_participants",
    "challenge_operations",
    "challenge_creation_requests",
)
_F7D_REQUIRED_COLUMNS = {
    "challenges": {
        "id", "organizer_user_id", "name", "config_json", "rules_version",
        "duration_ticks", "state", "created_at", "closed_at", "completed_at",
    },
    "challenge_participants": {
        "id", "challenge_id", "user_id", "world_id", "public_alias", "state",
        "joined_at", "result_json", "result_status", "result_verified",
    },
    "challenge_operations": {
        "id", "challenge_id", "operation", "actor_user_id",
        "client_idempotency_key", "request_hash", "outcome", "created_at",
    },
    "challenge_creation_requests": {
        "id", "actor_user_id", "client_idempotency_key", "request_hash",
        "challenge_id", "created_at",
    },
}
_F7D_REQUIRED_CHECKS = {
    "challenges": {"ck_challenge_state"},
    "challenge_participants": {
        "ck_challenge_participant_state",
        "ck_challenge_participant_result_status",
        "ck_challenge_participant_result_verified",
        "ck_challenge_participant_result_verified_sync",
    },
    "challenge_operations": set(),
    "challenge_creation_requests": set(),
}
_F7D_REQUIRED_UNIQUES = {
    "challenges": set(),
    "challenge_participants": {
        frozenset(("challenge_id", "user_id")),
        frozenset(("world_id",)),
    },
    "challenge_operations": {
        frozenset(("challenge_id", "actor_user_id", "client_idempotency_key")),
    },
    "challenge_creation_requests": {
        frozenset(("actor_user_id", "client_idempotency_key")),
        frozenset(("challenge_id",)),
    },
}
_F7D_REQUIRED_FKS = {
    "challenges": {("organizer_user_id", "users", "RESTRICT")},
    "challenge_participants": {
        ("challenge_id", "challenges", "CASCADE"),
        ("user_id", "users", "CASCADE"),
        ("world_id", "worlds", "NO ACTION"),
    },
    "challenge_operations": {
        ("challenge_id", "challenges", "CASCADE"),
        ("actor_user_id", "users", "NO ACTION"),
    },
    "challenge_creation_requests": {
        ("actor_user_id", "users", "NO ACTION"),
        ("challenge_id", "challenges", "NO ACTION"),
    },
}


def _f7d_schema_is_current(conn, table: str) -> bool:
    inspector = inspect(conn)
    columns = inspector.get_columns(table)
    if {column["name"] for column in columns} != _F7D_REQUIRED_COLUMNS[table]:
        return False

    by_name = {column["name"]: column for column in columns}
    required_not_null = {
        "challenges": {
            "organizer_user_id", "name", "config_json", "rules_version",
            "duration_ticks", "state", "created_at",
        },
        "challenge_participants": {
            "challenge_id", "user_id", "public_alias", "state", "joined_at",
            "result_verified",
        },
        "challenge_operations": {
            "challenge_id", "operation", "actor_user_id",
            "client_idempotency_key", "request_hash", "created_at",
        },
        "challenge_creation_requests": {
            "actor_user_id", "client_idempotency_key", "request_hash",
            "challenge_id", "created_at",
        },
    }[table]
    if any(by_name[name]["nullable"] for name in required_not_null):
        return False

    required_nullable = {
        "challenges": {"closed_at", "completed_at"},
        "challenge_participants": {"world_id", "result_json", "result_status"},
        "challenge_operations": {"outcome"},
        "challenge_creation_requests": set(),
    }[table]
    if any(not by_name[name]["nullable"] for name in required_nullable):
        return False

    check_names = {
        item.get("name") for item in inspector.get_check_constraints(table)
    }
    if not _F7D_REQUIRED_CHECKS[table].issubset(check_names):
        return False

    unique_columns = {
        frozenset(item["column_names"])
        for item in inspector.get_unique_constraints(table)
        if item.get("column_names")
    }
    if not _F7D_REQUIRED_UNIQUES[table].issubset(unique_columns):
        return False

    foreign_keys = set()
    for item in inspector.get_foreign_keys(table):
        constrained = item.get("constrained_columns") or []
        referred = item.get("referred_table")
        options = item.get("options") or {}
        ondelete = (options.get("ondelete") or "NO ACTION").upper()
        if len(constrained) == 1 and referred:
            foreign_keys.add((constrained[0], referred, ondelete))
    return _F7D_REQUIRED_FKS[table].issubset(foreign_keys)


def _replace_empty_legacy_f7d_tables(conn) -> None:
    """Rebuild only an empty/incompatible F7-D table family; never discard rows."""
    inspector = inspect(conn)
    existing = set(inspector.get_table_names())
    incompatible = any(
        table in existing and not _f7d_schema_is_current(conn, table)
        for table in _F7D_TABLES
    )
    if not incompatible:
        return

    counts = {
        table: int(conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
        if table in existing else 0
        for table in _F7D_TABLES
    }
    if any(counts.values()):
        raise RuntimeError(
            "Cannot migrate incompatible F7-D schema: historical rows exist; "
            f"refusing destructive replacement (counts={counts})"
        )

    # Children first; all four tables were proven empty before any DDL.
    for table in (
        "challenge_operations",
        "challenge_participants",
        "challenge_creation_requests",
        "challenges",
    ):
        if table in existing:
            conn.execute(text(f'DROP TABLE "{table}"'))

def ensure_schema(target_engine=None) -> None:
    """Create and explicitly migrate schema (DEC02; no import-time side effects).

    Existing worlds are not rebuilt. Legacy F7-C tables are replaced only
    when every affected table is empty. DDL and data changes are transactional
    on SQLite and PostgreSQL.
    """
    target = target_engine or engine_db
    _configure_engine(target)

    dialect = target.dialect.name
    if dialect not in ("sqlite", "postgresql"):
        Base.metadata.create_all(target)
        return

    with target.begin() as conn:
        if dialect == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            # Serialize schema inspection and migration across app instances.
            conn.execute(text("SELECT pg_advisory_xact_lock(734821037)"))

        _replace_empty_legacy_f7c_tables(conn)
        _replace_empty_legacy_f7d_tables(conn)
        Base.metadata.create_all(conn)

        # F7-G.1 history is append-only at the database boundary, not merely
        # by convention in GlobalClockService. TRUNCATE/DROP remain explicit
        # administrative maintenance operations and are outside normal service
        # permissions.
        if dialect == "sqlite":
            for table in ("simulation_clock_ticks", "simulation_clock_changes"):
                trigger_base = table.replace("simulation_clock_", "")
                conn.exec_driver_sql(
                    f"CREATE TRIGGER IF NOT EXISTS trg_{trigger_base}_no_update "
                    f"BEFORE UPDATE ON {table} BEGIN "
                    "SELECT RAISE(ABORT, 'global clock history is append-only'); END"
                )
                conn.exec_driver_sql(
                    f"CREATE TRIGGER IF NOT EXISTS trg_{trigger_base}_no_delete "
                    f"BEFORE DELETE ON {table} BEGIN "
                    "SELECT RAISE(ABORT, 'global clock history is append-only'); END"
                )
        else:
            conn.exec_driver_sql(
                "CREATE OR REPLACE FUNCTION worldsim_reject_clock_history_mutation() "
                "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                "RAISE EXCEPTION 'global clock history is append-only'; END; $$"
            )
            for table in ("simulation_clock_ticks", "simulation_clock_changes"):
                trigger_base = table.replace("simulation_clock_", "")
                conn.exec_driver_sql(
                    f"DROP TRIGGER IF EXISTS trg_{trigger_base}_append_only ON {table}"
                )
                conn.exec_driver_sql(
                    f"CREATE TRIGGER trg_{trigger_base}_append_only "
                    f"BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW "
                    "EXECUTE FUNCTION worldsim_reject_clock_history_mutation()"
                )

        # F7-G.1: initialize the global clock exactly once. Existing clock
        # state is never reset by a later startup or schema migration.
        if dialect == "sqlite":
            clock_now_us = conn.scalar(text(
                "SELECT CAST(strftime('%s', 'now') AS BIGINT) * 1000000 + "
                "CAST(substr(strftime('%f', 'now'), 4, 3) AS BIGINT) * 1000"
            ))
        else:
            clock_now_us = conn.scalar(text(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp()) * 1000000)::BIGINT"
            ))
        conn.execute(text(
            "INSERT INTO simulation_clock ("
            "id, epoch_at_us, interval_seconds, next_tick_at_us, "
            "next_tick_interval_seconds, last_issued_sequence, lease_owner, "
            "lease_until_us, fencing_token, updated_at_us"
            ") VALUES (1, :now_us, 60, :first_tick_us, 60, 0, NULL, NULL, 0, :now_us) "
            "ON CONFLICT (id) DO NOTHING"
        ), {
            "now_us": int(clock_now_us),
            "first_tick_us": int(clock_now_us) + 60_000_000,
        })

        user_columns = {
            c["name"]: c for c in inspect(conn).get_columns("users")
        }
        if "is_admin" not in user_columns:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0"
            ))

        columns = {
            c["name"]: c for c in inspect(conn).get_columns("worlds")
        }

        # create_all creates missing tables but does not alter existing ones,
        # so additive WorldRow migrations must be explicit here.
        if "owner_user_id" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN owner_user_id "
                "INTEGER REFERENCES users(id)"
            ))
            columns["owner_user_id"] = {"name": "owner_user_id"}

        if "sea_level" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN sea_level FLOAT DEFAULT 0.2"
            ))
            columns["sea_level"] = {"name": "sea_level"}

        if "status" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN status "
                "VARCHAR(20) NOT NULL DEFAULT 'running'"
            ))
            # Existing worlds predate durable status semantics. Keep them
            # explicitly legacy; the DDL default applies only to new rows.
            conn.execute(text("UPDATE worlds SET status = 'legacy'"))
            columns["status"] = {"name": "status"}
        else:
            conn.execute(text(
                "UPDATE worlds SET status = 'legacy' WHERE status IS NULL"
            ))

        if "last_checkpoint_at" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN last_checkpoint_at VARCHAR"
            ))
            columns["last_checkpoint_at"] = {"name": "last_checkpoint_at"}

        if "checkpoint_count" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN checkpoint_count "
                "INTEGER NOT NULL DEFAULT 0"
            ))
            columns["checkpoint_count"] = {"name": "checkpoint_count"}
        conn.execute(text(
            "UPDATE worlds SET checkpoint_count = 0 "
            "WHERE checkpoint_count IS NULL"
        ))

        if "visibility" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN visibility VARCHAR(7) "
                "NOT NULL DEFAULT 'private' "
                "CHECK (visibility IN ('private', 'public'))"
            ))
            # Existing worlds retain the pre-DEC20 public gallery; new rows
            # receive the private DDL default.
            conn.execute(text("UPDATE worlds SET visibility = 'public'"))
            columns["visibility"] = {"name": "visibility"}
        else:
            # Repair nullable legacy variants without ever failing open.
            repaired = conn.execute(text(
                "UPDATE worlds SET visibility = 'private' "
                "WHERE visibility IS NULL"
            ))
            if repaired.rowcount:
                _schema_logger.error(
                    "worlds.visibility: repaired %s NULL value(s) to private (fail-closed)",
                    repaired.rowcount,
                )

        if "deleted_at" not in columns:
            timestamp_type = (
                "DATETIME" if dialect == "sqlite"
                else "TIMESTAMP WITHOUT TIME ZONE"
            )
            conn.execute(text(
                f"ALTER TABLE worlds ADD COLUMN deleted_at {timestamp_type}"
            ))
            columns["deleted_at"] = {"name": "deleted_at"}

        if "next_operation_sequence" not in columns:
            conn.execute(text(
                "ALTER TABLE worlds ADD COLUMN "
                "next_operation_sequence INTEGER NOT NULL DEFAULT 1"
            ))
            columns["next_operation_sequence"] = {
                "name": "next_operation_sequence"
            }
        elif columns["next_operation_sequence"]["nullable"]:
            raise RuntimeError(
                "worlds.next_operation_sequence exists but is nullable; "
                "refusing an implicit schema rebuild or constraint change"
            )

        # Portable SQL. Never rewind a healthy counter.
        conn.execute(text(
            "UPDATE worlds SET next_operation_sequence = "
            "(SELECT COALESCE(MAX(operation_sequence), 0) + 1 "
            "FROM world_operations "
            "WHERE world_operations.world_id = worlds.id) "
            "WHERE next_operation_sequence <= "
            "(SELECT COALESCE(MAX(operation_sequence), 0) "
            "FROM world_operations "
            "WHERE world_operations.world_id = worlds.id)"
        ))

        if dialect == "sqlite":
            violations = conn.execute(
                text("PRAGMA foreign_key_check")
            ).fetchall()
            if violations:
                raise RuntimeError(
                    "Foreign-key violations after schema migration: "
                    f"{violations[:10]}"
                )
