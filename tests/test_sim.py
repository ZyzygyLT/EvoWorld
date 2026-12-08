"""Simulation engine tests."""

from __future__ import annotations

from worldsim.sim.models import EventType, Relation, War


def test_initial_setup(engine):
    assert len(engine.kingdoms) == 4
    civilized = [k for k in engine.kingdoms if k.race.form == "civilized"]
    tribal = [k for k in engine.kingdoms if k.race.form == "tribal"]
    assert len(civilized) == 2 and len(tribal) == 2
    for k in engine.kingdoms:
        assert len(k.sites) == 1
        assert k.sites[0].is_capital
        # primitive start: 10-20 souls, all under a Tribal council
        assert 10 <= k.sites[0].population <= 20
        assert k.government.name == "Tribal"
        assert not k.civilized
        assert k.tech_level == 0  # Stone Age
        assert k.leader is not None  # crowned at founding
        assert k.leader.title == "Chief"
    # totals are valid from month 0 (fresh paused worlds show real pops)
    for k in engine.kingdoms:
        assert k.total_population == sum(s.population for s in k.sites)


def test_mutable_state_not_shared(engine):
    """Original bug: Civ.Sites was a CLASS attribute shared by all instances."""
    a, b = engine.kingdoms[0], engine.kingdoms[1]
    a.sites.append(a.sites[0])  # append junk to one
    assert len(b.sites) == 1
    assert a.sites is not b.sites


def test_tick_advances_time(engine):
    engine.tick()
    assert engine.month == 1


def test_population_grows(engine):
    before = [k.total_population for k in engine.kingdoms]
    for _ in range(120):  # 10 years of slow ancient growth
        engine.tick()
    for k, b in zip(engine.kingdoms, before, strict=True):
        assert k.total_population > b


def test_expansion_creates_sites(engine):
    for _ in range(600):  # ~50y: first expansion lands ~year 22-30
        engine.tick()
        if any(len(k.sites) > 1 for k in engine.kingdoms):
            break
    expanded = [k for k in engine.kingdoms if len(k.sites) > 1]
    assert expanded, "expected at least one kingdom to expand within ~50 years"


def test_chronicle_records_foundings(engine):
    for _ in range(12):
        engine.tick()
    kinds = {e.type for e in engine.chronicle.events}
    assert EventType.KINGDOM_FOUNDED in kinds


def test_wars_resolve_and_flag_consistent(engine):
    for _ in range(600):
        engine.tick()
    for k in engine.kingdoms:
        in_war = any(
            not w.is_over
            and (
                k in (w.side_a, w.side_b)
                or k in w.cobelligerents_a
                or k in w.cobelligerents_b
            )
            for w in engine.wars
        )
        assert k.at_war == in_war, f"{k.name} at_war={k.at_war} but in_war={in_war}"


def test_ending_primary_war_keeps_cobelligerent_at_war(engine):
    primary, enemy, cobelligerent, other_enemy = engine.kingdoms

    finished = War(
        id=1,
        side_a=primary,
        side_b=enemy,
        start_month=1,
        end_month=2,
    )
    ongoing = War(
        id=2,
        side_a=other_enemy,
        side_b=enemy,
        start_month=1,
        cobelligerents_a=[cobelligerent],
    )
    engine.wars = [finished, ongoing]

    primary.at_war = True
    enemy.at_war = True
    cobelligerent.at_war = True

    engine._end_war(finished)

    assert primary.at_war is False
    assert cobelligerent.at_war is True


def test_ending_war_clears_cobelligerent_at_war_flag(engine):
    primary, enemy, cobelligerent, _ = engine.kingdoms
    war = War(
        id=1,
        side_a=primary,
        side_b=enemy,
        start_month=1,
        end_month=2,
        cobelligerents_a=[cobelligerent],
    )
    engine.wars = [war]
    primary.at_war = True
    enemy.at_war = True
    cobelligerent.at_war = True

    engine._end_war(war)

    assert primary.at_war is False
    assert enemy.at_war is False
    assert cobelligerent.at_war is False



def test_ending_war_preserves_historical_cobelligerents(engine):
    primary, enemy, ally_a, ally_b = engine.kingdoms
    war = War(
        id=1,
        side_a=primary,
        side_b=enemy,
        start_month=1,
        end_month=2,
        cobelligerents_a=[ally_a],
        cobelligerents_b=[ally_b],
    )
    engine.wars = [war]

    engine._end_war(war)

    assert war.is_over
    assert war.cobelligerents_a == [ally_a]
    assert war.cobelligerents_b == [ally_b]

def test_relations_valid(engine):
    for _ in range(100):
        engine.tick()
    for rel in engine.relations.values():
        assert isinstance(rel, Relation)


def test_determinism(small_world, races, governments):
    from worldsim.sim.engine import SimEngine

    e1 = SimEngine(small_world, races, governments, seed=7)
    e2 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(120):
        e1.tick()
        e2.tick()
    assert e1.month == e2.month
    assert [(k.total_population, len(k.sites)) for k in e1.kingdoms] == [
        (k.total_population, len(k.sites)) for k in e2.kingdoms
    ]
    assert len(e1.chronicle.events) == len(e2.chronicle.events)


def test_world_can_start_with_zero_kingdoms(small_world, races, governments):
    """Zero kingdom counters are an intentional valid lobby configuration."""
    from worldsim.sim.engine import SimEngine

    engine = SimEngine(
        small_world,
        races,
        governments,
        seed=20261208,
        n_civilized=0,
        n_tribal=0,
        n_beasts=0,
    )

    assert engine.kingdoms == []
    engine.tick()
    assert engine.month == 1
    assert engine.kingdoms == []



def test_occupancy_map(engine):
    t = engine.territory_map()
    assert t.shape == (50, 100)
    occupied = t[t >= 0]
    assert len(occupied) == 4  # one capital each


def test_long_run_stable(small_world, races, governments):
    """500 ticks must not crash; populations bounded by 20 sites * popcap."""
    from worldsim.sim.engine import MAX_SITES, SimEngine

    e = SimEngine(small_world, races, governments, seed=11)
    for _ in range(500):
        e.tick()
    for k in e.kingdoms:
        assert len(k.sites) <= MAX_SITES
        max_pop = sum(s.popcap for s in k.sites)
        assert k.total_population <= max_pop + 50  # small slack for intra-month growth

def test_ending_primary_war_preserves_relation_for_active_cobelligerent(engine):
    primary, enemy, ally, other_enemy = engine.kingdoms

    finished = War(
        id=1,
        side_a=primary,
        side_b=enemy,
        start_month=1,
        end_month=2,
    )
    ongoing = War(
        id=2,
        side_a=enemy,
        side_b=other_enemy,
        start_month=1,
    )
    engine.wars = [finished, ongoing]

    # The primary kingdom joins the second war against the same enemy.
    engine._join_war(ongoing, primary, enemy)
    assert engine.get_relation(primary, enemy) == Relation.WAR

    engine._end_war(finished)

    assert not ongoing.is_over
    assert primary in ongoing.cobelligerents_b
    assert engine.get_relation(primary, enemy) == Relation.WAR



def test_world_can_start_without_kingdoms(small_world, races, governments):
    """Zero kingdom counters must produce a valid, advanceable empty world."""
    from worldsim.sim.engine import SimEngine

    engine = SimEngine(
        small_world,
        races,
        governments,
        seed=20261208,
        n_civilized=0,
        n_tribal=0,
        n_beasts=0,
    )

    assert engine.kingdoms == []
    assert engine.territory_map().shape == (50, 100)
    engine.tick()
    assert engine.month == 1
    assert engine.kingdoms == []

def test_world_without_kingdoms_can_still_spawn_and_process_beasts(small_world, races, governments):
    """Beast simulation remains available when both kingdom counts are zero."""
    from worldsim.sim.engine import SimEngine

    engine = SimEngine(
        small_world,
        races,
        governments,
        seed=42,
        n_civilized=0,
        n_tribal=0,
        n_beasts=1,
    )

    assert engine.kingdoms == []
    assert len(engine.beasts) == 1
    engine.tick()
    assert engine.month == 1
    assert engine.kingdoms == []
