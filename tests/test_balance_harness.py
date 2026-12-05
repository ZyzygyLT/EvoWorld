"""Tests for deterministic balance-campaign metric calculations."""

import pytest

from tools.balance_harness import wars_per_century


def test_war_rate_deviation_uses_same_per_century_units_as_mean():
    mean, deviation = wars_per_century([10, 20], years=50)

    assert mean == pytest.approx(30.0)
    assert deviation == pytest.approx(14.1421356237)


def test_war_rate_for_single_run_has_zero_deviation():
    assert wars_per_century([7], years=50) == (14.0, 0.0)


def test_war_rate_rejects_non_positive_duration():
    with pytest.raises(ValueError, match="years must be positive"):
        wars_per_century([7], years=0)
