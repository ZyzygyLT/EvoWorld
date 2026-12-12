"""PostgreSQL integration tests for the durable per-world operation lock."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import worldsim.server.db as db
from worldsim.server.db import WorldCheckpoint, WorldRow
from worldsim.server.operation_service import (
    OperationParams,
    OperationService,
    _begin_world_write,
)


@pytest.fixture(scope="module")
def postgres_operation_env():
    url = os.environ.get("WORLDSIM_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORLDSIM_TEST_POSTGRES_URL is not configured")

    admin_engine = create_engine(url, pool_pre_ping=True)
    schema = f"operation_lock_{uuid4().hex}"
    with admin_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

    engine = create_engine(
        admin_engine.url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_pre_ping=True,
        pool_size=8,
        max_overflow=8,
    )
    try:
        db.ensure_schema(engine)
        sessions = sessionmaker(bind=engine)
        service = OperationService(sessions, engine_version="1.0")

        def create_world(name: str) -> int:
            with sessions() as session:
                row = WorldRow(
                    seed=1,
                    width=64,
                    height=32,
                    months_simulated=0,
                    land_pct=50.0,
                    state_json="{}",
                    created_at="2026-01-01 00:00:00",
                    name=name,
                    visibility="private",
                )
                session.add(row)
                session.commit()
                return int(row.id)

        yield engine, sessions, service, create_world
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin_engine.dispose()


def _reserve(service: OperationService, world_id: int, key: str = "pg-lock"):
    return service.reserve_operation(
        world_id,
        0,
        key,
        OperationParams(
            world_id=world_id,
            operation_type="advance",
            months=1,
        ),
    )


def test_postgres_serializes_reservations_for_the_same_world(
    postgres_operation_env,
):
    _engine, sessions, service, create_world = postgres_operation_env
    world_id = create_world("same-world-lock")
    held = sessions()
    _begin_world_write(held, world_id)
    started = Event()

    def reserve():
        started.set()
        return _reserve(service, world_id)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reserve)
        assert started.wait(timeout=5)
        try:
            with pytest.raises(TimeoutError):
                future.result(timeout=0.2)
        finally:
            held.commit()
            held.close()

        result = future.result(timeout=5)

    assert result.operation.operation_sequence == 1


def test_postgres_rejects_reservation_for_logically_deleted_world(
    postgres_operation_env,
):
    _engine, sessions, service, create_world = postgres_operation_env
    world_id = create_world("deleted-world")
    with sessions() as session:
        session.execute(
            db.text("UPDATE worlds SET deleted_at = CURRENT_TIMESTAMP WHERE id = :w"),
            {"w": world_id},
        )
        session.commit()

    with pytest.raises(ValueError, match=f"World {world_id} does not exist"):
        _reserve(service, world_id, "after-delete")
    with sessions() as session:
        assert session.query(db.WorldOperation).filter_by(world_id=world_id).count() == 0


def test_postgres_locks_are_scoped_to_one_world(postgres_operation_env):
    _engine, sessions, service, create_world = postgres_operation_env
    locked_world = create_world("locked-world")
    independent_world = create_world("independent-world")
    held = sessions()
    _begin_world_write(held, locked_world)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                _reserve, service, independent_world, "independent-key"
            ).result(timeout=5)
        assert result.operation.operation_sequence == 1
    finally:
        held.rollback()
        held.close()


def test_postgres_baseline_checkpoint_is_created_once_under_competition(
    postgres_operation_env, engine
):
    _engine, _sessions, service, create_world = postgres_operation_env
    world_id = create_world("baseline-race")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _index: service.ensure_baseline_checkpoint(world_id, engine),
            range(2),
        ))

    assert sum(result is not None for result in results) == 1
    with _sessions() as session:
        rows = (
            session.query(WorldCheckpoint)
            .filter_by(world_id=world_id, is_valid=1)
            .all()
        )
    assert len(rows) == 1
    assert rows[0].sequence == 1
    assert rows[0].checkpoint_type == "pre_tick"
