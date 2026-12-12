"""Cross-process determinism checks for the complete simulation checkpoint."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path


def _checkpoint_digest(hash_seed: str) -> str:
    root = Path(__file__).resolve().parents[1]
    script = r"""
import hashlib
import json
from pathlib import Path

from worldsim.data.loaders import load_governments, load_races
from worldsim.export.checkpoint import checkpoint_to_dict
from worldsim.sim.engine import SimEngine
from worldsim.sim.models import Relation
from worldsim.worldgen import WorldConfig
from worldsim.worldgen.pipeline import generate_world

root = Path.cwd()
races = load_races(root / "data" / "Races.txt")
governments = load_governments(root / "data" / "CivilizedGovernment.txt")
world = generate_world(WorldConfig(seed=42, width=100, height=50, rivers=4))
engine = SimEngine(world, races, governments, seed=7)
living = [kingdom for kingdom in engine.kingdoms if not kingdom.collapsed and kingdom.sites]
assert len(living) >= 2, "determinism fixture needs at least two living kingdoms"
# Seed one valid route so cross-process runs exercise set iteration even if
# natural trade formation does not happen during this simulation window.
a, b = living[:2]
engine._set_relation(a, b, Relation.PEACE)
a.trade_routes.add(b.id)
b.trade_routes.add(a.id)
a.trader_kindred[b.id] = 0
b.trader_kindred[a.id] = 0
for _ in range(240):
    engine.tick()

canonical = json.dumps(
    checkpoint_to_dict(engine),
    ensure_ascii=False,
    sort_keys=True,
    separators=(",", ":"),
    allow_nan=False,
).encode("utf-8")
print(hashlib.sha256(canonical).hexdigest())
"""
    env = os.environ.copy()
    src = str(root / "src")
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src if not existing else src + os.pathsep + existing
    env["PYTHONHASHSEED"] = hash_seed
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )
    return completed.stdout.strip()


def test_complete_simulation_is_deterministic_across_hash_seeds():
    """Equivalent seeded runs must serialize to the same complete checkpoint."""
    digest_a = _checkpoint_digest("1")
    digest_b = _checkpoint_digest("777")
    assert digest_a == digest_b, (
        "Simulation diverged across processes with different PYTHONHASHSEED "
        f"values: {digest_a} != {digest_b}"
    )
