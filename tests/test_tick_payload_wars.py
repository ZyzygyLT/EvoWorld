"""Regression tests for co-belligerent visibility in live war summaries."""

from types import SimpleNamespace

import numpy as np

from worldsim.server.app import _tick_payload


def _payload_for_war(*, is_over: bool) -> dict:
    side_a = SimpleNamespace(name="North")
    side_b = SimpleNamespace(name="South")
    ally_a = SimpleNamespace(name="North Ally")
    ally_b = SimpleNamespace(name="South Ally")
    war = SimpleNamespace(
        name="Border War",
        side_a=side_a,
        side_b=side_b,
        cobelligerents_a=[ally_a],
        cobelligerents_b=[ally_b],
        battles=3,
        total_dead=120,
        victor=side_a if is_over else None,
        start_month=2,
        end_month=8 if is_over else None,
        is_over=is_over,
    )
    engine = SimpleNamespace(
        month=8,
        kingdoms=[],
        wars=[war],
        beasts=[],
        fallen=[],
        battle_heat=lambda: np.zeros((1, 1)),
        influence_map=lambda: np.zeros((1, 1), dtype=int),
        chronicle=SimpleNamespace(recent=lambda _limit: [], events=[]),
    )
    return _tick_payload(engine)


def test_live_war_payload_includes_both_coalitions():
    payload = _payload_for_war(is_over=False)

    assert payload["wars_ongoing"] == [
        {
            "name": "Border War",
            "a": "North",
            "b": "South",
            "cobelligerents_a": ["North Ally"],
            "cobelligerents_b": ["South Ally"],
            "battles": 3,
            "dead": 120,
        }
    ]
    assert payload["wars_recent"] == []


def test_recent_war_payload_preserves_historical_coalitions():
    payload = _payload_for_war(is_over=True)

    assert payload["wars_ongoing"] == []
    assert payload["wars_recent"] == [
        {
            "name": "Border War",
            "a": "North",
            "b": "South",
            "cobelligerents_a": ["North Ally"],
            "cobelligerents_b": ["South Ally"],
            "battles": 3,
            "dead": 120,
            "victor": "North",
            "start_month": 2,
            "end_month": 8,
        }
    ]
