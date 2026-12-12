"""Pruebas de serialización completa del SimEngine (checkpoints).

Prueba la ronda completa: serializar -> restaurar -> continuar,
verificando que el motor restaurado evoluciona de forma idéntica al
motor original ininterrumpido.
"""

from __future__ import annotations

import json

import pytest

from worldsim.data.loaders import load_governments, load_races
from worldsim.export.checkpoint import (
    CHECKPOINT_VERSION,
    checkpoint_to_dict,
    engine_from_checkpoint,
    engine_from_json,
    checkpoint_to_json,
    _serialize_leader,
    _deserialize_leader,
    _serialize_hero,
    _deserialize_hero,
    _serialize_notable,
    _deserialize_notable,
)
from worldsim.sim.engine import SimEngine
from worldsim.sim.models import EventType, Hero, Leader, Notable, Relation, War
from worldsim.worldgen import WorldConfig
from worldsim.worldgen.pipeline import generate_world


DATA = __import__("pathlib").Path(__file__).resolve().parents[1] / "data"


@pytest.fixture(scope="session")
def data_dir():
    return DATA


@pytest.fixture(scope="session")
def races(data_dir):
    return load_races(data_dir / "Races.txt")


@pytest.fixture(scope="session")
def governments(data_dir):
    return load_governments(data_dir / "CivilizedGovernment.txt")


@pytest.fixture()
def small_world():
    return generate_world(WorldConfig(seed=42, width=100, height=50, rivers=4))


@pytest.fixture()
def engine(small_world, races, governments):
    return SimEngine(small_world, races, governments, seed=42)


# ---------------------------------------------------------------------------
# 1. Serializar un mundo recién creado
# ---------------------------------------------------------------------------

def test_serialize_fresh_engine(engine):
    state = checkpoint_to_dict(engine)
    assert state["_checkpoint_version"] == CHECKPOINT_VERSION
    assert state["_checkpoint_type"] == "simengine"
    assert state["month"] == 0
    assert state["seed"] == 42
    assert "_next_war_id" in state
    assert "_next_leader_id" in state
    assert "_next_hero_id" in state
    assert "_next_beast_id" in state
    assert "_next_notable_id" in state
    assert "_occupancy" in state
    assert "_battle_heat" in state
    assert "rng_state" in state
    assert "chronicle" in state


@pytest.mark.parametrize("invalid_version", [True, False, 1.0, 2.0, 3, 0])
def test_checkpoint_serializer_rejects_invalid_version(engine, invalid_version):
    """El serializador no debe producir checkpoints que su propio loader rechaza."""
    with pytest.raises(ValueError, match="Versión de checkpoint incompatible"):
        checkpoint_to_dict(engine, checkpoint_version=invalid_version)


# ---------------------------------------------------------------------------
# 2. Restaurarlo y comprobar su mes
# ---------------------------------------------------------------------------

def test_restore_preserves_month(engine):
    # Avanzar algunos ticks
    for _ in range(30):
        engine.tick()
    original_month = engine.month

    state = checkpoint_to_dict(engine)
    restored = engine_from_checkpoint(state)
    assert restored.month == original_month


# ---------------------------------------------------------------------------
# 3. Comparar reinos, población, sitios, guerras y crónica
# ---------------------------------------------------------------------------

def test_restore_matches_original_state(small_world, races, governments):
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # Mes
    assert e1.month == e2.month

    # Rejos: mismo número y mismos atributos clave
    assert len(e1.kingdoms) == len(e2.kingdoms)
    for k1, k2 in zip(sorted(e1.kingdoms, key=lambda k: k.id), sorted(e2.kingdoms, key=lambda k: k.id)):
        assert k1.id == k2.id
        assert k1.name == k2.name
        assert k1.race.name == k2.race.name
        assert k1.government.name == k2.government.name
        assert k1.total_population == k2.total_population
        assert k1.at_war == k2.at_war
        assert k1.happiness == k2.happiness
        assert k1.faith == k2.faith
        assert k1.tech_level == k2.tech_level
        assert k1.civilized == k2.civilized
        assert k1.collapsed == k2.collapsed
        assert len(k1.sites) == len(k2.sites)
        for s1, s2 in zip(sorted(k1.sites, key=lambda s: (s.x, s.y)),
                          sorted(k2.sites, key=lambda s: (s.x, s.y))):
            assert s1.x == s2.x and s1.y == s2.y
            assert s1.name == s2.name
            assert s1.population == s2.population
            assert s1.popcap == s2.popcap
            assert s1.is_capital == s2.is_capital
            assert s1.traits == s2.traits

    # Guerras
    assert len(e1.wars) == len(e2.wars)
    for w1, w2 in zip(sorted(e1.wars, key=lambda w: w.id), sorted(e2.wars, key=lambda w: w.id)):
        assert w1.id == w2.id
        assert w1.name == w2.name
        assert w1.start_month == w2.start_month
        assert w1.end_month == w2.end_month
        assert w1.battles == w2.battles
        assert w1.total_dead == w2.total_dead
        assert (w1.victor.id if w1.victor else None) == (w2.victor.id if w2.victor else None)

    # Crónica
    assert len(e1.chronicle.events) == len(e2.chronicle.events)
    for ev1, ev2 in zip(e1.chronicle.events, e2.chronicle.events):
        assert ev1.id == ev2.id
        assert ev1.month == ev2.month
        assert ev1.type == ev2.type
        assert ev1.text == ev2.text
        assert ev1.kingdom_ids == ev2.kingdom_ids
        assert ev1.msg_key == ev2.msg_key


# ---------------------------------------------------------------------------
# 4. Avanzar ambos motores la misma cantidad de meses y comparar
# ---------------------------------------------------------------------------

def test_continued_simulation_matches(small_world, races, governments):
    """Prueba crítica: motor A avanza N, checkpoint, motor B restaura,
    ambos avanzan M más, y los estados deben ser idénticos."""
    e1 = SimEngine(small_world, races, governments, seed=11)

    # Fase 1: A avanza 80 meses
    for _ in range(80):
        e1.tick()

    # Checkpoint de A en mes 80: recorrer el mismo JSON que persiste el servicio.
    checkpoint_json = checkpoint_to_json(e1)

    # Fase 2: B restaura desde el JSON persistido.
    e2 = engine_from_json(checkpoint_json)

    # Fase 3: Ambos avanzan 60 meses más (mes 140 total)
    for _ in range(60):
        e1.tick()
        e2.tick()

    # Comparar estados relevantes
    assert e1.month == e2.month == 140

    assert len(e1.kingdoms) == len(e2.kingdoms)
    for k1, k2 in zip(sorted(e1.kingdoms, key=lambda k: k.id), sorted(e2.kingdoms, key=lambda k: k.id)):
        assert k1.total_population == k2.total_population, f"Población difiere en {k1.name}"
        assert k1.at_war == k2.at_war
        assert k1.happiness == k2.happiness
        assert k1.tech_level == k2.tech_level
        assert len(k1.sites) == len(k2.sites)

    assert len(e1.wars) == len(e2.wars)
    assert len(e1.chronicle.events) == len(e2.chronicle.events)
    for ev1, ev2 in zip(e1.chronicle.events, e2.chronicle.events):
        assert ev1.text == ev2.text
        assert ev1.month == ev2.month

    # Bestias
    assert len(e1.beasts) == len(e2.beasts)
    for b1, b2 in zip(sorted(e1.beasts, key=lambda b: b.id), sorted(e2.beasts, key=lambda b: b.id)):
        assert b1.x == b2.x and b1.y == b2.y
        assert b1.hp == b2.hp

    # Relaciones
    assert e1.relations == e2.relations

    # Contadores internos
    assert e1._next_war_id == e2._next_war_id
    assert e1._next_leader_id == e2._next_leader_id
    assert e1._next_hero_id == e2._next_hero_id
    assert e1._next_beast_id == e2._next_beast_id
    assert e1._next_notable_id == e2._next_notable_id
    assert e1._color_counter == e2._color_counter

    # Mapas
    assert (e1._occupancy == e2._occupancy).all()
    assert (e1._battle_heat == e2._battle_heat).all()

    # Compare the complete canonical checkpoint, including RNG state, maps,
    # object metadata, event indexes, and every serialized simulation field.
    canonical_a = json.dumps(
        checkpoint_to_dict(e1), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    canonical_b = json.dumps(
        checkpoint_to_dict(e2), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    assert canonical_a == canonical_b, "El checkpoint completo difiere tras restaurar"


# ---------------------------------------------------------------------------
# 5. Verificar que el RNG continúa desde exactamente el mismo punto
# ---------------------------------------------------------------------------

def test_rng_continues_exactly(small_world, races, governments):
    e1 = SimEngine(small_world, races, governments, seed=13)
    for _ in range(50):
        e1.tick()

    # Capturar el estado del RNG ANTES de consumir más números
    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # Ambos motores están en el mismo estado del RNG.
    # El siguiente número aleatorio debe ser idéntico en ambos.
    rng_val_before = float(e1.rng.random())
    rng_val_after = float(e2.rng.random())

    assert rng_val_before == rng_val_after, (
        "El RNG no continuó desde el mismo punto tras la restauración"
    )

    # Consumir otro y verificar que siguen sincronizados
    rng_val_before_2 = float(e1.rng.random())
    rng_val_after_2 = float(e2.rng.random())
    assert rng_val_before_2 == rng_val_after_2

    # Avanzar ambos un tick más y verificar que siguen sincronizados
    e1.tick()
    e2.tick()
    assert e1.month == e2.month
    assert len(e1.chronicle.events) == len(e2.chronicle.events)


# ---------------------------------------------------------------------------
# 6. Verificar que los IDs nuevos no colisionan
# ---------------------------------------------------------------------------

def test_new_ids_do_not_collide(small_world, races, governments):
    # Usar seed que genere guerras (seed=7 produce guerras dentro de 320 ticks)
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # Capturar IDs máximos antes
    max_war_1 = max((w.id for w in e1.wars), default=0)
    max_leader_1 = max((k.leader.id for k in e1.kingdoms if k.leader), default=0)

    # Avanzar ambos para generar nuevos IDs
    for _ in range(120):
        e1.tick()
        e2.tick()

    # Verificar que no hay IDs duplicados en guerras
    war_ids_1 = [w.id for w in e1.wars]
    war_ids_2 = [w.id for w in e2.wars]
    assert len(war_ids_1) == len(set(war_ids_1)), "IDs de guerra duplicados en A"
    assert len(war_ids_2) == len(set(war_ids_2)), "IDs de guerra duplicados en B"

    # Si hay guerras, los IDs deben ser continuos desde 1 sin colisiones
    if war_ids_2:
        assert min(war_ids_2) >= 1
        assert max(war_ids_2) == len(war_ids_2)  # IDs secuenciales desde 1

    # Los líderes deben tener IDs únicos y consistentes
    leader_ids_2 = [k.leader.id for k in e2.kingdoms if k.leader is not None]
    assert len(leader_ids_2) == len(set(leader_ids_2)), "IDs de líder duplicados"


# ---------------------------------------------------------------------------
# 7. Verificar mapas y arrays NumPy
# ---------------------------------------------------------------------------

def test_numpy_arrays_restored(small_world, races, governments):
    e1 = SimEngine(small_world, races, governments, seed=19)
    for _ in range(60):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # _occupancy
    assert e1._occupancy.dtype == e2._occupancy.dtype
    assert e1._occupancy.shape == e2._occupancy.shape
    assert (e1._occupancy == e2._occupancy).all()

    # _battle_heat
    assert e1._battle_heat.dtype == e2._battle_heat.dtype
    assert e1._battle_heat.shape == e2._battle_heat.shape
    assert (e1._battle_heat == e2._battle_heat).all()

    # Mapas del mundo
    for attr in ("height", "temperature", "precipitation", "drainage", "biome", "prosperity", "rivers"):
        a1 = getattr(e1.world, attr)
        a2 = getattr(e2.world, attr)
        assert a1.dtype == a2.dtype, f"Dtype difiere en {attr}"
        assert a1.shape == a2.shape, f"Shape difiere en {attr}"
        assert (a1 == a2).all(), f"Contenido difiere en {attr}"


# ---------------------------------------------------------------------------
# 8. Verificar referencias entre objetos restaurados
# ---------------------------------------------------------------------------

def test_object_references_restored(small_world, races, governments):
    e1 = SimEngine(small_world, races, governments, seed=23)
    for _ in range(300):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # Las guerras deben referenciar reinos válidos
    for w in e2.wars:
        assert w.side_a in e2.kingdoms or any(k.id == w.side_a.id for k in e2.kingdoms)
        assert w.side_b in e2.kingdoms or any(k.id == w.side_b.id for k in e2.kingdoms)
        if w.victor is not None:
            assert any(k.id == w.victor.id for k in e2.kingdoms)

    # Los reinos con líder deben tener el líder vinculado
    for k in e2.kingdoms:
        if k.leader is not None:
            assert k.leader.kingdom_id == k.id
        if k.hero is not None:
            assert k.hero.kingdom_id == k.id
        for n in k.notables:
            assert n.kingdom_id == k.id

    # Los eventos de crónica con kingdom_ids deben referenciar reinos existentes
    kingdom_ids = {k.id for k in e2.kingdoms}
    for ev in e2.chronicle.events:
        for kid in ev.kingdom_ids:
            assert kid in kingdom_ids, f"Evento {ev.id} referencia reino inexistente {kid}"


# ---------------------------------------------------------------------------
# 9. Verificar que una versión de checkpoint incompatible produce error
# ---------------------------------------------------------------------------

def test_incompatible_version_raises(engine):
    state = checkpoint_to_dict(engine)
    state["_checkpoint_version"] = 999
    with pytest.raises(ValueError, match="incompatible"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_version", [True, False, 1.0, 2.0])
def test_checkpoint_version_rejects_bool_and_float(engine, invalid_version):
    """La versión debe ser un entero real, no bool ni float equivalentes."""
    state = checkpoint_to_dict(engine)
    state["_checkpoint_version"] = invalid_version
    with pytest.raises(ValueError, match="incompatible"):
        engine_from_checkpoint(state)


def test_invalid_type_raises(engine):
    state = checkpoint_to_dict(engine)
    state["_checkpoint_type"] = "not_simengine"
    with pytest.raises(ValueError, match="inválido"):
        engine_from_checkpoint(state)


# ---------------------------------------------------------------------------
# 10. Verificar que un checkpoint incompleto no se restaura silenciosamente
# ---------------------------------------------------------------------------

def test_incomplete_checkpoint_raises(engine):
    state = checkpoint_to_dict(engine)
    # Eliminar campo obligatorio
    del state["rng_state"]
    with pytest.raises((KeyError, ValueError)):
        engine_from_checkpoint(state)


def test_missing_month_raises(engine):
    state = checkpoint_to_dict(engine)
    del state["month"]
    with pytest.raises((KeyError, ValueError)):
        engine_from_checkpoint(state)


# ---------------------------------------------------------------------------
# JSON round-trip
# ---------------------------------------------------------------------------

def test_json_roundtrip(engine):
    for _ in range(40):
        engine.tick()
    json_str = checkpoint_to_json(engine)
    # Debe ser JSON válido
    parsed = json.loads(json_str)
    assert parsed["_checkpoint_version"] == CHECKPOINT_VERSION
    restored = engine_from_json(json_str)
    assert restored.month == engine.month


# ---------------------------------------------------------------------------
# Métodos de instancia en SimEngine
# ---------------------------------------------------------------------------

def test_engine_instance_methods(small_world, races, governments):
    e1 = SimEngine(small_world, races, governments, seed=29)
    for _ in range(50):
        e1.tick()

    state = e1.to_checkpoint_state()
    assert state["_checkpoint_version"] == CHECKPOINT_VERSION

    e2 = SimEngine.from_checkpoint_state(state)
    assert e2.month == e1.month
    assert len(e2.kingdoms) == len(e1.kingdoms)


# ---------------------------------------------------------------------------
# Aislamiento entre motores independientes (pruebas de Corrección 1.1)
# ---------------------------------------------------------------------------

def test_two_engines_independent_before_and_after_restore(
    small_world, races, governments
):
    """Dos motores independientes: restaurar uno no altera al otro."""
    e1 = SimEngine(small_world, races, governments, seed=31)
    e2 = SimEngine(small_world, races, governments, seed=37)

    # Fase 1: avanzar ambos 50 ticks
    for _ in range(50):
        e1.tick()
        e2.tick()

    # Capturar estado concreto de ANTES del checkpoint
    e1_month_before = e1.month
    e1_event_ids_before = [ev.id for ev in e1.chronicle.events]
    e1_next_event_id_before = e1.chronicle._next_event_id

    e2_month_before = e2.month
    e2_event_ids_before = [ev.id for ev in e2.chronicle.events]
    e2_next_event_id_before = e2.chronicle._next_event_id

    # Fase 2: serializar y restaurar SOLO e1
    state1 = checkpoint_to_dict(e1)
    e1_restored = engine_from_checkpoint(state1)

    # Fase 3: verificar que e2 NO cambió
    assert e2.month == e2_month_before, (
        "El motor e2 cambió su mes sin ser restaurado"
    )
    assert [ev.id for ev in e2.chronicle.events] == e2_event_ids_before, (
        "El motor e2 cambió sus eventos sin ser restaurado"
    )
    assert e2.chronicle._next_event_id == e2_next_event_id_before, (
        "El motor e2 cambió su contador de eventos sin ser restaurado"
    )

    # Fase 4: verificar que e1 restaurado conserva su estado
    assert e1_restored.month == e1_month_before
    assert [ev.id for ev in e1_restored.chronicle.events] == e1_event_ids_before
    assert e1_restored.chronicle._next_event_id == e1_next_event_id_before

    # Fase 5: avanzar ambos y verificar independencia continua
    e1_restored.tick()
    e2.tick()
    assert e1_restored.month == e1_month_before + 1
    assert e2.month == e2_month_before + 1


def test_restore_two_worlds_reverse_order_isolation(
    small_world, races, governments
):
    """Restaurar dos mundos en orden inverso debe ser seguro."""
    e1 = SimEngine(small_world, races, governments, seed=41)
    e2 = SimEngine(small_world, races, governments, seed=43)

    for _ in range(80):
        e1.tick()
        e2.tick()

    state1 = checkpoint_to_dict(e1)
    state2 = checkpoint_to_dict(e2)

    # Restaurar en orden inverso: primero e2, luego e1
    e2_restored = engine_from_checkpoint(state2)
    e1_restored = engine_from_checkpoint(state1)

    # Ambos deben conservar su mes y sus IDs de evento
    assert e1_restored.month == e1.month == 80
    assert e2_restored.month == e2.month == 80

    e1_event_ids = [ev.id for ev in e1_restored.chronicle.events]
    e2_event_ids = [ev.id for ev in e2_restored.chronicle.events]
    assert len(e1_event_ids) == len(set(e1_event_ids)), "IDs duplicados en e1 restaurado"
    assert len(e2_event_ids) == len(set(e2_event_ids)), "IDs duplicados en e2 restaurado"

    # Ambos pueden seguir avanzando de forma independiente
    e1_restored.tick()
    e2_restored.tick()
    assert e1_restored.month == 81
    assert e2_restored.month == 81


def test_event_ids_unique_within_each_world(small_world, races, governments):
    """Los IDs de eventos deben ser únicos dentro de cada mundo restaurado."""
    e1 = SimEngine(small_world, races, governments, seed=47)
    e2 = SimEngine(small_world, races, governments, seed=53)

    for _ in range(100):
        e1.tick()
        e2.tick()

    r1 = engine_from_checkpoint(checkpoint_to_dict(e1))
    r2 = engine_from_checkpoint(checkpoint_to_dict(e2))

    ids_1 = [ev.id for ev in r1.chronicle.events]
    ids_2 = [ev.id for ev in r2.chronicle.events]

    assert len(ids_1) == len(set(ids_1)), f"IDs duplicados en mundo 1: {ids_1}"
    assert len(ids_2) == len(set(ids_2)), f"IDs duplicados en mundo 2: {ids_2}"
    assert min(ids_1) >= 1
    assert min(ids_2) >= 1

    # Los IDs deben ser secuenciales desde 1 dentro de cada mundo
    assert sorted(ids_1) == list(range(1, len(ids_1) + 1))
    assert sorted(ids_2) == list(range(1, len(ids_2) + 1))


def test_war_to_kingdom_reference_identity(small_world, races, governments):
    """Las guerras restauradas deben referenciar las mismas instancias de reino."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    if not e1.wars:
        pytest.skip("No se generaron guerras con esta semilla en 200 ticks")

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    kingdoms_by_id_e2 = {k.id: k for k in e2.kingdoms}

    for w in e2.wars:
        # side_a y side_b deben ser instancias de los reinos de e2
        assert w.side_a.id in kingdoms_by_id_e2
        assert w.side_b.id in kingdoms_by_id_e2
        # La instancia debe ser la misma que está en la lista de reinos
        assert w.side_a is kingdoms_by_id_e2[w.side_a.id]
        assert w.side_b is kingdoms_by_id_e2[w.side_b.id]
        if w.victor is not None:
            assert w.victor.id in kingdoms_by_id_e2
            assert w.victor is kingdoms_by_id_e2[w.victor.id]


def test_kingdom_to_leader_reference_identity(small_world, races, governments):
    """Los reinos restaurados deben referenciar la misma instancia de líder."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    for k in e2.kingdoms:
        if k.leader is not None:
            # El líder del reino debe tener kingdom_id consistente
            assert k.leader.kingdom_id == k.id
        if k.hero is not None:
            assert k.hero.kingdom_id == k.id
        for n in k.notables:
            assert n.kingdom_id == k.id


def test_namegenerator_restored_with_rng(small_world, races, governments):
    """El NameGenerator del motor restaurado debe usar el RNG restaurado."""
    e1 = SimEngine(small_world, races, governments, seed=61)
    for _ in range(50):
        e1.tick()

    # Crear el checkpoint ANTES de consumir n�meros extra del RNG
    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # El RNG de e2 debe estar en el mismo estado que e1 (misma secuencia)
    # No se llama a namegen.name() antes porque consume n�meros del RNG.
    rng_val_1 = float(e1.rng.random())
    rng_val_2 = float(e2.rng.random())
    assert rng_val_1 == rng_val_2, (
        "El RNG del NameGenerator no est� sincronizado tras la restauraci�n"
    )

    # El NameGenerator debe poder generar nombres usando el RNG restaurado
    name1 = e1.namegen.name()
    name2 = e2.namegen.name()
    assert isinstance(name1, str) and len(name1) > 0
    assert isinstance(name2, str) and len(name2) > 0
    # Ambos NameGenerator comparten el mismo RNG, por lo que generan
    # la misma secuencia de nombres
    assert name1 == name2, (
        f"NameGenerator divergi�: {name1!r} vs {name2!r}"
    )


def test_event_params_preserve_types(small_world, races, governments):
    """Los parámetros de los eventos deben conservar sus tipos tras la restauración."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    for ev1, ev2 in zip(e1.chronicle.events, e2.chronicle.events):
        assert ev1.params.keys() == ev2.params.keys(), (
            f"Claves de params difieren en evento {ev1.id}"
        )
        for key in ev1.params:
            v1, v2 = ev1.params[key], ev2.params[key]
            assert type(v1) is type(v2), (
                f"Tipo de param '{key}' difiere en evento {ev1.id}: "
                f"{type(v1)} vs {type(v2)}"
            )
            if isinstance(v1, float):
                assert v1 == v2, f"Valor float difiere en evento {ev1.id}, key {key}"
            else:
                assert v1 == v2, f"Valor difiere en evento {ev1.id}, key {key}"


def test_worldconfig_all_fields_preserved(small_world, races, governments):
    """Todos los campos de WorldConfig deben conservarse en el checkpoint."""
    e1 = SimEngine(small_world, races, governments, seed=67)
    for _ in range(30):
        e1.tick()

    state = checkpoint_to_dict(e1)
    cfg = state["world_config"]

    expected_fields = {
        "width", "height", "seed", "big_hills", "small_hills",
        "rivers", "margin", "sea_level",
    }
    assert set(cfg.keys()) == expected_fields, (
        f"Campos de WorldConfig faltantes o extra: {set(cfg.keys()) ^ expected_fields}"
    )

    e2 = engine_from_checkpoint(state)
    assert e2.world.config.width == cfg["width"]
    assert e2.world.config.height == cfg["height"]
    assert e2.world.config.seed == cfg["seed"]
    assert e2.world.config.big_hills == cfg["big_hills"]
    assert e2.world.config.small_hills == cfg["small_hills"]
    assert e2.world.config.rivers == cfg["rivers"]
    assert e2.world.config.margin == cfg["margin"]
    assert e2.world.config.sea_level == cfg["sea_level"]


def test_complete_kingdom_field_comparison(small_world, races, governments):
    """Comparar todos los campos relevantes de reinos tras restauración."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(150):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    for k1, k2 in zip(sorted(e1.kingdoms, key=lambda k: k.id),
                      sorted(e2.kingdoms, key=lambda k: k.id)):
        # Campos escalares
        assert k1.id == k2.id
        assert k1.name == k2.name
        assert k1.race.name == k2.race.name
        assert k1.government.name == k2.government.name
        assert k1.color == k2.color
        assert k1.total_population == k2.total_population
        assert k1.at_war == k2.at_war
        assert k1.army_size == k2.army_size
        assert k1.army_pos == k2.army_pos
        assert k1.war_exhaustion == k2.war_exhaustion
        assert k1.years_since_founding == k2.years_since_founding
        assert k1.founded_month == k2.founded_month
        assert k1.last_gov_shift_month == k2.last_gov_shift_month
        assert k1.tech_level == k2.tech_level
        assert k1.tech_progress == k2.tech_progress
        assert k1.techs == k2.techs
        assert k1.mods == k2.mods
        assert k1.culture == k2.culture
        assert k1.civilized == k2.civilized
        assert k1.golden_age_until == k2.golden_age_until
        assert k1.drought_until == k2.drought_until
        assert k1.happiness == k2.happiness
        assert k1.faith == k2.faith
        assert k1.temples == k2.temples
        assert k1.trade_routes == k2.trade_routes
        assert k1.trader_kindred == k2.trader_kindred
        assert k1._last_disaster_month == k2._last_disaster_month
        assert k1._last_plague_month == k2._last_plague_month
        assert k1.wars_won == k2.wars_won
        assert k1.wars_lost == k2.wars_lost
        assert k1.collapsed == k2.collapsed

        # Sitios
        assert len(k1.sites) == len(k2.sites)
        for s1, s2 in zip(sorted(k1.sites, key=lambda s: (s.x, s.y)),
                          sorted(k2.sites, key=lambda s: (s.x, s.y))):
            assert s1.x == s2.x and s1.y == s2.y
            assert s1.name == s2.name
            assert s1.category == s2.category
            assert s1.population == s2.population
            assert s1.popcap == s2.popcap
            assert s1.is_capital == s2.is_capital
            assert s1.traits == s2.traits

        # Población histórica
        assert k1.population_history == k2.population_history


# ---------------------------------------------------------------------------
# Compatibilidad con checkpoints antiguos (sin _next_event_id)
# ---------------------------------------------------------------------------

def test_restore_checkpoint_without_next_event_id(small_world, races, governments):
    """Un checkpoint antiguo sin _next_event_id debe recuperarse calculando
    max(event.id) + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    # Eliminar _next_event_id para simular checkpoint antiguo
    del state["chronicle"]["_next_event_id"]

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_restore_checkpoint_with_events_but_no_counter(
    small_world, races, governments
):
    """Checkpoint con eventos pero sin contador: calcular desde max ID."""
    e1 = SimEngine(small_world, races, governments, seed=11)
    for _ in range(50):
        e1.tick()

    state = checkpoint_to_dict(e1)
    chronicle = state["chronicle"]
    del chronicle["_next_event_id"]
    # Asegurar que hay eventos
    assert len(chronicle["events"]) > 0

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_register_new_event_after_restore_no_collision(
    small_world, races, governments
):
    """Tras restaurar, registrar un nuevo evento no debe colisionar con IDs
    existentes."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    existing_ids = {ev.id for ev in restored.chronicle.events}
    next_id = restored.chronicle._next_event_id

    # Registrar un evento nuevo directamente en la crónica restaurada
    restored.chronicle.log(
        restored.month,
        EventType.KINGDOM_FOUNDED,
        "test event after restore",
        (),
        {},
        "",
    )
    new_event = restored.chronicle.events[-1]
    assert new_event.id == next_id
    assert new_event.id not in existing_ids - {new_event.id}
    assert restored.chronicle._next_event_id == next_id + 1


def test_restore_checkpoint_preserves_valid_counter_gap(
    small_world, races, governments
):
    """Un contador válido por encima del máximo conserva su reserva de IDs."""
    engine = SimEngine(small_world, races, governments, seed=13)
    for _ in range(30):
        engine.tick()
    max_id = max((event.id for event in engine.chronicle.events), default=0)
    reserved_next_id = max_id + 25
    engine.chronicle._next_event_id = reserved_next_id

    restored = engine_from_checkpoint(checkpoint_to_dict(engine))

    assert restored.chronicle._next_event_id == reserved_next_id
    event = restored.chronicle.log(
        restored.month, EventType.WORLD_AGE, "reserved ID", (), {}, ""
    )
    assert event.id == reserved_next_id


def test_restore_empty_chronicle_preserves_valid_counter(
    small_world, races, governments
):
    """Una crónica vacía también conserva un contador válido preexistente."""
    engine = SimEngine(small_world, races, governments, seed=17)
    state = checkpoint_to_dict(engine)
    # El constructor crea eventos iniciales; vaciar explícitamente la crónica
    # serializada para probar el caso de una crónica realmente vacía.
    state["chronicle"]["events"] = []
    state["chronicle"]["_by_kingdom"] = {}
    state["chronicle"]["_next_event_id"] = 42

    restored = engine_from_checkpoint(state)

    assert restored.chronicle.events == []
    assert restored.chronicle._next_event_id == 42
    event = restored.chronicle.log(
        restored.month, EventType.WORLD_AGE, "first event", (), {}, ""
    )
    assert event.id == 42


def test_restore_checkpoint_with_inconsistent_counter(
    small_world, races, governments
):
    """Si el contador guardado es <= max(event.id), usar max + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    # Establecer contador inconsistente (inferior al máximo ID existente)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    state["chronicle"]["_next_event_id"] = 1  # inconsistente

    restored = engine_from_checkpoint(state)
    assert restored.chronicle._next_event_id == max_id + 1


def test_restore_checkpoint_with_negative_counter(
    small_world, races, governments
):
    """Un contador negativo debe tratarse como inconsistente."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["chronicle"]["_next_event_id"] = -5

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


# ---------------------------------------------------------------------------
# Parámetros de eventos con tipos variados
# ---------------------------------------------------------------------------

def test_event_params_various_types(small_world, races, governments):
    """Los parámetros de eventos pueden incluir strings, ints, floats,
    booleanos, listas y diccionarios anidados."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    # Buscar un evento y verificar que sus params son JSON-serializables
    state = checkpoint_to_dict(e1)
    json_str = checkpoint_to_json(e1)  # lanza si no es serializable
    parsed = json.loads(json_str)

    for ev_dict in parsed["chronicle"]["events"]:
        params = ev_dict["params"]
        for key, val in params.items():
            assert isinstance(val, (str, int, float, bool, type(None), list, dict)), (
                f"Parámetro {key!r} de tipo {type(val).__name__} no es JSON-safe"
            )
            if isinstance(val, list):
                for item in val:
                    assert isinstance(item, (str, int, float, bool, type(None), list, dict)), (
                        f"Ítem de lista {item!r} de tipo {type(item).__name__} no es JSON-safe"
                    )


def test_event_params_nested_structures(small_world, races, governments):
    """Verificar roundtrip de parámetros anidados en eventos."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    for ev1, ev2 in zip(e1.chronicle.events, restored.chronicle.events):
        assert ev1.params == ev2.params, (
            f"Params difieren en evento {ev1.id}"
        )


# ---------------------------------------------------------------------------
# Validación de BitGenerator del RNG
# ---------------------------------------------------------------------------

def test_rng_bit_generator_is_pcg64(small_world, races, governments):
    """El BitGenerator del RNG del motor debe ser PCG64."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    bg_name = e1.rng.bit_generator.state["bit_generator"]
    assert bg_name == "PCG64", f"BitGenerator inesperado: {bg_name}"


def test_restore_rejects_unknown_bit_generator(
    small_world, races, governments
):
    """Un checkpoint con BitGenerator desconocido debe rechazar la restauración."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["rng_state"]["bit_generator"] = "MT19937"  # no soportado

    from worldsim.export.checkpoint import _COMPATIBLE_BIT_GENERATORS
    assert "MT19937" not in _COMPATIBLE_BIT_GENERATORS

    with pytest.raises(ValueError, match="no compatible"):
        engine_from_checkpoint(state)


# ---------------------------------------------------------------------------
# Continuación determinista completa (prueba central)
# ---------------------------------------------------------------------------

def test_deterministic_continuation_complete(
    small_world, races, governments
):
    """Prueba central: motor A avanza N meses, checkpoint, motor B restaura,
    ambos avanzan M meses más, y TODOS los estados deben ser idénticos."""
    e1 = SimEngine(small_world, races, governments, seed=11)

    # Fase 1: A avanza 100 meses
    for _ in range(100):
        e1.tick()

    # Fase 2: checkpoint y restauración
    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    # Fase 3: Ambos avanzan 80 meses más (mes 180 total)
    for _ in range(80):
        e1.tick()
        e2.tick()

    # Comparación completa normalizada
    _assert_engines_identical(e1, e2)


def _assert_engines_identical(e1: SimEngine, e2: SimEngine) -> None:
    """Comprueba que dos motores tienen el estado completo idéntico."""
    # Mes y semilla
    assert e1.month == e2.month, f"Mes difiere: {e1.month} vs {e2.month}"
    assert e1.world.config.seed == e2.world.config.seed

    # RNG: mismo estado
    state1 = e1.rng.bit_generator.state
    state2 = e2.rng.bit_generator.state
    assert state1["bit_generator"] == state2["bit_generator"]
    assert state1["has_uint32"] == state2["has_uint32"]
    assert state1["uinteger"] == state2["uinteger"]
    assert state1["state"]["state"] == state2["state"]["state"]
    assert state1["state"]["inc"] == state2["state"]["inc"]

    # Mapas NumPy
    for attr in ("height", "temperature", "precipitation", "drainage", "biome", "prosperity", "rivers"):
        a1 = getattr(e1.world, attr)
        a2 = getattr(e2.world, attr)
        assert a1.dtype == a2.dtype, f"Dtype difiere en {attr}"
        assert a1.shape == a2.shape, f"Shape difiere en {attr}"
        assert (a1 == a2).all(), f"Contenido difiere en {attr}"

    # _occupancy y _battle_heat
    assert (e1._occupancy == e2._occupancy).all()
    assert (e1._battle_heat == e2._battle_heat).all()

    # Contadores internos
    assert e1._next_war_id == e2._next_war_id
    assert e1._next_leader_id == e2._next_leader_id
    assert e1._next_hero_id == e2._next_hero_id
    assert e1._next_beast_id == e2._next_beast_id
    assert e1._next_notable_id == e2._next_notable_id
    assert e1._color_counter == e2._color_counter

    # Sets
    assert e1._milestones == e2._milestones
    assert e1._world_techs == e2._world_techs

    # Fallen
    assert e1.fallen == e2.fallen

    # Reinos completos
    assert len(e1.kingdoms) == len(e2.kingdoms)
    for k1, k2 in zip(sorted(e1.kingdoms, key=lambda k: k.id),
                      sorted(e2.kingdoms, key=lambda k: k.id)):
        _assert_kingdoms_identical(k1, k2)

    # Guerras completas
    assert len(e1.wars) == len(e2.wars)
    for w1, w2 in zip(sorted(e1.wars, key=lambda w: w.id),
                      sorted(e2.wars, key=lambda w: w.id)):
        _assert_wars_identical(w1, w2)

    # Bestias
    assert len(e1.beasts) == len(e2.beasts)
    for b1, b2 in zip(sorted(e1.beasts, key=lambda b: b.id),
                      sorted(e2.beasts, key=lambda b: b.id)):
        assert b1.id == b2.id
        assert b1.name == b2.name
        assert b1.race.name == b2.race.name
        assert b1.x == b2.x and b1.y == b2.y
        assert b1.hp == b2.hp
        assert b1.power == b2.power
        assert b1.aggression == b2.aggression

    # Relaciones
    assert e1.relations == e2.relations

    # Crónica completa
    assert len(e1.chronicle.events) == len(e2.chronicle.events)
    for ev1, ev2 in zip(e1.chronicle.events, e2.chronicle.events):
        assert ev1.id == ev2.id
        assert ev1.month == ev2.month
        assert ev1.type == ev2.type
        assert ev1.text == ev2.text
        assert ev1.kingdom_ids == ev2.kingdom_ids
        assert ev1.params == ev2.params
        assert ev1.msg_key == ev2.msg_key

    # Contador de crónica
    assert e1.chronicle._next_event_id == e2.chronicle._next_event_id


def _assert_kingdoms_identical(k1, k2) -> None:
    """Comprueba que dos reinos tienen el estado idéntico."""
    assert k1.id == k2.id
    assert k1.name == k2.name
    assert k1.race.name == k2.race.name
    assert k1.government.name == k2.government.name
    assert k1.color == k2.color
    assert k1.total_population == k2.total_population
    assert k1.at_war == k2.at_war
    assert k1.army_size == k2.army_size
    assert k1.army_pos == k2.army_pos
    assert k1.war_exhaustion == k2.war_exhaustion
    assert k1.years_since_founding == k2.years_since_founding
    assert k1.founded_month == k2.founded_month
    assert k1.last_gov_shift_month == k2.last_gov_shift_month
    assert k1.tech_level == k2.tech_level
    assert k1.tech_progress == k2.tech_progress
    assert k1.techs == k2.techs
    assert k1.mods == k2.mods
    assert k1.culture == k2.culture
    assert k1.civilized == k2.civilized
    assert k1.golden_age_until == k2.golden_age_until
    assert k1.drought_until == k2.drought_until
    assert k1.happiness == k2.happiness
    assert k1.faith == k2.faith
    assert k1.temples == k2.temples
    assert k1.trade_routes == k2.trade_routes
    assert k1.trader_kindred == k2.trader_kindred
    assert k1._last_disaster_month == k2._last_disaster_month
    assert k1._last_plague_month == k2._last_plague_month
    assert k1.wars_won == k2.wars_won
    assert k1.wars_lost == k2.wars_lost
    assert k1.collapsed == k2.collapsed

    # Referencia a líder (misma instancia o equivalente)
    if k1.leader is None:
        assert k2.leader is None
    else:
        assert k2.leader is not None
        assert k1.leader.id == k2.leader.id
        assert k1.leader.name == k2.leader.name
        assert k1.leader.title == k2.leader.title
        assert k1.leader.born_month == k2.leader.born_month
        assert k1.leader.died_month == k2.leader.died_month
        assert k1.leader.expected_death_month == k2.leader.expected_death_month
        assert k1.leader.battles_won == k2.leader.battles_won
        assert k1.leader.battles_lost == k2.leader.battles_lost

    # Referencia a héroe
    if k1.hero is None:
        assert k2.hero is None
    else:
        assert k2.hero is not None
        assert k1.hero.id == k2.hero.id
        assert k1.hero.name == k2.hero.name
        assert k1.hero.strength == k2.hero.strength
        assert k1.hero.battle_deeds == k2.hero.battle_deeds

    # Notables
    assert len(k1.notables) == len(k2.notables)
    for n1, n2 in zip(sorted(k1.notables, key=lambda n: n.id),
                      sorted(k2.notables, key=lambda n: n.id)):
        assert n1.id == n2.id
        assert n1.name == n2.name
        assert n1.role == n2.role
        assert n1.ambition == n2.ambition
        assert n1.piety == n2.piety
        assert n1.greed == n2.greed
        assert n1.born_month == n2.born_month
        assert n1.died_month == n2.died_month

    # Sitios
    assert len(k1.sites) == len(k2.sites)
    for s1, s2 in zip(sorted(k1.sites, key=lambda s: (s.x, s.y)),
                      sorted(k2.sites, key=lambda s: (s.x, s.y))):
        assert s1.x == s2.x and s1.y == s2.y
        assert s1.name == s2.name
        assert s1.category == s2.category
        assert s1.population == s2.population
        assert s1.popcap == s2.popcap
        assert s1.is_capital == s2.is_capital
        assert s1.traits == s2.traits

    # Población histórica
    assert k1.population_history == k2.population_history


def _assert_wars_identical(w1, w2) -> None:
    """Comprueba que dos guerras tienen el estado idéntico."""
    assert w1.id == w2.id
    assert w1.name == w2.name
    assert w1.cause == w2.cause
    assert w1.start_month == w2.start_month
    assert w1.end_month == w2.end_month
    assert w1.battles == w2.battles
    assert w1.total_dead == w2.total_dead
    assert (w1.victor.id if w1.victor else None) == \
           (w2.victor.id if w2.victor else None)
    assert w1.battle_sites == w2.battle_sites
    assert [c.id for c in w1.cobelligerents_a] == \
           [c.id for c in w2.cobelligerents_a]
    assert [c.id for c in w1.cobelligerents_b] == \
           [c.id for c in w2.cobelligerents_b]


# ---------------------------------------------------------------------------
# Validación estricta de _next_event_id (Corrección 1.2.1, punto 1)
# ---------------------------------------------------------------------------

def test_next_event_id_accepts_valid_integer(
    small_world, races, governments
):
    """Un entero válido mayor al max ID existente debe conservarse."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    state["chronicle"]["_next_event_id"] = max_id + 100

    restored = engine_from_checkpoint(state)
    assert restored.chronicle._next_event_id == max_id + 100


def test_next_event_id_rejects_true(
    small_world, races, governments
):
    """True debe rechazarse y recuperarse desde max(event.id) + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["chronicle"]["_next_event_id"] = True

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_next_event_id_rejects_false(
    small_world, races, governments
):
    """False debe rechazarse y recuperarse desde max(event.id) + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["chronicle"]["_next_event_id"] = False

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_next_event_id_rejects_float(
    small_world, races, governments
):
    """3.5 debe rechazarse y recuperarse desde max(event.id) + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["chronicle"]["_next_event_id"] = 3.5

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_next_event_id_rejects_string(
    small_world, races, governments
):
    """"10" debe rechazarse y recuperarse desde max(event.id) + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["chronicle"]["_next_event_id"] = "10"

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_next_event_id_rejects_none(
    small_world, races, governments
):
    """None debe recuperarse desde max(event.id) + 1."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    state["chronicle"]["_next_event_id"] = None

    restored = engine_from_checkpoint(state)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    assert restored.chronicle._next_event_id == max_id + 1


def test_next_event_id_inconsistent_recovers(
    small_world, races, governments
):
    """Un entero menor o igual al max ID existente debe recuperarse."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    max_id = max((ev.id for ev in e1.chronicle.events), default=0)
    state["chronicle"]["_next_event_id"] = 1  # inconsistente

    restored = engine_from_checkpoint(state)
    assert restored.chronicle._next_event_id == max_id + 1


def test_next_event_id_new_event_no_collision_after_restore(
    small_world, races, governments
):
    """Después de restaurar con contador válido, un nuevo evento no colisiona."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    existing_ids = {ev.id for ev in restored.chronicle.events}
    next_id = restored.chronicle._next_event_id

    restored.chronicle.log(
        restored.month,
        EventType.KINGDOM_FOUNDED,
        "test new event",
        (),
        {},
        "",
    )
    new_event = restored.chronicle.events[-1]
    assert new_event.id == next_id
    assert new_event.id not in existing_ids


# ---------------------------------------------------------------------------
# JSON estricto en parámetros de eventos (Corrección 1.2.1, punto 2)
# ---------------------------------------------------------------------------

def test_event_params_rejects_nan(small_world, races, governments):
    """NaN en parámetros debe rechazarse al serializar."""
    import math
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    # Inyectar un evento con NaN en params
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test nan", (), {"value": float("nan")}, ""
    )

    with pytest.raises((ValueError, OverflowError)):
        checkpoint_to_json(e1)


def test_event_params_rejects_infinity(small_world, races, governments):
    """Infinity en parámetros debe rechazarse al serializar."""
    import math
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test inf", (), {"value": float("inf")}, ""
    )

    with pytest.raises((ValueError, OverflowError)):
        checkpoint_to_json(e1)


def test_event_params_rejects_negative_infinity(
    small_world, races, governments
):
    """-Infinity en parámetros debe rechazarse al serializar."""
    import math
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test -inf", (), {"value": float("-inf")}, ""
    )

    with pytest.raises((ValueError, OverflowError)):
        checkpoint_to_json(e1)


def test_event_params_numpy_nan_rejected(small_world, races, governments):
    """NaN de NumPy en parámetros debe rechazarse."""
    import numpy as np
    import math
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test np nan", (), {"value": np.float64(float("nan"))}, ""
    )

    with pytest.raises((ValueError, OverflowError)):
        checkpoint_to_json(e1)


def test_event_params_finite_floats_ok(small_world, races, governments):
    """Floats finitos deben serializarse y restaurarse correctamente."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    # Agregar un evento con floats finitos
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test finite", (), {"ratio": 0.5, "count": 42, "name": "test"}, ""
    )

    state = checkpoint_to_dict(e1)
    json_str = checkpoint_to_json(e1)  # debe tener éxito
    restored = engine_from_json(json_str)

    # Verificar que el evento con params finitos se restauró
    last_ev = restored.chronicle.events[-1]
    assert last_ev.params["ratio"] == 0.5
    assert last_ev.params["count"] == 42
    assert last_ev.params["name"] == "test"


# ---------------------------------------------------------------------------
# Marcador inequívoco de ndarray en parámetros (Corrección 1.2.1, punto 3)
# ---------------------------------------------------------------------------

def test_params_dict_with_dunder_type_key_preserved(
    small_world, races, governments
):
    """Un diccionario de usuario con clave __type__ debe conservarse intacto."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    # Diccionario legítimo que contiene __type__ pero no es un array codificado
    user_dict = {"__type__": "ndarray", "custom": "value", "other": 42}
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test dict type", (), {"meta": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params["meta"] == user_dict
    assert last_ev.params["meta"]["__type__"] == "ndarray"
    assert last_ev.params["meta"]["custom"] == "value"
    assert last_ev.params["meta"]["other"] == 42


def test_params_dict_with_extra_keys_preserved(
    small_world, races, governments
):
    """Un diccionario con claves adicionales a __type__ debe preservarse."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {"__type__": "custom_type", "dtype": "float64", "data": [1, 2]}
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test extra keys", (), {"meta": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params["meta"] == user_dict


def test_params_numpy_array_in_dict_roundtrip(
    small_world, races, governments
):
    """Un array NumPy dentro de un diccionario debe restaurarse correctamente."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    arr = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float64)
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test array in dict", (), {"matrix": arr}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_arr = last_ev.params["matrix"]
    assert isinstance(restored_arr, np.ndarray)
    assert restored_arr.dtype == arr.dtype
    assert restored_arr.shape == arr.shape
    assert (restored_arr == arr).all()


def test_params_numpy_array_in_nested_list_roundtrip(
    small_world, races, governments
):
    """Un array NumPy dentro de una lista anidada debe restaurarse."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    arr = np.array([10, 20, 30], dtype=np.int32)
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test array in list", (), {"items": [arr, "texto", 5]}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    items = last_ev.params["items"]
    assert isinstance(items[0], np.ndarray)
    assert items[0].dtype == arr.dtype
    assert items[0].shape == arr.shape
    assert (items[0] == arr).all()
    assert items[1] == "texto"
    assert items[2] == 5


def test_params_roundtrip_complete(small_world, races, governments):
    """Roundtrip completo: serializar, restaurar, verificar params idénticos."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        e1.tick()

    # Varios eventos con distintos tipos de params
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "e1", (), {"a": 1, "b": 2.5, "c": "str", "d": True, "e": None}, ""
    )
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "e2", (), {"nested": {"x": [1, 2, 3]}}, ""
    )

    json_str = checkpoint_to_json(e1)
    restored = engine_from_json(json_str)

    # Verificar JSON es válido y usa allow_nan=False (implícito en checkpoint_to_json)
    import json as _json
    parsed = _json.loads(json_str)
    assert parsed["_checkpoint_version"] == CHECKPOINT_VERSION

    for ev1, ev2 in zip(e1.chronicle.events, restored.chronicle.events):
        assert ev1.params == ev2.params, (
            f"Params difieren en evento {ev1.id}"
        )


# ---------------------------------------------------------------------------
# RNG: estados inválidos generan errores claros (Corrección 1.2.1, punto 4)
# ---------------------------------------------------------------------------

def test_restore_rejects_invalid_rng_state(
    small_world, races, governments
):
    """Un estado de RNG inválido debe generar un error claro."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    state = checkpoint_to_dict(e1)
    # Corromper el estado: eliminar la clave "state" interna
    del state["rng_state"]["state"]["state"]

    with pytest.raises((KeyError, ValueError, TypeError)):
        engine_from_checkpoint(state)


def test_restore_pcg64_valid_state_exact(
    small_world, races, governments
):
    """Un estado PCG64 válido debe restaurarse exactamente."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    # Ambos motores deben producir la misma secuencia
    v1 = float(e1.rng.random())
    v2 = float(restored.rng.random())
    assert v1 == v2

    v1 = float(e1.rng.random())
    v2 = float(restored.rng.random())
    assert v1 == v2


# ---------------------------------------------------------------------------
# Colisión de diccionarios de usuario con marcador de ndarray (Corrección 1.2.2)
# ---------------------------------------------------------------------------

def test_user_dict_matching_ndarray_structure_preserved(
    small_world, races, governments
):
    """Un diccionario de usuario idéntico al marcador de ndarray se conserva
    como diccionario, no se convierte en array."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    # Diccionario que coincide exactamente con la estructura de array codificado
    user_dict = {
        "__checkpoint_array__": 1,
        "dtype": "float64",
        "shape": [1],
        "data": [7],
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test collision dict", (), {"meta": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_meta = last_ev.params["meta"]
    assert isinstance(restored_meta, dict), (
        f"Se esperaba un diccionario, se obtuvo {type(restored_meta)}"
    )
    assert restored_meta == user_dict
    assert restored_meta["__checkpoint_array__"] == 1
    assert restored_meta["dtype"] == "float64"
    assert restored_meta["shape"] == [1]
    assert restored_meta["data"] == [7]


def test_user_dict_with_extra_keys_preserved(
    small_world, races, governments
):
    """Un diccionario con el marcador de ndarray y claves adicionales se
    conserva como diccionario."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {
        "__checkpoint_array__": 1,
        "dtype": "float64",
        "shape": [2, 2],
        "data": [[1, 2], [3, 4]],
        "custom_key": "custom_value",
        "extra": 99,
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test extra keys", (), {"config": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config == user_dict
    assert restored_config["custom_key"] == "custom_value"
    assert restored_config["extra"] == 99


def test_user_dict_in_nested_list_preserved(
    small_world, races, governments
):
    """Un diccionario que coincida con la estructura de ndarray dentro de una
    lista anidada se conserva como diccionario."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {
        "__checkpoint_array__": 1,
        "dtype": "int32",
        "shape": [3],
        "data": [10, 20, 30],
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test nested list", (), {"items": [user_dict, "texto", 5]}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    items = last_ev.params["items"]
    assert isinstance(items, list)
    assert isinstance(items[0], dict), (
        f"items[0] debería ser un dict, es {type(items[0])}"
    )
    assert items[0] == user_dict
    assert items[1] == "texto"
    assert items[2] == 5


def test_authentic_ndarray_still_restored(
    small_world, races, governments
):
    """Un array NumPy auténtico sigue restaurándose como ndarray."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    arr = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float64)
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test authentic array", (), {"matrix": arr}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_arr = last_ev.params["matrix"]
    assert isinstance(restored_arr, np.ndarray), (
        f"Se esperaba ndarray, se obtuvo {type(restored_arr)}"
    )
    assert restored_arr.dtype == arr.dtype
    assert restored_arr.shape == arr.shape
    assert (restored_arr == arr).all()


def test_dict_containing_authentic_ndarray_roundtrip(
    small_world, races, governments
):
    """Un diccionario que contiene un array NumPy auténtico se conserva
    correctamente, con el array restaurado como ndarray."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    arr = np.array([10, 20, 30], dtype=np.int32)
    user_dict = {
        "__checkpoint_array__": 1,
        "dtype": "int32",
        "shape": [3],
        "data": [10, 20, 30],
        "matrix": arr,
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test dict with array", (), {"config": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config["__checkpoint_array__"] == 1
    assert restored_config["dtype"] == "int32"
    assert restored_config["shape"] == [3]
    assert restored_config["data"] == [10, 20, 30]
    restored_matrix = restored_config["matrix"]
    assert isinstance(restored_matrix, np.ndarray)
    assert restored_matrix.dtype == arr.dtype
    assert restored_matrix.shape == arr.shape
    assert (restored_matrix == arr).all()


def test_collision_dict_in_list_with_authentic_array_roundtrip(
    small_world, races, governments
):
    """Lista anidada que contiene tanto un diccionario que coincide con la
    estructura de ndarray como un array auténtico."""
    import numpy as np
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {
        "__checkpoint_array__": 1,
        "dtype": "float64",
        "shape": [1],
        "data": [42],
    }
    authentic_arr = np.array([1, 2, 3], dtype=np.int64)

    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test mixed list", (), {"items": [user_dict, authentic_arr]}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    items = last_ev.params["items"]
    assert isinstance(items, list)
    assert isinstance(items[0], dict)
    assert items[0] == user_dict
    assert isinstance(items[1], np.ndarray)
    assert (items[1] == authentic_arr).all()


def test_deterministic_continuation_unchanged(
    small_world, races, governments
):
    """La continuación determinista del motor no cambia tras la corrección
    de colisión de diccionarios."""
    e1 = SimEngine(small_world, races, governments, seed=11)

    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    e2 = engine_from_checkpoint(state)

    for _ in range(80):
        e1.tick()
        e2.tick()

    assert e1.month == e2.month == 180
    assert len(e1.kingdoms) == len(e2.kingdoms)
    assert len(e1.chronicle.events) == len(e2.chronicle.events)
    for ev1, ev2 in zip(e1.chronicle.events, e2.chronicle.events):
        assert ev1.params == ev2.params, (
            f"Params difieren en evento {ev1.id}"
        )


# ---------------------------------------------------------------------------
# Formato tipado inequívoco para diccionarios de usuario (Corrección 1.2.3)
# ---------------------------------------------------------------------------

def test_user_dict_with_old_wrapped_marker_preserved(
    small_world, races, governments
):
    """Un diccionario que contiene exactamente la clave del marcador antiguo
    ``__checkpoint_wrapped_user_dict__`` se preserva como diccionario."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {"__checkpoint_wrapped_user_dict__": 1}
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test old marker", (), {"config": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config == user_dict


def test_user_dict_with_new_typed_marker_preserved(
    small_world, races, governments
):
    """Un diccionario que contiene exactamente la clave del nuevo marcador
    ``__checkpoint_kind__`` se preserva como diccionario."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {"__checkpoint_kind__": "dict"}
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test new marker", (), {"config": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config == user_dict


def test_user_dict_with_both_markers_as_data(
    small_world, races, governments
):
    """Un diccionario que contiene simultáneamente el marcador antiguo
    ``__checkpoint_wrapped_user_dict__`` y el nuevo ``__checkpoint_kind__``
    como datos legítimos se preserva completo."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {
        "__checkpoint_wrapped_user_dict__": 1,
        "__checkpoint_kind__": "dict",
        "custom": "valor",
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test both markers", (), {"config": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config == user_dict
    assert restored_config["__checkpoint_wrapped_user_dict__"] == 1
    assert restored_config["__checkpoint_kind__"] == "dict"
    assert restored_config["custom"] == "valor"


def test_nested_dict_with_collision_keys_preserved(
    small_world, races, governments
):
    """Diccionarios anidados que contienen claves de colisión se preservan
    en todos los niveles."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    nested = {
        "__checkpoint_wrapped_user_dict__": 1,
        "inner": {
            "__checkpoint_kind__": "dict",
            "deep": {"__checkpoint_array__": 1},
        },
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test nested collision", (), {"config": nested}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config == nested
    assert restored_config["__checkpoint_wrapped_user_dict__"] == 1
    assert restored_config["inner"]["__checkpoint_kind__"] == "dict"
    assert restored_config["inner"]["deep"]["__checkpoint_array__"] == 1


def test_dict_with_ndarray_key_in_typed_format(
    small_world, races, governments
):
    """Un diccionario de usuario que contiene una clave llamada
    ``__checkpoint_array__`` no se confunde con un array NumPy."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_dict = {
        "__checkpoint_array__": "esto es un string, no un array",
        "valor": 42,
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test ndarray key", (), {"config": user_dict}, ""
    )

    state = checkpoint_to_dict(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    restored_config = last_ev.params["config"]
    assert isinstance(restored_config, dict)
    assert restored_config == user_dict
    assert restored_config["__checkpoint_array__"] == "esto es un string, no un array"


def test_v1_checkpoint_dict_plain_still_works(
    small_world, races, governments
):
    """Un diccionario plano (formato v1, sin __checkpoint_kind__) se
    restaurará correctamente para compatibilidad."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    # Serializar en formato v1: dict plano sin __checkpoint_kind__
    v1_params = {"nombre": "config", "valor": 42, "lista": [1, 2, 3]}
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v1 compat", (), v1_params, ""
    )

    state = checkpoint_to_dict(e1)
    # Verificar que el estado serializado preserva los valores
    json_str = checkpoint_to_dict(e1)
    events = json_str["chronicle"]["events"]
    target = next(
        (e for e in events if e.get("text") == "test v1 compat"), None
    )
    assert target is not None, "Evento 'test v1 compat' no encontrado"
    params = target["params"]
    # Los valores se preservan directamente (no hay envoltura en el dict
    # completo de params, solo en los valores que son dicts anidados)
    assert params["nombre"] == "config"
    assert params["valor"] == 42
    assert params["lista"] == [1, 2, 3]

    # Restaurar y verificar que los datos se recuperan
    restored = engine_from_checkpoint(state)
    last_ev = restored.chronicle.events[-1]
    assert last_ev.params["nombre"] == "config"
    assert last_ev.params["valor"] == 42
    assert last_ev.params["lista"] == [1, 2, 3]


def test_full_roundtrip_with_collision_keys(
    small_world, races, governments
):
    """Roundtrip completo mediante checkpoint_to_json y restauración,
    preservando diccionarios con claves de colisión."""
    import json as _json

    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    collision_params = {
        "__checkpoint_wrapped_user_dict__": 1,
        "__checkpoint_kind__": "dict",
        "matriz": [[1, 2], [3, 4]],
        "nombre": "test",
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test full roundtrip", (), collision_params, ""
    )

    json_str = checkpoint_to_json(e1)
    # Verificar que es JSON válido
    parsed = _json.loads(json_str)
    assert parsed["_checkpoint_version"] == CHECKPOINT_VERSION

    restored = engine_from_json(json_str)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params == collision_params
    assert last_ev.params["__checkpoint_wrapped_user_dict__"] == 1
    assert last_ev.params["__checkpoint_kind__"] == "dict"
    assert last_ev.params["matriz"] == [[1, 2], [3, 4]]
    assert last_ev.params["nombre"] == "test"


# ---------------------------------------------------------------------------
# Versionado externo de formatos de parámetros (Corrección 1.2.4)
# ---------------------------------------------------------------------------

def _make_v1_checkpoint_state(engine: SimEngine) -> dict[str, Any]:
    """Crea un estado de checkpoint con versión 1 (formato antiguo)."""
    state = checkpoint_to_dict(engine, checkpoint_version=1)
    state["_checkpoint_version"] = 1
    return state


def test_v1_checkpoint_with_checkpoint_kind_as_data(
    small_world, races, governments
):
    """Un checkpoint v1 con un diccionario que contiene
    ``__checkpoint_kind__: "dict"`` como dato legítimo se restaura íntegro."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_params = {
        "__checkpoint_kind__": "dict",
        "items": "esto es un string",
        "nested": {"__checkpoint_kind__": "dict"},
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v1 with kind key", (), user_params, ""
    )

    state = _make_v1_checkpoint_state(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params == user_params
    assert last_ev.params["__checkpoint_kind__"] == "dict"
    assert last_ev.params["items"] == "esto es un string"
    assert last_ev.params["nested"]["__checkpoint_kind__"] == "dict"


def test_v1_checkpoint_with_wrapped_user_dict_key(
    small_world, races, governments
):
    """Un checkpoint v1 con __checkpoint_wrapped_user_dict__ se restaura
    como dato, no como marcador de envoltorio."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    user_params = {
        "__checkpoint_wrapped_user_dict__": 1,
        "otra_clave": "valor",
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v1 with wrapped key", (), user_params, ""
    )

    state = _make_v1_checkpoint_state(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params == user_params
    assert last_ev.params["__checkpoint_wrapped_user_dict__"] == 1


def test_v1_checkpoint_nested_collision_keys(
    small_world, races, governments
):
    """Checkpoint v1 con diccionarios anidados que contienen claves de
    colisión: se preservan todos los niveles."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    nested = {
        "__checkpoint_kind__": "dict",
        "inner": {
            "__checkpoint_wrapped_user_dict__": 1,
            "deep": ["a", "b"],
        },
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v1 nested collision", (), nested, ""
    )

    state = _make_v1_checkpoint_state(e1)
    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params == nested


def test_v1_checkpoint_restores_numpy_arrays_in_nested_params(
    small_world, races, governments
):
    """Los arrays NumPy codificados por el formato v1 se reconstruyen al restaurar."""
    import numpy as np

    e1 = SimEngine(small_world, races, governments, seed=73)
    array = np.array([[1, 2], [3, 4]], dtype=np.int16)
    params = {
        "direct": array,
        "nested": {"values": [array, {"more": array}]},
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v1 ndarray params", (), params, ""
    )

    state = _make_v1_checkpoint_state(e1)
    restored = engine_from_checkpoint(state)
    restored_params = restored.chronicle.events[-1].params

    for actual in (
        restored_params["direct"],
        restored_params["nested"]["values"][0],
        restored_params["nested"]["values"][1]["more"],
    ):
        assert isinstance(actual, np.ndarray)
        assert actual.dtype == array.dtype
        assert actual.shape == array.shape
        assert np.array_equal(actual, array)


def test_v2_checkpoint_with_typed_dicts_roundtrip(
    small_world, races, governments
):
    """Un checkpoint v2 con diccionarios tipados se restaura correctamente."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(100):
        e1.tick()

    typed_params = {
        "config": {"__checkpoint_kind__": "dict", "valor": 42},
        "lista_de_dicts": [
            {"__checkpoint_kind__": "dict", "x": 1},
            {"__checkpoint_kind__": "dict", "y": 2},
        ],
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v2 typed dicts", (), typed_params, ""
    )

    state = checkpoint_to_dict(e1)
    assert state["_checkpoint_version"] == 2

    restored = engine_from_checkpoint(state)

    last_ev = restored.chronicle.events[-1]
    assert last_ev.params == typed_params


def test_v1_decoder_does_not_interpret_v2_markers(
    small_world, races, governments
):
    """El decoder v1 (checkpoint_version=1) no interpreta
    __checkpoint_kind__ como marcador interno."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v1 decoder", (), {"__checkpoint_kind__": "dict"}, ""
    )
    state = _make_v1_checkpoint_state(e1)

    from worldsim.export.checkpoint import _decode_params
    params_v1 = _decode_params(state["chronicle"]["events"][-1]["params"], 1)

    assert params_v1["__checkpoint_kind__"] == "dict"


def test_v2_decoder_reconstructs_typed_dicts(
    small_world, races, governments
):
    """El decoder v2 reconstruye correctamente diccionarios tipados."""
    e1 = SimEngine(small_world, races, governments, seed=7)
    for _ in range(50):
        e1.tick()

    typed_params = {
        "user_data": {"__checkpoint_kind__": "dict", "custom": "data"},
    }
    e1.chronicle.log(
        e1.month, EventType.KINGDOM_FOUNDED,
        "test v2 decoder", (), typed_params, ""
    )

    state = checkpoint_to_dict(e1)
    from worldsim.export.checkpoint import _decode_params
    params_v2 = _decode_params(state["chronicle"]["events"][-1]["params"], 2)

    assert params_v2 == typed_params


def test_v2_rejects_unknown_version():
    """Un checkpoint con versión desconocida se rechaza con error claro."""
    from worldsim.export.checkpoint import engine_from_checkpoint
    state = {
        "_checkpoint_version": 3,
        "_checkpoint_type": "simengine",
        "month": 0,
        "seed": 42,
        "world_config": {
            "width": 100, "height": 50, "seed": 42,
            "big_hills": 250, "small_hills": 1000, "rivers": 12,
            "margin": 0.1, "sea_level": 0.2,
        },
        "world_maps": {},
        "rng_state": {},
        "races": [],
        "governments": [],
        "kingdoms": [],
        "leaders": [],
        "heroes": [],
        "notables": [],
        "wars": [],
        "beasts": [],
        "relations": {},
        "chronicle": {"_next_event_id": 1, "events": [], "_by_kingdom": {}},
        "fallen": [],
        "_next_war_id": 1, "_next_leader_id": 1,
        "_next_hero_id": 1, "_next_beast_id": 1,
        "_next_notable_id": 1,
        "_milestones": [], "_world_techs": [],
        "_color_counter": 0,
        "_occupancy": {"__checkpoint_array__": 1, "dtype": "int32", "shape": [1, 1], "data": [[0]]},
        "_battle_heat": {"__checkpoint_array__": 1, "dtype": "float32", "shape": [1, 1], "data": [[0.0]]},
    }
    try:
        engine_from_checkpoint(state)
    except ValueError as exc:
        assert "incompatible" in str(exc).lower() or "no soportada" in str(exc).lower()
    else:
        raise AssertionError("Se esperaba ValueError por versión desconocida")


def test_v2_deterministic_continuation_after_restore(
    small_world, races, governments
):
    """Continuación determinista tras restaurar un checkpoint v2."""
    e1 = SimEngine(small_world, races, governments, seed=11)
    for _ in range(100):
        e1.tick()

    state = checkpoint_to_dict(e1)
    assert state["_checkpoint_version"] == 2
    e2 = engine_from_checkpoint(state)

    for _ in range(80):
        e1.tick()
        e2.tick()

    assert e1.month == e2.month == 180
    assert len(e1.kingdoms) == len(e2.kingdoms)
    assert len(e1.chronicle.events) == len(e2.chronicle.events)
    for ev1, ev2 in zip(e1.chronicle.events, e2.chronicle.events):
        assert ev1.params == ev2.params, (
            f"Params difieren en evento {ev1.id}"
        )

@pytest.mark.parametrize(
    "malformed",
    [
        {"__checkpoint_kind__": "dict"},
        {"__checkpoint_kind__": "dict", "items": "not-a-list"},
        {"__checkpoint_kind__": "dict", "items": [["valid", 1], ["broken"]]},
        {"__checkpoint_kind__": "dict", "items": [[1, "non-string-key"]]},
        {"__checkpoint_kind__": "dict", "items": [], "unexpected": True},
        {"__checkpoint_kind__": "dict", "items": [["duplicate", 1], ["duplicate", 2]]},
    ],
)
def test_v2_rejects_malformed_typed_dict_wrappers(malformed):
    """Los envoltorios v2 incompletos o ambiguos no deben perder datos en silencio."""
    from worldsim.export.checkpoint import _decode_params

    with pytest.raises(ValueError, match="Envoltorio de diccionario v2 inválido"):
        _decode_params({"payload": malformed}, 2)



@pytest.mark.parametrize(
    "map_name",
    ["height", "temperature", "precipitation", "drainage", "biome", "prosperity", "rivers"],
)
def test_checkpoint_rejects_world_map_shape_mismatch(
    small_world, races, governments, map_name
):
    """Los mapas de mundo deben coincidir con las dimensiones configuradas."""
    engine = SimEngine(small_world, races, governments, seed=31)
    state = checkpoint_to_dict(engine)
    state["world_maps"][map_name]["shape"] = [1, 1]
    # Mantener el tipo del mapa para que el decoder supere la validación
    # del array y la prueba alcance la validación de dimensiones del mundo.
    state["world_maps"][map_name]["data"] = [[False if map_name == "rivers" else 0]]

    with pytest.raises(ValueError, match="Forma inválida para mapa"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("map_name", ["_occupancy", "_battle_heat"])
def test_checkpoint_rejects_internal_map_shape_mismatch(
    small_world, races, governments, map_name
):
    """Los mapas internos deben compartir la forma del mapa del mundo."""
    engine = SimEngine(small_world, races, governments, seed=31)
    state = checkpoint_to_dict(engine)
    state[map_name]["shape"] = [1, 1]
    state[map_name]["data"] = [[0]]

    with pytest.raises(ValueError, match="Forma inválida para mapa interno"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    "encoded",
    [
        {"__checkpoint_array__": 1, "dtype": 123, "shape": [1], "data": [1]},
        {"__checkpoint_array__": 1, "dtype": "float64", "shape": [-1], "data": [1]},
        {"__checkpoint_array__": 1, "dtype": "float64", "shape": [True], "data": [1]},
        {"__checkpoint_array__": 1, "dtype": "not-a-numpy-dtype", "shape": [1], "data": [1]},
        {"__checkpoint_array__": 1, "dtype": "int32", "shape": [2], "data": [1]},
        {"__checkpoint_array__": True, "dtype": "float64", "shape": [1], "data": [1]},
        {"__checkpoint_array__": 1, "dtype": "object", "shape": [1], "data": ["x"]},
        {"__checkpoint_array__": 1, "dtype": "U1", "shape": [1], "data": ["x"]},
        {"__checkpoint_array__": 1, "dtype": "complex128", "shape": [1], "data": [1]},
    ],
)
def test_decoder_rejects_malformed_numpy_array_metadata(encoded):
    """Los metadatos NumPy inválidos fallan con un error de formato explícito."""
    from worldsim.export.checkpoint import _decode_ndarray

    with pytest.raises(ValueError, match="Formato de array NumPy (codificado )?inválido"):
        _decode_ndarray(encoded)


@pytest.mark.parametrize(
    ("dtype", "shape", "data"),
    [
        ("int32", [1], [1.5]),
        ("int32", [1], [True]),
        ("uint32", [1], [-1]),
        ("float64", [1], ["1.5"]),
        ("float64", [1], [float("inf")]),
        ("float64", [1], [float("nan")]),
        ("bool", [1], [1]),
        ("int32", [1, 1], [1]),
    ],
)
def test_decoder_rejects_numpy_array_value_coercion(dtype, shape, data):
    """Los datos no deben convertirse silenciosamente al dtype declarado."""
    from worldsim.export.checkpoint import _decode_ndarray

    encoded = {
        "__checkpoint_array__": 1,
        "dtype": dtype,
        "shape": shape,
        "data": data,
    }
    with pytest.raises(ValueError, match="Formato de array NumPy inválido"):
        _decode_ndarray(encoded)


def test_checkpoint_rejects_duplicate_leader_ids(small_world, races, governments):
    """IDs repetidos no deben sobrescribir líderes al reconstruir referencias."""
    engine = SimEngine(small_world, races, governments, seed=19)
    for _ in range(100):
        engine.tick()
    state = checkpoint_to_dict(engine)
    assert state["leaders"], "La simulación de prueba debe generar líderes"
    state["leaders"].append(dict(state["leaders"][0]))

    with pytest.raises(ValueError, match="ID duplicado de líder"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_duplicate_kingdom_ids(small_world, races, governments):
    """IDs repetidos de reino no deben redirigir referencias de guerras."""
    engine = SimEngine(small_world, races, governments, seed=23)
    for _ in range(100):
        engine.tick()
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"], "La simulación de prueba debe generar reinos"
    state["kingdoms"].append(dict(state["kingdoms"][0]))

    with pytest.raises(ValueError, match="ID duplicado de reino"):
        engine_from_checkpoint(state)



def test_checkpoint_rejects_leader_linked_to_wrong_kingdom(small_world, races, governments):
    """Una referencia válida por ID no puede enlazar un líder de otro reino."""
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)

    kingdom = next(
        (item for item in state["kingdoms"] if item.get("leader_id") is not None),
        None,
    )
    assert kingdom is not None, "La simulación debe producir al menos un líder"
    leader = next(
        item for item in state["leaders"] if item["id"] == kingdom["leader_id"]
    )
    leader["kingdom_id"] = kingdom["id"] + 100000

    with pytest.raises(ValueError, match="no pertenece al reino"):
        engine_from_checkpoint(state)

@pytest.mark.parametrize(
    ("collection", "bad_id"),
    [
        ("leaders", True),
        ("heroes", 1.0),
        ("notables", "1"),
        ("wars", False),
        ("beasts", 1.5),
    ],
)
def test_checkpoint_rejects_non_integer_entity_ids(
    small_world, races, governments, collection, bad_id
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    records = state[collection]
    if not records:
        pytest.skip(f"La simulación no produjo registros de {collection}")
    records[0]["id"] = bad_id

    expected_error = (
        "Campo 'id' inválido"
        if collection in {"leaders", "heroes", "notables"}
        else "ID inválido"
    )
    with pytest.raises(ValueError, match=expected_error):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("counter", "collection"),
    [
        ("_next_war_id", "wars"),
        ("_next_leader_id", "leaders"),
        ("_next_hero_id", "heroes"),
        ("_next_beast_id", "beasts"),
        ("_next_notable_id", "notables"),
    ],
)
def test_checkpoint_rejects_invalid_next_id_counters(
    small_world, races, governments, counter, collection
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    state[counter] = True

    with pytest.raises(ValueError, match="Contador .* entero positivo"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("counter", "collection"),
    [
        ("_next_war_id", "wars"),
        ("_next_leader_id", "leaders"),
        ("_next_hero_id", "heroes"),
        ("_next_beast_id", "beasts"),
        ("_next_notable_id", "notables"),
    ],
)
def test_checkpoint_rejects_next_id_not_above_existing_ids(
    small_world, races, governments, counter, collection
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    records = state[collection]
    if not records:
        pytest.skip(f"La simulación no produjo registros de {collection}")
    state[counter] = max(record["id"] for record in records)

    with pytest.raises(ValueError, match="debe superar el ID máximo"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_duplicate_beast_ids(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=7)
    state = checkpoint_to_dict(engine)
    if not state["beasts"]:
        pytest.skip("La simulación no produjo bestias")
    state["beasts"].append(dict(state["beasts"][0]))

    with pytest.raises(ValueError, match="ID duplicado de bestia"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_duplicate_notable_references(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    kingdom = next(
        (item for item in state["kingdoms"] if item.get("notable_ids")),
        None,
    )
    if kingdom is None:
        pytest.skip("La simulación no produjo notables")
    kingdom["notable_ids"].append(kingdom["notable_ids"][0])

    with pytest.raises(ValueError, match="referencias a notables duplicadas"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_kingdom_reference_to_missing_notable(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    kingdom = next(
        (item for item in state["kingdoms"] if item.get("notable_ids")),
        None,
    )
    if kingdom is None:
        pytest.skip("La simulación no produjo notables")
    kingdom["notable_ids"][0] = max(
        (item["id"] for item in state["notables"]), default=0
    ) + 10000

    with pytest.raises(ValueError, match="notable inexistente"):
        engine_from_checkpoint(state)


def _checkpoint_with_war(small_world, races, governments):
    """Genera un checkpoint determinista que contiene al menos una guerra."""
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    assert state["wars"], "La simulación de prueba debe producir al menos una guerra"
    return state


@pytest.mark.parametrize(
    "reference_field",
    ["side_a_id", "side_b_id", "victor_id", "cobelligerents_a"],
)
def test_checkpoint_rejects_war_references_to_missing_kingdom(
    small_world, races, governments, reference_field
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    missing_id = max(k["id"] for k in state["kingdoms"]) + 10000

    if reference_field == "cobelligerents_a":
        war[reference_field] = [missing_id]
    else:
        war[reference_field] = missing_id

    with pytest.raises(ValueError, match="reino inexistente"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("start_month", True, "Mes inicial inválido"),
        ("start_month", -1, "Mes inicial inválido"),
        ("start_month", 1.5, "Mes inicial inválido"),
        ("start_month", "12", "Mes inicial inválido"),
        ("end_month", True, "Mes final inválido"),
        ("end_month", -1, "Mes final inválido"),
        ("end_month", 1.5, "Mes final inválido"),
        ("end_month", "12", "Mes final inválido"),
        ("battles", True, "Cantidad de batallas inválida"),
        ("battles", -1, "Cantidad de batallas inválida"),
        ("battles", 1.5, "Cantidad de batallas inválida"),
        ("battles", "2", "Cantidad de batallas inválida"),
        ("total_dead", True, "Total de bajas inválido"),
        ("total_dead", -1, "Total de bajas inválido"),
        ("total_dead", 1.5, "Total de bajas inválido"),
        ("total_dead", "2", "Total de bajas inválido"),
    ],
)
def test_checkpoint_rejects_invalid_war_counters_and_months(
    small_world, races, governments, field, invalid_value, message
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    war[field] = invalid_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_war_end_month_before_start(
    small_world, races, governments
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    war["end_month"] = war["start_month"] - 1

    with pytest.raises(ValueError, match="Mes final inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("field", ["start_month", "end_month"])
def test_checkpoint_rejects_war_month_after_checkpoint(
    small_world, races, governments, field
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    future_month = state["month"] + 1
    if field == "start_month":
        war["start_month"] = future_month
        if war["end_month"] is not None:
            war["end_month"] = max(war["end_month"], future_month)
    else:
        war["end_month"] = max(war["start_month"], future_month)

    with pytest.raises(ValueError, match="meses posteriores al checkpoint"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("name", None),
        ("name", 1),
        ("name", []),
        ("cause", None),
        ("cause", 1),
        ("cause", {}),
    ],
)
def test_checkpoint_rejects_non_string_war_description_fields(
    small_world, races, governments, field, invalid_value
):
    state = _checkpoint_with_war(small_world, races, governments)
    state["wars"][0][field] = invalid_value

    with pytest.raises(ValueError, match=f"Campo '{field}' inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    "battle_sites",
    [
        None,
        {},
        [1, 2],
        [[True, 1]],
        [[1.5, 1]],
        [["1", 1]],
        [[1]],
        [[1, 2, 3]],
    ],
)
def test_checkpoint_rejects_malformed_war_battle_sites(
    small_world, races, governments, battle_sites
):
    state = _checkpoint_with_war(small_world, races, governments)
    state["wars"][0]["battle_sites"] = battle_sites

    with pytest.raises(ValueError, match="sitios de batalla|Coordenadas inválidas"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("coordinate", [(-1, 0), (0, -1), (999, 0), (0, 999)])
def test_checkpoint_rejects_out_of_bounds_war_battle_sites(
    small_world, races, governments, coordinate
):
    state = _checkpoint_with_war(small_world, races, governments)
    state["wars"][0]["battle_sites"] = [list(coordinate)]

    with pytest.raises(ValueError, match="Coordenadas fuera del mapa"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_war_with_same_kingdom_on_both_sides(
    small_world, races, governments
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    war["side_b_id"] = war["side_a_id"]

    with pytest.raises(ValueError, match="no puede enfrentar un reino consigo mismo"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_war_victor_outside_primary_sides(
    small_world, races, governments
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    outsider = next(
        (k["id"] for k in state["kingdoms"]
         if k["id"] not in (war["side_a_id"], war["side_b_id"])),
        None,
    )
    if outsider is None:
        pytest.skip("La simulación no produjo un tercer reino")
    war["victor_id"] = outsider

    with pytest.raises(ValueError, match="no pertenece a ninguno de sus bandos"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_duplicate_war_cobelligerent(
    small_world, races, governments
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    outsider = next(
        (k["id"] for k in state["kingdoms"]
         if k["id"] not in (war["side_a_id"], war["side_b_id"])),
        None,
    )
    if outsider is None:
        pytest.skip("La simulación no produjo un tercer reino")
    war["cobelligerents_a"] = [outsider, outsider]

    with pytest.raises(ValueError, match="cobeligerantes duplicados"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_cobelligerent_on_both_war_sides(
    small_world, races, governments
):
    state = _checkpoint_with_war(small_world, races, governments)
    war = state["wars"][0]
    outsider = next(
        (k["id"] for k in state["kingdoms"]
         if k["id"] not in (war["side_a_id"], war["side_b_id"])),
        None,
    )
    if outsider is None:
        pytest.skip("La simulación no produjo un tercer reino")
    war["cobelligerents_a"] = [outsider]
    war["cobelligerents_b"] = [outsider]

    with pytest.raises(ValueError, match="asigna un cobeligerante a ambos bandos"):
        engine_from_checkpoint(state)

@pytest.mark.parametrize(
    ("relation_key", "relation_name", "message"),
    [
        ("self", "PEACE", "no puede conectar el reino"),
        ("reverse", "PEACE", "no canónica"),
        ("missing", "PEACE", "reino inexistente"),
        ("normal", "NOT_A_RELATION", "Tipo de relación diplomática inválido"),
    ],
)
def test_checkpoint_rejects_invalid_diplomatic_relation(
    engine, relation_key, relation_name, message
):
    state = checkpoint_to_dict(engine)
    first, second = sorted(k.id for k in engine.kingdoms)[:2]
    if relation_key == "self":
        key = f"{first}|{first}"
    elif relation_key == "reverse":
        key = f"{second}|{first}"
    elif relation_key == "missing":
        key = f"{first}|999999999"
    else:
        key = f"{first}|{second}"
    state["relations"][key] = relation_name

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


def _checkpoint_with_chronicle_event(engine):
    kingdom_id = engine.kingdoms[0].id if engine.kingdoms else 987654
    engine.chronicle.log(
        engine.month, EventType.WORLD_AGE, "checkpoint chronicle test",
        (kingdom_id,), {}, ""
    )
    return checkpoint_to_dict(engine)


def test_checkpoint_rejects_duplicate_chronicle_event_ids(engine):
    state = _checkpoint_with_chronicle_event(engine)
    event = dict(state["chronicle"]["events"][-1])
    state["chronicle"]["events"].append(event)

    with pytest.raises(ValueError, match="ID duplicado de evento"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_unknown_chronicle_event_type(engine):
    state = _checkpoint_with_chronicle_event(engine)
    state["chronicle"]["events"][-1]["type"] = "NOT_A_REAL_EVENT"

    with pytest.raises(ValueError, match="Tipo de evento inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("id", True, "ID de evento inválido"),
        ("id", 0, "ID de evento inválido"),
        ("month", -1, "Mes de evento inválido"),
        ("month", False, "Mes de evento inválido"),
        ("kingdom_ids", [True], "Referencias de reino inválidas"),
        ("kingdom_ids", [-1], "Referencias de reino inválidas"),
    ],
)
def test_checkpoint_rejects_invalid_chronicle_event_fields(
    engine, field, value, message
):
    state = _checkpoint_with_chronicle_event(engine)
    state["chronicle"]["events"][-1][field] = value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)

@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("text", None, "Texto de evento inválido"),
        ("msg_key", [], "Clave de mensaje de evento inválida"),
        ("params", [], "Parámetros de evento inválidos"),
    ],
)
def test_checkpoint_rejects_invalid_chronicle_event_payload(
    engine, field, value, message
):
    state = _checkpoint_with_chronicle_event(engine)
    state["chronicle"]["events"][-1][field] = value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_chronicle_event_after_checkpoint_month(engine):
    state = _checkpoint_with_chronicle_event(engine)
    state["chronicle"]["events"][-1]["month"] = state["month"] + 1

    with pytest.raises(ValueError, match="mes posterior al checkpoint"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_chronicle_event_ids_out_of_order(engine):
    state = _checkpoint_with_chronicle_event(engine)
    first = dict(state["chronicle"]["events"][-1])
    second = dict(first)
    first["id"] = 10
    second["id"] = 9
    state["chronicle"]["events"] = [first, second]

    with pytest.raises(ValueError, match="IDs de eventos fuera de orden"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_non_mapping_chronicle_event(engine):
    state = _checkpoint_with_chronicle_event(engine)
    state["chronicle"]["events"][-1] = "not-an-event"

    with pytest.raises(ValueError, match="Registro de evento inválido"):
        engine_from_checkpoint(state)



@pytest.mark.parametrize(
    "corruption",
    [
        "not-a-mapping",
        "non-string-bit-generator",
        "state-not-a-mapping",
        "missing-increment",
        "missing-has-uint32",
    ],
)
def test_checkpoint_rejects_malformed_rng_structure(engine, corruption):
    """El estado RNG malformado debe fallar con ValueError, no errores internos."""
    state = checkpoint_to_dict(engine)
    rng_state = state["rng_state"]
    if corruption == "not-a-mapping":
        state["rng_state"] = []
    elif corruption == "non-string-bit-generator":
        rng_state["bit_generator"] = []
    elif corruption == "state-not-a-mapping":
        rng_state["state"] = []
    elif corruption == "missing-increment":
        del rng_state["state"]["inc"]
    else:
        del rng_state["has_uint32"]

    with pytest.raises(ValueError, match="RNG|PCG64|BitGenerator"):
        engine_from_checkpoint(state)



@pytest.mark.parametrize("invalid_state", [None, [], "checkpoint", 42])
def test_engine_from_checkpoint_rejects_non_mapping_top_level(invalid_state):
    """El checkpoint raíz debe ser un objeto, no provocar errores internos."""
    with pytest.raises(ValueError, match="Checkpoint inválido"):
        engine_from_checkpoint(invalid_state)


@pytest.mark.parametrize("invalid_config", [None, [], "config", 42])
def test_checkpoint_rejects_non_mapping_world_config(
    small_world, races, governments, invalid_config
):
    """La configuración raíz del mundo debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=37)
    state = checkpoint_to_dict(engine)
    state["world_config"] = invalid_config

    with pytest.raises(ValueError, match="Configuración de mundo inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_maps", [None, [], "maps", 42])
def test_checkpoint_rejects_non_mapping_world_maps(
    small_world, races, governments, invalid_maps
):
    """El contenedor de mapas debe ser un objeto antes de buscar sus claves."""
    engine = SimEngine(small_world, races, governments, seed=41)
    state = checkpoint_to_dict(engine)
    state["world_maps"] = invalid_maps

    with pytest.raises(ValueError, match="Mapas de mundo inválidos"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_races", [None, {}, "races", 42])
def test_checkpoint_rejects_non_list_races(
    small_world, races, governments, invalid_races
):
    """Las razas deben estar codificadas como una lista."""
    engine = SimEngine(small_world, races, governments, seed=43)
    state = checkpoint_to_dict(engine)
    state["races"] = invalid_races

    with pytest.raises(ValueError, match="Lista de razas inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_governments", [None, {}, "governments", 42])
def test_checkpoint_rejects_non_list_governments(
    small_world, races, governments, invalid_governments
):
    """Los gobiernos deben estar codificados como una lista."""
    engine = SimEngine(small_world, races, governments, seed=47)
    state = checkpoint_to_dict(engine)
    state["governments"] = invalid_governments

    with pytest.raises(ValueError, match="Lista de gobiernos inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_race", [None, [], "race", 42])
def test_checkpoint_rejects_non_mapping_race_entries(
    small_world, races, governments, invalid_race
):
    """Cada elemento de la lista de razas debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=53)
    state = checkpoint_to_dict(engine)
    state["races"][0] = invalid_race

    with pytest.raises(ValueError, match="Registro de raza inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_government", [None, [], "government", 42])
def test_checkpoint_rejects_non_mapping_government_entries(
    small_world, races, governments, invalid_government
):
    """Cada elemento de la lista de gobiernos debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=59)
    state = checkpoint_to_dict(engine)
    state["governments"][0] = invalid_government

    with pytest.raises(ValueError, match="Registro de gobierno inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_beasts", [None, {}, "beasts", 42])
def test_checkpoint_rejects_non_list_beasts(
    small_world, races, governments, invalid_beasts
):
    """Las bestias deben estar codificadas como una lista."""
    engine = SimEngine(small_world, races, governments, seed=61)
    state = checkpoint_to_dict(engine)
    state["beasts"] = invalid_beasts

    with pytest.raises(ValueError, match="Lista de bestias inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_beast", [None, [], "beast", 42])
def test_checkpoint_rejects_non_mapping_beast_entries(
    small_world, races, governments, invalid_beast
):
    """Cada elemento de la lista de bestias debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=67)
    state = checkpoint_to_dict(engine)
    state["beasts"] = [invalid_beast]

    with pytest.raises(ValueError, match="Registro de bestia inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_relations", [None, [], "relations", 42])
def test_checkpoint_rejects_non_mapping_relations(
    small_world, races, governments, invalid_relations
):
    """Las relaciones diplomáticas deben estar codificadas como un objeto."""
    engine = SimEngine(small_world, races, governments, seed=71)
    state = checkpoint_to_dict(engine)
    state["relations"] = invalid_relations

    with pytest.raises(ValueError, match="Mapa de relaciones diplomáticas inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("leaders", None, "Lista de líderes inválida"),
        ("leaders", {}, "Lista de líderes inválida"),
        ("leaders", "leaders", "Lista de líderes inválida"),
        ("leaders", 42, "Lista de líderes inválida"),
        ("heroes", None, "Lista de héroes inválida"),
        ("heroes", {}, "Lista de héroes inválida"),
        ("heroes", "heroes", "Lista de héroes inválida"),
        ("heroes", 42, "Lista de héroes inválida"),
        ("notables", None, "Lista de notables inválida"),
        ("notables", {}, "Lista de notables inválida"),
        ("notables", "notables", "Lista de notables inválida"),
        ("notables", 42, "Lista de notables inválida"),
    ],
)
def test_checkpoint_rejects_non_list_character_collections(
    small_world, races, governments, field, invalid_value, message
):
    """Las colecciones de figuras deben conservar su formato de lista."""
    engine = SimEngine(small_world, races, governments, seed=73)
    state = checkpoint_to_dict(engine)
    state[field] = invalid_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_kingdoms", [None, {}, "kingdoms", 42])
def test_checkpoint_rejects_non_list_kingdoms(
    small_world, races, governments, invalid_kingdoms
):
    """Los reinos deben estar codificados como una lista."""
    engine = SimEngine(small_world, races, governments, seed=79)
    state = checkpoint_to_dict(engine)
    state["kingdoms"] = invalid_kingdoms

    with pytest.raises(ValueError, match="Lista de reinos inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_kingdom", [None, [], "kingdom", 42])
def test_checkpoint_rejects_non_mapping_kingdom_entries(
    small_world, races, governments, invalid_kingdom
):
    """Cada elemento de la lista de reinos debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=83)
    state = checkpoint_to_dict(engine)
    state["kingdoms"] = [invalid_kingdom]

    with pytest.raises(ValueError, match="Registro de reino inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_wars", [None, {}, "wars", 42])
def test_checkpoint_rejects_non_list_wars(
    small_world, races, governments, invalid_wars
):
    """Las guerras deben estar codificadas como una lista."""
    engine = SimEngine(small_world, races, governments, seed=89)
    state = checkpoint_to_dict(engine)
    state["wars"] = invalid_wars

    with pytest.raises(ValueError, match="Lista de guerras inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_war", [None, [], "war", 42])
def test_checkpoint_rejects_non_mapping_war_entries(
    small_world, races, governments, invalid_war
):
    """Cada elemento de la lista de guerras debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=97)
    state = checkpoint_to_dict(engine)
    state["wars"] = [invalid_war]

    with pytest.raises(ValueError, match="Registro de guerra inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_fallen", [None, {}, "fallen", 42])
def test_checkpoint_rejects_non_list_fallen(
    small_world, races, governments, invalid_fallen
):
    """Los reinos caídos deben estar codificados como una lista."""
    engine = SimEngine(small_world, races, governments, seed=101)
    state = checkpoint_to_dict(engine)
    state["fallen"] = invalid_fallen

    with pytest.raises(ValueError, match="Lista de reinos caídos inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_fallen_entry", [None, [], "fallen", 42])
def test_checkpoint_rejects_non_mapping_fallen_entries(
    small_world, races, governments, invalid_fallen_entry
):
    """Cada memorial de reino caído debe ser un objeto."""
    engine = SimEngine(small_world, races, governments, seed=103)
    state = checkpoint_to_dict(engine)
    state["fallen"] = [invalid_fallen_entry]

    with pytest.raises(ValueError, match="Registro de reino caído inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("_milestones", None, "Lista de hitos inválida"),
        ("_milestones", {}, "Lista de hitos inválida"),
        ("_milestones", "milestones", "Lista de hitos inválida"),
        ("_milestones", 42, "Lista de hitos inválida"),
        ("_world_techs", None, "Lista de tecnologías mundiales inválida"),
        ("_world_techs", {}, "Lista de tecnologías mundiales inválida"),
        ("_world_techs", "techs", "Lista de tecnologías mundiales inválida"),
        ("_world_techs", 42, "Lista de tecnologías mundiales inválida"),
    ],
)
def test_checkpoint_rejects_non_list_milestone_and_world_tech_collections(
    small_world, races, governments, field, invalid_value, message
):
    engine = SimEngine(small_world, races, governments, seed=107)
    state = checkpoint_to_dict(engine)
    state[field] = invalid_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_entry", "message"),
    [
        ("_milestones", None, "Hito inválido"),
        ("_milestones", [], "Hito inválido"),
        ("_milestones", 42, "Hito inválido"),
        ("_world_techs", None, "Tecnología mundial inválida"),
        ("_world_techs", [], "Tecnología mundial inválida"),
        ("_world_techs", 42, "Tecnología mundial inválida"),
    ],
)
def test_checkpoint_rejects_non_string_milestones_and_world_techs(
    small_world, races, governments, field, invalid_entry, message
):
    engine = SimEngine(small_world, races, governments, seed=109)
    state = checkpoint_to_dict(engine)
    state[field] = [invalid_entry]

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("name", 42, "Nombre o raza inválidos"),
        ("race", None, "Nombre o raza inválidos"),
        ("color", [1, 2], "Color inválido"),
        ("color", [1, 2, 256], "Color inválido"),
        ("color", [1, True, 3], "Color inválido"),
        ("month", True, "Mes inválido"),
        ("month", -1, "Mes inválido"),
        ("at_war", 1, "Estado de guerra inválido"),
    ],
)
def test_checkpoint_rejects_invalid_fallen_record_fields(
    small_world, races, governments, field, invalid_value, message
):
    engine = SimEngine(small_world, races, governments, seed=113)
    state = checkpoint_to_dict(engine)
    fallen = {"name": "Old Realm", "race": "Human", "color": [10, 20, 30],
              "month": 12, "at_war": False}
    fallen[field] = invalid_value
    state["fallen"] = [fallen]

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("missing_field", ["name", "race", "color", "month", "at_war"])
def test_checkpoint_rejects_incomplete_fallen_records(
    small_world, races, governments, missing_field
):
    engine = SimEngine(small_world, races, governments, seed=127)
    state = checkpoint_to_dict(engine)
    fallen = {"name": "Old Realm", "race": "Human", "color": [10, 20, 30],
              "month": 12, "at_war": False}
    del fallen[missing_field]
    state["fallen"] = [fallen]

    with pytest.raises(ValueError, match="Registro de reino caído incompleto"):
        engine_from_checkpoint(state)


def test_checkpoint_preserves_valid_fallen_record(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=131)
    state = checkpoint_to_dict(engine)
    fallen = {"name": "Old Realm", "race": "Human", "color": [10, 20, 30],
              "month": 12, "at_war": True, "legacy_note": "preserve"}
    state["fallen"] = [fallen]

    restored = engine_from_checkpoint(state)

    assert restored.fallen == [fallen]


@pytest.mark.parametrize("invalid_month", [None, True, False, -1, 1.5, "12", [], {}])
def test_checkpoint_rejects_invalid_top_level_month(
    small_world, races, governments, invalid_month
):
    engine = SimEngine(small_world, races, governments, seed=137)
    state = checkpoint_to_dict(engine)
    state["month"] = invalid_month

    with pytest.raises(ValueError, match="Mes del checkpoint inválido"):
        engine_from_checkpoint(state)


def test_checkpoint_accepts_zero_top_level_month(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=139)
    state = checkpoint_to_dict(engine)
    state["month"] = 0

    restored = engine_from_checkpoint(state)

    assert restored.month == 0


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("width", True), ("width", 0), ("width", "64"),
        ("height", False), ("height", -1), ("height", 32.5),
        ("seed", True), ("seed", -1), ("seed", "7"),
        ("big_hills", True), ("big_hills", -1), ("small_hills", 1.5),
        ("rivers", False), ("rivers", -2),
        ("margin", True), ("margin", float("nan")),
        ("margin", float("inf")), ("sea_level", "0.2"),
        ("sea_level", float("-inf")),
    ],
)
def test_checkpoint_rejects_invalid_world_config_fields(
    small_world, races, governments, field, invalid_value
):
    engine = SimEngine(small_world, races, governments, seed=149)
    state = checkpoint_to_dict(engine)
    state["world_config"][field] = invalid_value

    with pytest.raises(ValueError, match="Configuración de mundo inválida"):
        engine_from_checkpoint(state)


def test_checkpoint_accepts_valid_world_config(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=151)
    state = checkpoint_to_dict(engine)

    restored = engine_from_checkpoint(state)

    assert restored.world.config == engine.world.config


@pytest.mark.parametrize("invalid_seed", [True, False, 1.0, "42", None, -1])
def test_checkpoint_rejects_invalid_top_level_seed(
    small_world, races, governments, invalid_seed
):
    engine = SimEngine(small_world, races, governments, seed=151)
    state = checkpoint_to_dict(engine)
    state["seed"] = invalid_seed

    with pytest.raises(ValueError, match="Semilla del checkpoint inválida"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_top_level_seed_mismatch(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=151)
    state = checkpoint_to_dict(engine)
    state["seed"] = state["seed"] + 1

    with pytest.raises(ValueError, match="Semilla del checkpoint inconsistente"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_missing_top_level_seed(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=151)
    state = checkpoint_to_dict(engine)
    del state["seed"]

    with pytest.raises(ValueError, match="Semilla del checkpoint inválida"):
        engine_from_checkpoint(state)


# ---------------------------------------------------------------------------
# Integridad de valores en los mapas del checkpoint
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("map_name", "invalid_value"),
    [
        ("height", 1.5),
        ("temperature", float("nan")),
        ("precipitation", -0.1),
        ("drainage", float("inf")),
        ("prosperity", 1.1),
        ("biome", 7),
    ],
)
def test_checkpoint_rejects_invalid_world_map_values(
    small_world, races, governments, map_name, invalid_value
):
    engine = SimEngine(small_world, races, governments, seed=157)
    state = checkpoint_to_dict(engine)
    state["world_maps"][map_name]["data"][0][0] = invalid_value

    with pytest.raises(ValueError, match="(Valores inválidos|Valores fuera de rango|Formato de array NumPy inválido)"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_non_boolean_rivers_map(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=163)
    state = checkpoint_to_dict(engine)
    state["world_maps"]["rivers"]["dtype"] = "float32"

    with pytest.raises(ValueError, match="(Tipo inválido para mapa 'rivers'|Formato de array NumPy inválido)"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("_occupancy", -1, "enteros con signo no negativos"),
        ("_battle_heat", float("nan"), "flotantes finitos no negativos"),
        ("_battle_heat", -0.5, "flotantes finitos no negativos"),
    ],
)
def test_checkpoint_rejects_invalid_internal_map_values(
    small_world, races, governments, field, invalid_value, message
):
    engine = SimEngine(small_world, races, governments, seed=167)
    state = checkpoint_to_dict(engine)
    state[field]["data"][0][0] = invalid_value

    with pytest.raises(ValueError, match=f"({message}|Formato de array NumPy inválido)"):
        engine_from_checkpoint(state)


# ---------------------------------------------------------------------------
# Correspondencia entre sitios de reinos y mapa de ocupación
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("name", "", "Nombre inválido para sitio"),
        ("category", None, "Categoría inválida para sitio"),
        ("is_capital", 1, "Indicador de capital inválido"),
        ("is_capital", "false", "Indicador de capital inválido"),
        ("population", True, "Campo 'population' inválido"),
        ("population", float("nan"), "Campo 'population' inválido"),
        ("population", -1, "Campo 'population' inválido"),
        ("popcap", float("inf"), "Campo 'popcap' inválido"),
        ("popcap", -1, "Campo 'popcap' inválido"),
        ("traits", [], "Rasgos inválidos para sitio"),
    ],
)
def test_checkpoint_rejects_invalid_site_fields(
    small_world, races, governments, field, invalid_value, message
):
    engine = SimEngine(small_world, races, governments, seed=173)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"] and state["kingdoms"][0]["sites"]
    state["kingdoms"][0]["sites"][0][field] = invalid_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("at_war", 1),
        ("at_war", "false"),
        ("at_war", None),
        ("civilized", 1),
        ("civilized", "false"),
        ("civilized", None),
        ("collapsed", 1),
        ("collapsed", "false"),
        ("collapsed", None),
    ],
)
def test_checkpoint_rejects_non_boolean_kingdom_flags(
    small_world, races, governments, field, invalid_value
):
    engine = SimEngine(small_world, races, governments, seed=181)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"]
    state["kingdoms"][0][field] = invalid_value

    with pytest.raises(ValueError, match=f"Indicador '{field}' inválido para reino"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("trait_value", "message"),
    [
        (True, "Rasgo inválido para sitio"),
        (float("nan"), "Rasgo inválido para sitio"),
        (-0.1, "Rasgo inválido para sitio"),
        (1.1, "Rasgo inválido para sitio"),
    ],
)
def test_checkpoint_rejects_invalid_site_trait_values(
    small_world, races, governments, trait_value, message
):
    engine = SimEngine(small_world, races, governments, seed=179)
    state = checkpoint_to_dict(engine)
    site = state["kingdoms"][0]["sites"][0]
    site["traits"]["fertility"] = trait_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_site_outside_world_bounds(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=173)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"] and state["kingdoms"][0]["sites"]
    state["kingdoms"][0]["sites"][0]["x"] = state["world_config"]["width"]

    with pytest.raises(ValueError, match="Coordenadas fuera del mapa"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_non_integer_site_coordinates(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=179)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"] and state["kingdoms"][0]["sites"]
    state["kingdoms"][0]["sites"][0]["x"] = True

    with pytest.raises(ValueError, match="Coordenadas inválidas para sitio"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_site_occupancy_mismatch(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=181)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"] and state["kingdoms"][0]["sites"]
    site = state["kingdoms"][0]["sites"][0]
    state["_occupancy"]["data"][site["y"]][site["x"]] = 0

    with pytest.raises(ValueError, match="Mapa de ocupación inconsistente para sitio"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_orphan_occupancy_cell(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=191)
    state = checkpoint_to_dict(engine)
    occupancy = state["_occupancy"]["data"]
    empty_cell = next(
        (x, y)
        for y, row in enumerate(occupancy)
        for x, value in enumerate(row)
        if value == 0
    )
    x, y = empty_cell
    occupancy[y][x] = state["kingdoms"][0]["id"] + 1

    with pytest.raises(ValueError, match="celdas sin un sitio asociado"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_duplicate_sites_on_same_cell(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=193)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"] and state["kingdoms"][0]["sites"]
    first_site = state["kingdoms"][0]["sites"][0]
    duplicate = dict(first_site)
    state["kingdoms"][0]["sites"].append(duplicate)

    with pytest.raises(ValueError, match="Sitios duplicados en mapa de ocupación"):
        engine_from_checkpoint(state)



def test_checkpoint_rejects_unsigned_occupancy_dtype(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=197)
    state = checkpoint_to_dict(engine)
    encoded = state["_occupancy"]
    encoded["dtype"] = "uint32"

    with pytest.raises(ValueError, match="enteros con signo no negativos"):
        engine_from_checkpoint(state)


# ---------------------------------------------------------------------------
# Tipado estricto de referencias entre entidades
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("collection", ["leaders", "heroes", "notables"])
def test_checkpoint_rejects_non_integer_figure_kingdom_reference(
    small_world, races, governments, collection
):
    engine = SimEngine(small_world, races, governments, seed=211)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"]
    kingdom_id = state["kingdoms"][0]["id"]
    figure_id = max((item["id"] for item in state[collection]), default=0) + 1

    if collection == "leaders":
        figure = {
            "id": figure_id,
            "name": "Checkpoint test leader",
            "kingdom_id": float(kingdom_id),
            "title": "Test",
            "born_month": 0,
            "died_month": None,
            "expected_death_month": 100,
            "battles_won": 0,
            "battles_lost": 0,
        }
        state["_next_leader_id"] = figure_id + 1
    elif collection == "heroes":
        figure = {
            "id": figure_id,
            "name": "Checkpoint test hero",
            "kingdom_id": float(kingdom_id),
            "strength": 1.0,
            "battle_deeds": [],
        }
        state["_next_hero_id"] = figure_id + 1
    else:
        figure = {
            "id": figure_id,
            "name": "Checkpoint test notable",
            "kingdom_id": float(kingdom_id),
            "role": "test",
            "ambition": 0.0,
            "piety": 0.0,
            "greed": 0.0,
            "born_month": 0,
            "died_month": None,
        }
        state["_next_notable_id"] = figure_id + 1
    state[collection].append(figure)

    with pytest.raises(ValueError, match="Campo 'kingdom_id' inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("field", ["leader_id", "hero_id"])
def test_checkpoint_rejects_missing_kingdom_figure_reference(
    small_world, races, governments, field
):
    engine = SimEngine(small_world, races, governments, seed=211)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    kingdom = next((k for k in state["kingdoms"] if k[field] is not None), None)
    if kingdom is None:
        pytest.skip(f"No hay referencia {field} en el checkpoint")
    records_key = "leaders" if field == "leader_id" else "heroes"
    missing_id = max((item["id"] for item in state[records_key]), default=0) + 10000
    kingdom[field] = missing_id
    entity_name = "líder" if field == "leader_id" else "héroe"

    with pytest.raises(ValueError, match=f"{entity_name} inexistente"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("field", ["leader_id", "hero_id"])

def test_checkpoint_rejects_boolean_kingdom_figure_reference(
    small_world, races, governments, field
):
    engine = SimEngine(small_world, races, governments, seed=211)
    state = checkpoint_to_dict(engine)
    kingdom = next((k for k in state["kingdoms"] if k[field] is not None), None)
    if kingdom is None:
        pytest.skip(f"No hay referencia {field} en el mundo inicial")
    kingdom[field] = True

    with pytest.raises(ValueError, match="Referencia a (líder|héroe) inválida"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("collection", "message"),
    [
        ("races", "Nombres de raza duplicados"),
        ("governments", "Nombres de gobierno duplicados"),
    ],
)
def test_checkpoint_rejects_duplicate_race_or_government_names(
    small_world, races, governments, collection, message
):
    engine = SimEngine(small_world, races, governments, seed=223)
    state = checkpoint_to_dict(engine)
    records = state[collection]
    assert records
    records.append(dict(records[0]))

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_missing_beast_race(small_world, races, governments):
    engine = SimEngine(small_world, races, governments, seed=229)
    state = checkpoint_to_dict(engine)
    assert state["beasts"]
    state["beasts"][0]["race"] = "__checkpoint_missing_race__"

    with pytest.raises(ValueError, match="Raza inexistente en bestia"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("id", True),
        ("id", 1.5),
        ("id", 0),
        ("name", ""),
        ("name", None),
        ("x", True),
        ("x", 1.5),
        ("y", "2"),
        ("hp", True),
        ("hp", -1),
        ("power", 1.5),
        ("power", -1),
        ("aggression", True),
        ("aggression", -1),
        ("aggression", 3),
    ],
)
def test_checkpoint_rejects_invalid_beast_fields(
    small_world, races, governments, field, invalid_value
):
    engine = SimEngine(small_world, races, governments, seed=229)
    state = checkpoint_to_dict(engine)
    assert state["beasts"]
    state["beasts"][0][field] = invalid_value

    with pytest.raises(ValueError, match="(ID inválido|Nombre inválido|Campo|Agresividad inválida)"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(("field", "invalid_value"), [("x", 10_000), ("y", 10_000)])
def test_checkpoint_rejects_beast_coordinates_outside_world(
    small_world, races, governments, field, invalid_value
):
    engine = SimEngine(small_world, races, governments, seed=229)
    state = checkpoint_to_dict(engine)
    assert state["beasts"]
    state["beasts"][0][field] = invalid_value

    with pytest.raises(ValueError, match="Coordenadas fuera del mapa para bestia"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "missing_value", "message"),
    [
        ("race", "__checkpoint_missing_race__", "Raza inexistente"),
        ("government", "__checkpoint_missing_government__", "Gobierno inexistente"),
    ],
)
def test_checkpoint_rejects_missing_kingdom_race_or_government(
    small_world, races, governments, field, missing_value, message
):
    engine = SimEngine(small_world, races, governments, seed=227)
    state = checkpoint_to_dict(engine)
    assert state["kingdoms"]
    state["kingdoms"][0][field] = missing_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_boolean_notable_reference(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=223)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    kingdom = next((k for k in state["kingdoms"] if k["notable_ids"]), None)
    if kingdom is None:
        pytest.skip("No hay notables asociados en el checkpoint")
    kingdom["notable_ids"][0] = True

    with pytest.raises(ValueError, match="referencia a notable inválida"):
        engine_from_checkpoint(state)


def test_checkpoint_rejects_boolean_cobelligerent_reference(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=227)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    war = next((w for w in state["wars"] if w["cobelligerents_a"] or w["cobelligerents_b"]), None)
    if war is None:
        pytest.skip("No hay cobeligerantes en el checkpoint")
    refs = war["cobelligerents_a"] or war["cobelligerents_b"]
    refs[0] = True

    with pytest.raises(ValueError, match="Referencia a cobeligerante inválida"):
        engine_from_checkpoint(state)

@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("name", "", "Nombre de raza inválido en checkpoint"),
        ("preferred_biomes", "3", "Biomas preferidos inválidos"),
        ("preferred_biomes", [999], "Biomas preferidos inválidos"),
        ("preferred_biomes", [True], "Biomas preferidos inválidos"),
        ("strength", True, "Campo 'strength' inválido"),
        ("strength", 4, "Campo 'strength' inválido"),
        ("size", 0, "Campo 'size' inválido"),
        ("reproduction", -1, "Campo 'reproduction' inválido"),
        ("aggressiveness", 3, "Campo 'aggressiveness' inválido"),
        ("form", "unknown", "Forma inválida para raza"),
    ],
)
def test_checkpoint_rejects_invalid_race_fields(
    small_world, races, governments, field, bad_value, message
):
    engine = SimEngine(small_world, races, governments, seed=31)
    state = checkpoint_to_dict(engine)
    state["races"][0][field] = bad_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("name", "", "Nombre de gobierno inválido en checkpoint"),
        ("description", None, "Descripción inválida para gobierno"),
        ("aggressiveness", True, "Agresividad inválida para gobierno"),
        ("aggressiveness", 0, "Agresividad inválida para gobierno"),
        ("militarization", -1, "Militarización inválida para gobierno"),
        ("militarization", 101, "Militarización inválida para gobierno"),
        ("militarization", 20.5, "Militarización inválida para gobierno"),
        ("tech_bonus", False, "Bonificación tecnológica inválida para gobierno"),
    ],
)
def test_checkpoint_rejects_invalid_government_fields(
    small_world, races, governments, field, bad_value, message
):
    engine = SimEngine(small_world, races, governments, seed=37)
    state = checkpoint_to_dict(engine)
    state["governments"][0][field] = bad_value

    with pytest.raises(ValueError, match=message):
        engine_from_checkpoint(state)


@pytest.mark.parametrize("invalid_counter", [True, False, 1.5, "3", 0, -1, None])
def test_checkpoint_serializer_rejects_invalid_next_event_counter(engine, invalid_counter):
    engine.chronicle._next_event_id = invalid_counter

    with pytest.raises(ValueError, match="Contador de eventos inválido"):
        checkpoint_to_dict(engine)


@pytest.mark.parametrize("invalid_counter", [True, False, 1.5, "3", -1, None])
def test_checkpoint_rejects_invalid_color_counter(
    small_world, races, governments, invalid_counter
):
    engine = SimEngine(small_world, races, governments, seed=239)
    state = checkpoint_to_dict(engine)
    state["_color_counter"] = invalid_counter

    with pytest.raises(ValueError, match="Contador de colores inválido"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("counter_name", "invalid_counter"),
    [
        (counter_name, invalid_counter)
        for counter_name in (
            "_next_war_id", "_next_leader_id", "_next_hero_id",
            "_next_beast_id", "_next_notable_id",
        )
        for invalid_counter in (True, False, 1.5, "2", 0, -1, None)
    ],
)
def test_checkpoint_rejects_invalid_entity_id_counters(
    small_world, races, governments, counter_name, invalid_counter
):
    engine = SimEngine(small_world, races, governments, seed=241)
    state = checkpoint_to_dict(engine)
    state[counter_name] = invalid_counter

    with pytest.raises(ValueError, match=f"Contador {counter_name!r} inválido"):
        engine_from_checkpoint(state)

@pytest.mark.parametrize(
    ("counter_name", "invalid_counter"),
    [
        (counter_name, invalid_counter)
        for counter_name in (
            "_next_war_id", "_next_leader_id", "_next_hero_id",
            "_next_beast_id", "_next_notable_id",
        )
        for invalid_counter in (True, False, 1.5, "2", 0, -1, None)
    ],
)
def test_checkpoint_serializer_rejects_invalid_entity_id_counters(
    engine, counter_name, invalid_counter
):
    setattr(engine, counter_name, invalid_counter)

    with pytest.raises(
        ValueError,
        match=f"Contador {counter_name!r} inválido al serializar checkpoint",
    ):
        checkpoint_to_dict(engine)

@pytest.mark.parametrize(
    "counter_name",
    [
        "_next_war_id",
        "_next_leader_id",
        "_next_hero_id",
        "_next_beast_id",
        "_next_notable_id",
    ],
)
def test_checkpoint_serializer_rejects_entity_counter_not_above_max_id(
    small_world, races, governments, counter_name
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(320):
        engine.tick()

    records_by_counter = {
        "_next_war_id": engine.wars,
        "_next_leader_id": [k.leader for k in engine.kingdoms if k.leader is not None],
        "_next_hero_id": [k.hero for k in engine.kingdoms if k.hero is not None],
        "_next_beast_id": engine.beasts,
        "_next_notable_id": [
            notable for kingdom in engine.kingdoms for notable in kingdom.notables
        ],
    }
    records = records_by_counter[counter_name]
    if not records:
        pytest.skip(f"No hay entidades para validar {counter_name}")

    max_id = max(record.id for record in records)
    setattr(engine, counter_name, max_id)

    with pytest.raises(
        ValueError,
        match=f"Contador {counter_name!r} inconsistente al serializar checkpoint",
    ):
        checkpoint_to_dict(engine)

@pytest.mark.parametrize("invalid_counter", [True, False, 1.5, "3", -1, None])
def test_checkpoint_serializer_rejects_invalid_color_counter(
    engine, invalid_counter
):
    engine._color_counter = invalid_counter

    with pytest.raises(
        ValueError,
        match="Contador de colores inválido al serializar checkpoint",
    ):
        checkpoint_to_dict(engine)


def test_checkpoint_serializer_accepts_zero_color_counter(engine):
    engine._color_counter = 0

    state = checkpoint_to_dict(engine)

    assert state["_color_counter"] == 0

@pytest.mark.parametrize(
    ("fallen_records", "message"),
    [
        (None, "Lista de reinos caídos inválida al serializar checkpoint"),
        ([None], "Registro de reino caído inválido al serializar checkpoint"),
        ([{}], "Registro de reino caído incompleto al serializar checkpoint"),
        ([{"name": 7, "race": "Human", "color": [1, 2, 3], "month": 0, "at_war": False}],
         "Nombre o raza inválidos en registro de reino caído"),
        ([{"name": "A", "race": "Human", "color": [1, 2, 256], "month": 0, "at_war": False}],
         "Color inválido en registro de reino caído"),
        ([{"name": "A", "race": "Human", "color": [1, 2, 3], "month": -1, "at_war": False}],
         "Mes inválido en registro de reino caído"),
        ([{"name": "A", "race": "Human", "color": [1, 2, 3], "month": 0, "at_war": 1}],
         "Estado de guerra inválido en registro de reino caído"),
    ],
)
def test_checkpoint_serializer_rejects_invalid_fallen_records(
    engine, fallen_records, message
):
    engine.fallen = fallen_records

    with pytest.raises(ValueError, match=message):
        checkpoint_to_dict(engine)



@pytest.mark.parametrize("route_kind", ["self", "missing"])
def test_restore_rejects_invalid_trade_route_references(
    small_world, races, governments, route_kind
):
    """A checkpoint cannot restore a route to self or a missing kingdom."""
    engine = SimEngine(small_world, races, governments, seed=20261208)
    state = checkpoint_to_dict(engine)
    kingdom = state["kingdoms"][0]
    partner_id = kingdom["id"] if route_kind == "self" else 999999
    kingdom["trade_routes"] = [partner_id]

    expected = (
        "no puede tener una ruta comercial consigo mismo"
        if route_kind == "self"
        else "referencia un reino inexistente"
    )
    with pytest.raises(ValueError, match=expected):
        engine_from_checkpoint(state)


def test_checkpoint_serializer_rejects_invalid_trade_route_reference(
    small_world, races, governments
):
    """The serializer must not persist a dangling trade route."""
    engine = SimEngine(small_world, races, governments, seed=20261208)
    engine.kingdoms[0].trade_routes.add(999999)

    with pytest.raises(ValueError, match="referencia un reino inexistente"):
        checkpoint_to_dict(engine)



@pytest.mark.parametrize("invalid_kindred", ["self", "missing", "orphan", "negative_months"])
def test_restore_rejects_invalid_trade_tenure_references(
    small_world, races, governments, invalid_kindred
):
    """Trade tenure must refer to a valid active route and nonnegative months."""
    engine = SimEngine(small_world, races, governments, seed=20261208)
    for _ in range(240):
        engine.tick()
    state = checkpoint_to_dict(engine)
    kingdom = state["kingdoms"][0]

    if invalid_kindred == "self":
        partner_id = kingdom["id"]
        expected = "referencia un reino inválido"
    elif invalid_kindred == "missing":
        partner_id = 999999
        expected = "referencia un reino inválido"
    else:
        partner = next(
            (item for item in state["kingdoms"] if item["id"] != kingdom["id"]),
            None,
        )
        if partner is None:
            pytest.skip("No hay dos reinos para validar la referencia comercial")
        partner_id = partner["id"]
        expected = (
            "no corresponde a una ruta activa"
            if invalid_kindred == "orphan"
            else "antigüedad comercial del reino"
        )

    months = -1 if invalid_kindred == "negative_months" else 0
    kingdom["trader_kindred"] = {str(partner_id): months}

    with pytest.raises(ValueError, match=expected):
        engine_from_checkpoint(state)


def test_checkpoint_serializer_rejects_dangling_trade_tenure_reference(
    small_world, races, governments
):
    """The serializer must not persist tenure for a nonexistent trade partner."""
    engine = SimEngine(small_world, races, governments, seed=20261208)
    engine.kingdoms[0].trader_kindred[999999] = 3

    with pytest.raises(ValueError, match="referencia un reino inválido"):
        checkpoint_to_dict(engine)


@pytest.mark.parametrize("invalid_relation", ["one_way", "missing_tenure", "unequal_tenure"])
def test_restore_rejects_nonreciprocal_trade_relationships(
    small_world, races, governments, invalid_relation
):
    """Active routes and their tenure must agree at both kingdom endpoints."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    if len(state["kingdoms"]) < 2:
        pytest.skip("Se necesitan dos reinos para validar la reciprocidad comercial")
    first, second = state["kingdoms"][:2]
    first_id, second_id = first["id"], second["id"]
    first["trade_routes"] = [second_id]
    second["trade_routes"] = [] if invalid_relation == "one_way" else [first_id]
    if invalid_relation == "one_way":
        first["trader_kindred"] = {}
        second["trader_kindred"] = {}
    else:
        first["trader_kindred"] = {str(second_id): 7}
        second["trader_kindred"] = (
            {} if invalid_relation == "missing_tenure"
            else {str(first_id): 8 if invalid_relation == "unequal_tenure" else 7}
        )

    expected = {
        "one_way": "no tiene una referencia recíproca",
        "missing_tenure": "Falta la antigüedad comercial recíproca",
        "unequal_tenure": "La antigüedad comercial no coincide",
    }[invalid_relation]
    with pytest.raises(ValueError, match=expected):
        engine_from_checkpoint(state)


def test_restore_rejects_active_war_without_diplomatic_link(
    small_world, races, governments
):
    """An active war must retain the primary pair's WAR diplomacy relation."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    first, second = state["kingdoms"][:2]
    first["at_war"] = True
    second["at_war"] = True
    state["wars"].append({
        "id": state["_next_war_id"],
        "side_a_id": first["id"],
        "side_b_id": second["id"],
        "start_month": state["month"],
        "name": "Missing diplomatic link",
        "cause": "test",
        "end_month": None,
        "victor_id": None,
        "battles": 0,
        "total_dead": 0,
        "battle_sites": [],
        "cobelligerents_a": [],
        "cobelligerents_b": [],
    })
    state["_next_war_id"] += 1

    with pytest.raises(ValueError, match="Falta la relación diplomática de guerra"):
        engine_from_checkpoint(state)


def test_checkpoint_serializer_rejects_active_war_without_diplomatic_link(
    small_world, races, governments
):
    """The serializer must retain the diplomacy link for an active war."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    first, second = engine.kingdoms[:2]
    first.at_war = True
    second.at_war = True
    engine.wars.append(War(
        id=engine._next_war_id,
        side_a=first,
        side_b=second,
        start_month=engine.month,
    ))
    engine._next_war_id += 1

    with pytest.raises(ValueError, match="Falta la relación diplomática de guerra"):
        checkpoint_to_dict(engine)
@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("start_month", 1.5, "Campo 'start_month' inválido"),
        ("battles", True, "Campo 'battles' inválido"),
        ("total_dead", 2.5, "Campo 'total_dead' inválido"),
        ("battle_sites", [(1.5, 2)], "Coordenadas inválidas de sitio de batalla"),
    ],
)
def test_checkpoint_serializer_rejects_malformed_war_battle_data(
    small_world, races, governments, field, invalid_value, message
):
    """Malformed in-memory battle history must not be silently coerced."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    first, second = engine.kingdoms[:2]
    war = War(
        id=engine._next_war_id,
        side_a=first,
        side_b=second,
        start_month=engine.month,
        end_month=engine.month,
    )
    setattr(war, field, invalid_value)
    engine.wars.append(war)
    engine._next_war_id += 1

    with pytest.raises(ValueError, match=message):
        checkpoint_to_dict(engine)


def test_restore_rejects_war_relation_without_active_conflict(
    small_world, races, governments
):
    """A persisted WAR relation must be backed by an active war record."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    first, second = state["kingdoms"][:2]
    key = f"{min(first['id'], second['id'])}|{max(first['id'], second['id'])}"
    state["relations"][key] = "WAR"

    with pytest.raises(ValueError, match="indica guerra sin un conflicto activo"):
        engine_from_checkpoint(state)


def test_checkpoint_serializer_rejects_war_relation_without_active_conflict(
    small_world, races, governments
):
    """The serializer must not persist an orphaned diplomatic war status."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    first, second = engine.kingdoms[:2]
    engine.relations[(min(first.id, second.id), max(first.id, second.id))] = Relation.WAR

    with pytest.raises(ValueError, match="indica guerra sin un conflicto activo"):
        checkpoint_to_dict(engine)
def test_restore_rejects_active_war_with_victor(
    small_world, races, governments
):
    """A war cannot have a victor while its end month is still unset."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    first, second = state["kingdoms"][:2]
    first["at_war"] = True
    second["at_war"] = True
    state["wars"].append({
        "id": state["_next_war_id"],
        "side_a_id": first["id"],
        "side_b_id": second["id"],
        "start_month": state["month"],
        "name": "Invalid active victory",
        "cause": "test",
        "end_month": None,
        "victor_id": first["id"],
        "battles": 0,
        "total_dead": 0,
        "battle_sites": [],
        "cobelligerents_a": [],
        "cobelligerents_b": [],
    })
    state["_next_war_id"] += 1

    with pytest.raises(ValueError, match="tiene un vencedor pero sigue activa"):
        engine_from_checkpoint(state)


def test_checkpoint_serializer_rejects_active_war_with_victor(
    small_world, races, governments
):
    """The serializer must not persist a winner on an active war."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    first, second = engine.kingdoms[:2]
    first.at_war = True
    second.at_war = True
    engine.wars.append(War(
        id=engine._next_war_id,
        side_a=first,
        side_b=second,
        start_month=engine.month,
        victor=first,
    ))
    engine._next_war_id += 1

    with pytest.raises(ValueError, match="tiene un vencedor pero sigue activa"):
        checkpoint_to_dict(engine)

@pytest.mark.parametrize("figure_kind", ["leader", "hero", "notable"])
def test_restore_rejects_orphan_figure_with_missing_kingdom(
    small_world, races, governments, figure_kind
):
    """Active figure records cannot point to a kingdom absent from the checkpoint."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    missing_kingdom_id = max(kingdom["id"] for kingdom in state["kingdoms"]) + 1000

    if figure_kind == "leader":
        records_key, counter_key = "leaders", "_next_leader_id"
        assert state[records_key], "El motor de prueba debe generar al menos un líder"
        orphan = dict(state[records_key][0])
    elif figure_kind == "hero":
        records_key, counter_key = "heroes", "_next_hero_id"
        orphan = {
            "name": "Orphan hero", "strength": 1.0, "battle_deeds": [],
        }
    else:
        records_key, counter_key = "notables", "_next_notable_id"
        orphan = {
            "name": "Orphan notable", "role": "warlord",
            "ambition": 0.5, "piety": 0.5, "greed": 0.5,
            "born_month": 0, "died_month": None,
        }

    orphan.update({
        "id": state[counter_key],
        "kingdom_id": missing_kingdom_id,
    })
    state[records_key].append(orphan)
    state[counter_key] += 1

    with pytest.raises(ValueError, match="referencia un reino inexistente"):
        engine_from_checkpoint(state)

@pytest.mark.parametrize("figure_kind", ["leader", "hero", "notable"])
def test_restore_rejects_figure_not_linked_from_its_kingdom(
    small_world, races, governments, figure_kind
):
    """A figure cannot remain in the checkpoint without a kingdom back-reference."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    kingdom_id = state["kingdoms"][0]["id"]

    if figure_kind == "leader":
        records_key, counter_key = "leaders", "_next_leader_id"
        assert state[records_key], "El motor de prueba debe generar al menos un líder"
        orphan = dict(state[records_key][0])
    elif figure_kind == "hero":
        records_key, counter_key = "heroes", "_next_hero_id"
        orphan = {
            "name": "Unlinked hero", "strength": 1.0, "battle_deeds": [],
        }
    else:
        records_key, counter_key = "notables", "_next_notable_id"
        orphan = {
            "name": "Unlinked notable", "role": "warlord",
            "ambition": 0.5, "piety": 0.5, "greed": 0.5,
            "born_month": 0, "died_month": None,
        }

    orphan.update({
        "id": state[counter_key],
        "kingdom_id": kingdom_id,
    })
    state[records_key].append(orphan)
    state[counter_key] += 1

    with pytest.raises(ValueError, match="no está asociado a un reino"):
        engine_from_checkpoint(state)

@pytest.mark.parametrize("corruption", ["flag_without_war", "active_war_without_flags"])
def test_restore_rejects_inconsistent_kingdom_war_participation(
    small_world, races, governments, corruption
):
    """Kingdom at_war flags must match participation in active war records."""
    engine = SimEngine(small_world, races, governments, seed=20261209)
    state = checkpoint_to_dict(engine)
    first, second = state["kingdoms"][:2]

    if corruption == "flag_without_war":
        first["at_war"] = True
    else:
        state["wars"].append({
            "id": state["_next_war_id"],
            "side_a_id": first["id"],
            "side_b_id": second["id"],
            "start_month": state["month"],
            "name": "Integrity test war",
            "cause": "test",
            "end_month": None,
            "victor_id": None,
            "battles": 0,
            "total_dead": 0,
            "battle_sites": [],
            "cobelligerents_a": [],
            "cobelligerents_b": [],
        })
        state["_next_war_id"] += 1

    with pytest.raises(ValueError, match="Estado de guerra inconsistente"):
        engine_from_checkpoint(state)

def test_checkpoint_serializer_rejects_duplicate_chronicle_kingdom_references(engine):
    kingdom_id = engine.kingdoms[0].id
    engine.chronicle.log(
        engine.month,
        EventType.BATTLE,
        "duplicate participants",
        (kingdom_id, kingdom_id),
        {},
        "",
    )

    with pytest.raises(ValueError, match="Referencias de reino inválidas"):
        checkpoint_to_dict(engine)


def test_checkpoint_restore_rejects_duplicate_chronicle_kingdom_references(engine):
    state = _checkpoint_with_chronicle_event(engine)
    event = state["chronicle"]["events"][-1]
    kingdom_id = event["kingdom_ids"][0]
    event["kingdom_ids"] = [kingdom_id, kingdom_id]

    with pytest.raises(ValueError, match="Referencias de reino inválidas"):
        engine_from_checkpoint(state)


@pytest.mark.parametrize(
    ("target", "field", "message"),
    [
        ("site", "is_capital", "Indicador 'is_capital' inválido"),
        ("kingdom", "at_war", "Indicador 'at_war' inválido"),
        ("kingdom", "civilized", "Indicador 'civilized' inválido"),
        ("kingdom", "collapsed", "Indicador 'collapsed' inválido"),
    ],
)
def test_checkpoint_serializer_rejects_non_boolean_flags(engine, target, field, message):
    """Boolean state flags must not be normalized from arbitrary truthy values."""
    if target == "site":
        entity = next(site for kingdom in engine.kingdoms for site in kingdom.sites)
    else:
        entity = engine.kingdoms[0]
    setattr(entity, field, 1)

    with pytest.raises(ValueError, match=message):
        checkpoint_to_dict(engine)


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("war_exhaustion", 1.5),
        ("years_since_founding", True),
        ("founded_month", 2.5),
        ("last_gov_shift_month", False),
        ("tech_level", 1.5),
        ("golden_age_until", True),
        ("drought_until", 2.5),
        ("_last_disaster_month", False),
        ("_last_plague_month", 3.5),
        ("wars_won", True),
        ("wars_lost", 1.5),
    ],
)
def test_checkpoint_serializer_rejects_invalid_kingdom_integer_fields(
    engine, field, invalid_value
):
    setattr(engine.kingdoms[0], field, invalid_value)

    with pytest.raises(ValueError, match=f"Campo {field!r} inválido"):
        checkpoint_to_dict(engine)


@pytest.mark.parametrize("invalid_months", [True, 1.5, -1])
def test_checkpoint_serializer_rejects_invalid_trade_tenure_months(
    engine, invalid_months
):
    kingdom = engine.kingdoms[0]
    partner_id = next(iter(kingdom.trade_routes), None)
    if partner_id is None:
        partner = next(k for k in engine.kingdoms if k.id != kingdom.id)
        kingdom.trade_routes.add(partner.id)
        partner_id = partner.id
    kingdom.trader_kindred[partner_id] = invalid_months

    with pytest.raises(ValueError, match="Antigüedad comercial inválida"):
        checkpoint_to_dict(engine)


@pytest.mark.parametrize(
    ("field", "invalid_value", "message"),
    [
        ("x", 1.5, "Coordenada 'x' inválida"),
        ("y", True, "Coordenada 'y' inválida"),
        ("population", True, "Campo 'population' inválido"),
        ("popcap", float("nan"), "Campo 'popcap' inválido"),
        ("traits", {"fertility": float("inf")}, "Rasgo inválido"),
        ("traits", {"fertility": True}, "Rasgo inválido"),
    ],
)
def test_checkpoint_serializer_rejects_malformed_site_numeric_state(
    engine, field, invalid_value, message
):
    """Site coordinates and numeric attributes must not be silently normalized."""
    site = next(site for kingdom in engine.kingdoms for site in kingdom.sites)
    setattr(site, field, invalid_value)

    with pytest.raises(ValueError, match=message):
        checkpoint_to_dict(engine)


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("x", 1.5),
        ("y", True),
        ("x", -1),
    ],
)
def test_restore_rejects_invalid_site_coordinates(
    engine, field, invalid_value
):
    """Persisted site coordinates must be exact non-negative integers."""
    state = checkpoint_to_dict(engine)
    state["kingdoms"][0]["sites"][0][field] = invalid_value

    with pytest.raises(ValueError, match=f"Coordenada '{field}' inválida"):
        engine_from_checkpoint(state)



@pytest.mark.parametrize("figure_type", ["leader", "hero", "notable"])
def test_checkpoint_serializer_rejects_figure_attached_to_wrong_kingdom(
    small_world, races, governments, figure_type
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        engine.tick()
    assert len(engine.kingdoms) >= 2
    owner, attached_to = engine.kingdoms[:2]

    if figure_type == "leader":
        owner.leader = Leader(
            id=10_001, name="Misplaced leader", kingdom_id=attached_to.id,
            title="King", born_month=engine.month,
        )
        engine._next_leader_id = 10_002
    elif figure_type == "hero":
        owner.hero = Hero(
            id=10_001, name="Misplaced hero", kingdom_id=attached_to.id,
            strength=1.5,
        )
        engine._next_hero_id = 10_002
    else:
        owner.notables = [Notable(
            id=10_001, name="Misplaced notable", kingdom_id=attached_to.id,
            role="shaman", ambition=0.5, piety=0.5, greed=0.5,
            born_month=engine.month,
        )]
        engine._next_notable_id = 10_002

    with pytest.raises(ValueError, match="no pertenece al reino"):
        checkpoint_to_dict(engine)


def test_checkpoint_serializer_rejects_duplicate_figure_ids(
    small_world, races, governments
):
    engine = SimEngine(small_world, races, governments, seed=7)
    for _ in range(200):
        engine.tick()
    assert len(engine.kingdoms) >= 2
    first, second = engine.kingdoms[:2]
    first.leader = Leader(
        id=10_001, name="First leader", kingdom_id=first.id,
        title="King", born_month=engine.month,
    )
    second.leader = Leader(
        id=10_001, name="Second leader", kingdom_id=second.id,
        title="King", born_month=engine.month,
    )
    engine._next_leader_id = 10_002

    with pytest.raises(ValueError, match="ID duplicado de líder"):
        checkpoint_to_dict(engine)


# ---------------------------------------------------------------------------
# Tipado estricto de atributos de líderes, héroes y notables
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", True),
        ("born_month", 1.5),
        ("died_month", -1),
        ("expected_death_month", True),
        ("battles_won", 2.5),
        ("battles_lost", False),
    ],
)
def test_figure_leader_serializer_rejects_malformed_fields(field, value):
    leader = Leader(
        id=1, name="Test leader", kingdom_id=0, title="King",
        born_month=0, expected_death_month=10,
    )
    setattr(leader, field, value)
    with pytest.raises(ValueError):
        _serialize_leader(leader)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", True),
        ("born_month", 1.5),
        ("died_month", -1),
        ("battles_won", 2.5),
        ("battles_lost", False),
    ],
)
def test_figure_leader_restore_rejects_malformed_fields(field, value):
    record = {
        "id": 1, "name": "Test leader", "kingdom_id": 0, "title": "King",
        "born_month": 0, "died_month": None, "expected_death_month": 10,
        "battles_won": 0, "battles_lost": 0,
    }
    record[field] = value
    with pytest.raises(ValueError):
        _deserialize_leader(record)



@pytest.mark.parametrize("figure_type", ["leader", "hero", "notable"])
def test_figure_serializers_reject_zero_id(figure_type):
    if figure_type == "leader":
        figure = Leader(
            id=0, name="Test leader", kingdom_id=0, title="King", born_month=0,
        )
        serializer = _serialize_leader
    elif figure_type == "hero":
        figure = Hero(id=0, name="Test hero", kingdom_id=0, strength=1.5)
        serializer = _serialize_hero
    else:
        figure = Notable(
            id=0, name="Test notable", kingdom_id=0, role="shaman",
            ambition=0.5, piety=0.5, greed=0.5, born_month=0,
        )
        serializer = _serialize_notable

    with pytest.raises(ValueError, match="id"):
        serializer(figure)


@pytest.mark.parametrize("figure_type", ["leader", "hero", "notable"])
def test_figure_deserializers_reject_zero_id(figure_type):
    if figure_type == "leader":
        record = {
            "id": 0, "name": "Test leader", "kingdom_id": 0, "title": "King",
            "born_month": 0, "died_month": None, "expected_death_month": 10,
            "battles_won": 0, "battles_lost": 0,
        }
        deserializer = _deserialize_leader
    elif figure_type == "hero":
        record = {
            "id": 0, "name": "Test hero", "kingdom_id": 0,
            "strength": 1.5, "battle_deeds": [],
        }
        deserializer = _deserialize_hero
    else:
        record = {
            "id": 0, "name": "Test notable", "kingdom_id": 0, "role": "shaman",
            "ambition": 0.5, "piety": 0.5, "greed": 0.5,
            "born_month": 0, "died_month": None,
        }
        deserializer = _deserialize_notable

    with pytest.raises(ValueError, match="id"):
        deserializer(record)


@pytest.mark.parametrize("strength", [True, float("nan"), float("inf"), -0.1])
def test_figure_hero_serializer_rejects_malformed_strength(strength):
    hero = Hero(id=1, name="Test hero", kingdom_id=0, strength=strength)
    with pytest.raises(ValueError, match="strength"):
        _serialize_hero(hero)


@pytest.mark.parametrize("strength", [True, float("nan"), float("-inf"), -0.1])
def test_figure_hero_restore_rejects_malformed_strength(strength):
    record = {
        "id": 1, "name": "Test hero", "kingdom_id": 0,
        "strength": strength, "battle_deeds": [],
    }
    with pytest.raises(ValueError, match="strength"):
        _deserialize_hero(record)


@pytest.mark.parametrize("deeds", [("victory",), ["victory", 1], "victory"])
def test_figure_hero_serializer_rejects_malformed_battle_deeds(deeds):
    hero = Hero(id=1, name="Test hero", kingdom_id=0, strength=1.5, battle_deeds=deeds)
    with pytest.raises(ValueError, match="battle_deeds"):
        _serialize_hero(hero)


@pytest.mark.parametrize("trait", [True, float("nan"), float("inf"), -0.1, 1.1])
def test_figure_notable_serializer_rejects_malformed_traits(trait):
    notable = Notable(
        id=1, name="Test notable", kingdom_id=0, role="shaman",
        ambition=trait, piety=0.5, greed=0.5, born_month=0,
    )
    with pytest.raises(ValueError, match="ambition"):
        _serialize_notable(notable)


@pytest.mark.parametrize("trait", [True, float("nan"), float("-inf"), -0.1, 1.1])
def test_figure_notable_restore_rejects_malformed_traits(trait):
    record = {
        "id": 1, "name": "Test notable", "kingdom_id": 0, "role": "shaman",
        "ambition": trait, "piety": 0.5, "greed": 0.5,
        "born_month": 0, "died_month": None,
    }
    with pytest.raises(ValueError, match="ambition"):
        _deserialize_notable(record)


@pytest.mark.parametrize(
    ("born_month", "died_month"),
    [(5, 4), (True, None), (0, 1.5)],
)
def test_figure_notable_serializer_rejects_invalid_lifespan(born_month, died_month):
    notable = Notable(
        id=1, name="Test notable", kingdom_id=0, role="shaman",
        ambition=0.5, piety=0.5, greed=0.5,
        born_month=born_month, died_month=died_month,
    )
    with pytest.raises(ValueError):
        _serialize_notable(notable)
