
from datetime import datetime

import pytest

from worldsim.server.db import (
    ChallengeParticipantRow,
    ChallengeRow,
    WorldRow,
)


def _set_world(env, world_id, **values):
    with env.Session() as session:
        world = session.get(WorldRow, world_id)
        for key, value in values.items():
            setattr(world, key, value)
        session.commit()


def _attach_challenge_participant(env, world_id):
    user_id = env.create_user(username=f"challenge-user-{world_id}")

    with env.Session() as session:
        challenge = ChallengeRow(
            organizer_user_id=user_id,
            name=f"Challenge for {world_id}",
            config_json="{}",
            rules_version="v1",
            duration_ticks=10,
            created_at="2026-01-01 00:00:00",
        )
        session.add(challenge)
        session.flush()

        participant = ChallengeParticipantRow(
            challenge_id=challenge.id,
            user_id=user_id,
            world_id=world_id,
            public_alias=f"player-{world_id}",
            joined_at="2026-01-01 00:00:00",
        )
        session.add(participant)
        session.commit()


@pytest.fixture
def ranking_api(f7c_api):
    client, env = f7c_api
    return client, env


def test_progress_ranking_order_and_public_projection(ranking_api):
    client, env = ranking_api

    first = env.create_world(name="Progress 10")
    second = env.create_world(name="Progress 30")
    third = env.create_world(name="Progress 30")

    _set_world(env, first, months_simulated=10)
    _set_world(env, second, months_simulated=30)
    _set_world(env, third, months_simulated=30)

    response = client.get("/api/rankings/progress")

    assert response.status_code == 200
    data = response.json()

    assert data["ranking"] == "progress"
    assert [item["world_id"] for item in data["results"]] == [
        second,
        third,
        first,
    ]
    assert data["results"][0]["months_simulated"] == 30
    assert set(data["results"][0]) == {
        "world_id",
        "name",
        "months_simulated",
    }
    assert data["next_cursor"] is None


def test_rankings_exclude_private_deleted_and_challenge_worlds(ranking_api):
    client, env = ranking_api

    public_id = env.create_world(name="Public")
    private_id = env.create_world(visibility="private", name="Private")
    deleted_id = env.create_world(name="Deleted")
    challenge_id = env.create_world(name="Challenge")

    _set_world(env, public_id, months_simulated=100, width=100, height=100, land_pct=90.0)
    _set_world(env, private_id, months_simulated=200, width=200, height=200, land_pct=95.0)
    _set_world(
        env,
        deleted_id,
        months_simulated=300,
        width=300,
        height=300,
        land_pct=99.0,
        deleted_at=datetime(2026, 1, 1),
    )
    _set_world(env, challenge_id, months_simulated=400, width=400, height=400, land_pct=99.5)
    _attach_challenge_participant(env, challenge_id)

    for endpoint in ("progress", "map-size", "land"):
        response = client.get(f"/api/rankings/{endpoint}")

        assert response.status_code == 200
        ids = [item["world_id"] for item in response.json()["results"]]

        assert public_id in ids
        assert private_id not in ids
        assert deleted_id not in ids
        assert challenge_id not in ids


def test_map_size_ranking_uses_area_and_world_id_tiebreak(ranking_api):
    client, env = ranking_api

    smaller = env.create_world(name="Smaller")
    tied_first = env.create_world(name="Tie first")
    tied_second = env.create_world(name="Tie second")

    _set_world(env, smaller, width=10, height=10)
    _set_world(env, tied_first, width=20, height=30)
    _set_world(env, tied_second, width=30, height=20)

    response = client.get("/api/rankings/map-size")

    assert response.status_code == 200
    results = response.json()["results"]

    assert [item["world_id"] for item in results] == [
        tied_first,
        tied_second,
        smaller,
    ]
    assert results[0]["map_area"] == 600
    assert results[1]["map_area"] == 600


def test_land_ranking_order_and_cursor_pagination(ranking_api):
    client, env = ranking_api

    first = env.create_world(name="Land 10")
    second = env.create_world(name="Land 50")
    third = env.create_world(name="Land 50")
    fourth = env.create_world(name="Land 90")

    _set_world(env, first, land_pct=10.0)
    _set_world(env, second, land_pct=50.0)
    _set_world(env, third, land_pct=50.0)
    _set_world(env, fourth, land_pct=90.0)

    page_one = client.get("/api/rankings/land", params={"limit": 2})
    assert page_one.status_code == 200

    first_data = page_one.json()
    assert [item["world_id"] for item in first_data["results"]] == [
        fourth,
        second,
    ]
    assert first_data["next_cursor"]

    page_two = client.get(
        "/api/rankings/land",
        params={"limit": 2, "cursor": first_data["next_cursor"]},
    )
    assert page_two.status_code == 200

    second_data = page_two.json()
    assert [item["world_id"] for item in second_data["results"]] == [
        third,
        first,
    ]
    assert second_data["next_cursor"] is None


def test_ranking_cursor_rejects_tampering_and_incompatible_limit(ranking_api):
    client, env = ranking_api

    for index in range(3):
        world_id = env.create_world(name=f"World {index}")
        _set_world(env, world_id, months_simulated=100 - index)

    response = client.get("/api/rankings/progress", params={"limit": 1})
    assert response.status_code == 200

    cursor = response.json()["next_cursor"]
    assert cursor

    tampered = cursor[:-1] + ("A" if cursor[-1] != "A" else "B")

    invalid_response = client.get(
        "/api/rankings/progress",
        params={"limit": 1, "cursor": tampered},
    )
    assert invalid_response.status_code == 400

    version, body, signature = cursor.split(".")
    tampered_body = body[:-1] + ("A" if body[-1] != "A" else "B")
    invalid_body_response = client.get(
        "/api/rankings/progress",
        params={"limit": 1, "cursor": f"{version}.{tampered_body}.{signature}"},
    )
    assert invalid_body_response.status_code == 400

    incompatible_response = client.get(
        "/api/rankings/progress",
        params={"limit": 2, "cursor": cursor},
    )
    assert incompatible_response.status_code == 400


@pytest.mark.parametrize("endpoint", ["progress", "map-size", "land"])
@pytest.mark.parametrize("limit", [0, 101])
def test_rankings_reject_invalid_limits(ranking_api, endpoint, limit):
    client, _ = ranking_api

    response = client.get(
        f"/api/rankings/{endpoint}",
        params={"limit": limit},
    )

    assert response.status_code == 400
