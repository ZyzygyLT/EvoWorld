"""Serialización completa y versionada de SimEngine para recuperación de checkpoints.

Formato: JSON (estándar de Python, sin dependencias externas) con codificación
explícita para arrays NumPy, generadores aleatorios, sets, tuples, enums y
dataclasses. engine_to_dict se conserva inalterado para la vista del cliente;
este módulo es exclusivamente para restauración exacta del motor.

Estructura del documento:
    {
        "_checkpoint_version": 1,
        "_checkpoint_type": "simengine",
        "month": int,
        "seed": int,
        "world_config": {...},
        "world_maps": {name: ndarray_encoded},
        "rng_state": {...},
        "races": [...],
        "governments": [...],
        "kingdoms": [...],
        "wars": [...],
        "beasts": [...],
        "relations": {"0|1": "PEACE", ...},
        "chronicle": {"_next_event_id": int, "events": [...], "_by_kingdom": {...}},
        "fallen": [...],
        "_next_war_id": int, "_next_leader_id": int, "_next_hero_id": int,
        "_next_beast_id": int, "_next_notable_id": int,
        "_milestones": [...], "_world_techs": [...], "_color_counter": int,
        "_occupancy": ndarray_encoded, "_battle_heat": ndarray_encoded
    }
"""

from __future__ import annotations

import json
import math
from enum import Enum
from typing import Any

import numpy as np

from worldsim.sim.engine import SimEngine
from worldsim.sim.models import (
    Beast,
    Chronicle,
    Event,
    EventType,
    GovernmentType,
    Hero,
    Kingdom,
    Leader,
    Notable,
    Race,
    Relation,
    Site,
    TRIBAL_GOVERNMENT,
    War,
)
from worldsim.worldgen import World, WorldConfig

CHECKPOINT_VERSION = 2


# ---------------------------------------------------------------------------
# Codificadores / decodificadores de bajo nivel
# ---------------------------------------------------------------------------

def _encode_ndarray(arr: np.ndarray) -> dict[str, Any]:
    """Codifica un array NumPy como diccionario JSON-serializable.

    Usa el marcador reservado ``__checkpoint_array__`` en lugar de
    ``__type__`` para evitar colisiones con claves legítimas de diccionarios
    de parámetros de eventos.
    """
    return {
        "__checkpoint_array__": 1,
        "dtype": str(arr.dtype),
        "shape": list(arr.shape),
        "data": arr.tolist(),
    }


def _is_encoded_ndarray(d: Any) -> bool:
    """Devuelve True si ``d`` es un diccionario que representa un array
    NumPy codificado con el marcador reservado."""
    return (
        isinstance(d, dict)
        and type(d.get("__checkpoint_array__")) is int
        and d["__checkpoint_array__"] == 1
        and "dtype" in d
        and "shape" in d
        and "data" in d
    )


def _decode_ndarray(d: dict[str, Any]) -> np.ndarray:
    """Reconstruye un array NumPy y valida sus metadatos serializados."""
    if not _is_encoded_ndarray(d):
        raise ValueError(
            "Formato de array NumPy codificado inválido: "
            "se esperaba el marcador '__checkpoint_array__'"
        )

    dtype = d["dtype"]
    shape = d["shape"]
    if not isinstance(dtype, str) or not dtype:
        raise ValueError("Formato de array NumPy inválido: 'dtype' debe ser texto")
    if (
        not isinstance(shape, list)
        or any(not isinstance(dim, int) or isinstance(dim, bool) or dim < 0 for dim in shape)
    ):
        raise ValueError(
            "Formato de array NumPy inválido: 'shape' debe ser una lista "
            "de dimensiones enteras no negativas"
        )

    try:
        decoded_dtype = np.dtype(dtype)
        if decoded_dtype.kind not in "biuf":
            raise ValueError("dtype no numérico compatible")

        data = d["data"]

        def validate_values(value: Any, depth: int) -> None:
            if depth < len(shape):
                if not isinstance(value, list) or len(value) != shape[depth]:
                    raise ValueError("data no coincide con shape")
                for item in value:
                    validate_values(item, depth + 1)
                return

            if decoded_dtype.kind == "b":
                valid = type(value) is bool
            elif decoded_dtype.kind in "iu":
                valid = type(value) is int
                if valid:
                    limits = np.iinfo(decoded_dtype)
                    valid = limits.min <= value <= limits.max
            else:
                valid = (
                    type(value) in (int, float)
                    and math.isfinite(value)
                )
            if not valid:
                raise ValueError("valor incompatible con dtype")

        validate_values(data, 0)
        array = np.array(data, dtype=decoded_dtype).reshape(shape)
        if decoded_dtype.kind == "f" and not np.isfinite(array).all():
            raise ValueError("valor flotante fuera de rango")
        return array
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Formato de array NumPy inválido: dtype, shape o data incompatibles") from exc


def _encode_rng_state(rng: np.random.Generator) -> dict[str, Any]:
    """Codifica el estado del generador aleatorio NumPy."""
    bg = rng.bit_generator
    raw = bg.state
    bit_gen_name = raw["bit_generator"]
    state_inner = raw["state"]

    # state_inner es un dict como {"state": ndarray, "inc": int} para PCG64
    encoded_inner: dict[str, Any] = {}
    for key, val in state_inner.items():
        if isinstance(val, np.ndarray):
            encoded_inner[key] = _encode_ndarray(val)
        else:
            encoded_inner[key] = val

    return {
        "bit_generator": bit_gen_name,
        "state": encoded_inner,
        "has_uint32": int(raw["has_uint32"]),
        "uinteger": int(raw["uinteger"]),
    }


# Tipos de BitGenerator compatibles para reconstrucción del RNG.
_COMPATIBLE_BIT_GENERATORS = {"PCG64"}


def _decode_rng_state(d: dict[str, Any]) -> np.random.Generator:
    """Reconstruye un generador aleatorio y normaliza errores de formato."""
    if not isinstance(d, dict):
        raise ValueError("Estado RNG inválido en checkpoint")
    bit_gen_name = d.get("bit_generator")
    if not isinstance(bit_gen_name, str) or bit_gen_name not in _COMPATIBLE_BIT_GENERATORS:
        raise ValueError(
            f"BitGenerator no compatible en checkpoint: {bit_gen_name!r}. "
            f"Tipos soportados: {sorted(_COMPATIBLE_BIT_GENERATORS)}"
        )
    inner_state = d.get("state")
    if not isinstance(inner_state, dict):
        raise ValueError("Estado interno RNG inválido en checkpoint")
    if not {"state", "inc"}.issubset(inner_state):
        raise ValueError("Estado interno PCG64 incompleto en checkpoint")
    if "has_uint32" not in d or "uinteger" not in d:
        raise ValueError("Metadatos RNG incompletos en checkpoint")

    rng = np.random.default_rng(0)  # semilla dummy; se sobreescribe el estado
    inner: dict[str, Any] = {}
    for key, val in inner_state.items():
        if key == "state" and _is_encoded_ndarray(val):
            inner[key] = _decode_ndarray(val)
        else:
            inner[key] = val
    state = {
        "bit_generator": bit_gen_name,
        "state": inner,
        "has_uint32": d["has_uint32"],
        "uinteger": d["uinteger"],
    }
    try:
        rng.bit_generator.state = state
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Estado RNG inválido en checkpoint") from exc
    return rng


# ---------------------------------------------------------------------------
# Serialización por dominio
# ---------------------------------------------------------------------------

def _serialize_world_config(cfg: WorldConfig) -> dict[str, Any]:
    return {
        "width": cfg.width,
        "height": cfg.height,
        "seed": cfg.seed,
        "big_hills": cfg.big_hills,
        "small_hills": cfg.small_hills,
        "rivers": cfg.rivers,
        "margin": cfg.margin,
        "sea_level": cfg.sea_level,
    }


def _deserialize_world_config(d: dict[str, Any]) -> WorldConfig:
    if not isinstance(d, dict):
        raise ValueError("Configuración de mundo inválida en checkpoint: se esperaba un objeto/diccionario")
    required_ints = ("width", "height", "seed")
    for field in required_ints:
        value = d.get(field)
        if type(value) is not int:
            raise ValueError(
                f"Configuración de mundo inválida en checkpoint: {field!r} debe ser un entero"
            )
    if d["width"] <= 0 or d["height"] <= 0 or d["seed"] < 0:
        raise ValueError(
            "Configuración de mundo inválida en checkpoint: dimensiones positivas y seed no negativa requeridas"
        )
    for field, default in (("big_hills", 250), ("small_hills", 1000), ("rivers", 12)):
        value = d.get(field, default)
        if type(value) is not int or value < 0:
            raise ValueError(
                f"Configuración de mundo inválida en checkpoint: {field!r} debe ser un entero no negativo"
            )
    for field, default in (("margin", 0.1), ("sea_level", 0.2)):
        value = d.get(field, default)
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(
                f"Configuración de mundo inválida en checkpoint: {field!r} debe ser un número finito"
            )
    return WorldConfig(
        width=d["width"],
        height=d["height"],
        seed=d["seed"],
        big_hills=d.get("big_hills", 250),
        small_hills=d.get("small_hills", 1000),
        rivers=d.get("rivers", 12),
        margin=d.get("margin", 0.1),
        sea_level=d.get("sea_level", 0.2),
    )


def _serialize_race(r: Race) -> dict[str, Any]:
    return {
        "name": r.name,
        "preferred_biomes": list(r.preferred_biomes),
        "strength": r.strength,
        "size": r.size,
        "reproduction": r.reproduction,
        "aggressiveness": r.aggressiveness,
        "form": r.form,
    }


def _deserialize_race(d: dict[str, Any]) -> Race:
    name = d["name"]
    if not isinstance(name, str) or not name:
        raise ValueError("Nombre inválido para raza en checkpoint")

    from worldsim.worldgen.biomes import Biome

    encoded_biomes = d["preferred_biomes"]
    valid_biomes = {int(biome) for biome in Biome}
    if (
        not isinstance(encoded_biomes, list)
        or any(type(biome) is not int or biome not in valid_biomes
               for biome in encoded_biomes)
    ):
        raise ValueError(f"Biomas preferidos inválidos para raza {name!r}")

    form = d["form"]
    if not isinstance(form, str) or form not in {"civilized", "tribal", "site"}:
        raise ValueError(f"Forma inválida para raza {name!r}")

    numeric_fields = {}
    for field, minimum, maximum in (
        ("strength", 1, 3),
        ("size", 1, None),
        ("reproduction", 1, None),
        ("aggressiveness", 0, 2),
    ):
        value = d[field]
        if type(value) is not int or value < minimum or (
            maximum is not None and value > maximum
        ):
            raise ValueError(f"Campo {field!r} inválido para raza {name!r}")
        numeric_fields[field] = value

    return Race(
        name=name,
        preferred_biomes=tuple(encoded_biomes),
        strength=numeric_fields["strength"],
        size=numeric_fields["size"],
        reproduction=numeric_fields["reproduction"],
        aggressiveness=numeric_fields["aggressiveness"],
        form=form,
    )


def _serialize_government(g: GovernmentType) -> dict[str, Any]:
    return {
        "name": g.name,
        "description": g.description,
        "aggressiveness": g.aggressiveness,
        "militarization": g.militarization,
        "tech_bonus": g.tech_bonus,
    }


def _deserialize_government(d: dict[str, Any]) -> GovernmentType:
    name = d["name"]
    if not isinstance(name, str) or not name:
        raise ValueError("Nombre inválido para gobierno en checkpoint")
    description = d["description"]
    if not isinstance(description, str):
        raise ValueError(f"Descripción inválida para gobierno {name!r}")

    aggressiveness = d["aggressiveness"]
    if type(aggressiveness) is not int or aggressiveness not in (1, 2):
        raise ValueError(f"Agresividad inválida para gobierno {name!r}")
    militarization = d["militarization"]
    if type(militarization) is not int or not 0 <= militarization <= 100:
        raise ValueError(f"Militarización inválida para gobierno {name!r}")
    tech_bonus = d["tech_bonus"]
    if type(tech_bonus) is not int:
        raise ValueError(f"Bonificación tecnológica inválida para gobierno {name!r}")

    return GovernmentType(
        name=name,
        description=description,
        aggressiveness=aggressiveness,
        militarization=militarization,
        tech_bonus=tech_bonus,
    )


def _serialize_site(s: Site) -> dict[str, Any]:
    if type(s.is_capital) is not bool:
        raise ValueError(
            f"Indicador 'is_capital' inválido para sitio {s.name!r}: "
            "se esperaba un booleano"
        )
    for field in ("x", "y"):
        value = getattr(s, field)
        if type(value) is not int or value < 0:
            raise ValueError(
                f"Coordenada {field!r} inválida para sitio {s.name!r} "
                "(Coordenadas inválidas para sitio): "
                "se esperaba un entero no negativo"
            )
    for field in ("population", "popcap"):
        value = getattr(s, field)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(
                f"Campo {field!r} inválido para sitio {s.name!r}: "
                "se esperaba un número finito no negativo"
            )
    if not isinstance(s.traits, dict):
        raise ValueError(f"Rasgos inválidos para sitio {s.name!r}")
    for key, value in s.traits.items():
        if (
            not isinstance(key, str)
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0.0 <= value <= 1.0
        ):
            raise ValueError(f"Rasgo inválido para sitio {s.name!r}: {key!r}")
    return {
        "x": s.x,
        "y": s.y,
        "name": s.name,
        "category": s.category,
        "population": float(s.population),
        "popcap": float(s.popcap),
        "is_capital": s.is_capital,
        "traits": {k: float(v) for k, v in s.traits.items()},
    }


def _deserialize_site(d: dict[str, Any]) -> Site:
    site_name = d["name"]
    if not isinstance(site_name, str) or not site_name:
        raise ValueError("Nombre inválido para sitio en checkpoint")
    category = d["category"]
    if not isinstance(category, str) or not category:
        raise ValueError(f"Categoría inválida para sitio {site_name!r}")
    is_capital = d["is_capital"]
    if type(is_capital) is not bool:
        raise ValueError(f"Indicador de capital inválido para sitio {site_name!r}")
    for field in ("x", "y"):
        value = d[field]
        if type(value) is not int or value < 0:
            raise ValueError(
                f"Coordenada {field!r} inválida para sitio {site_name!r} "
                "(Coordenadas inválidas para sitio): "
                "se esperaba un entero no negativo"
            )

    numeric_fields = {}
    for field in ("population", "popcap"):
        value = d[field]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(
                f"Campo {field!r} inválido para sitio {site_name!r}: "
                "se esperaba un número finito no negativo"
            )
        numeric_fields[field] = float(value)

    encoded_traits = d.get("traits", {})
    if not isinstance(encoded_traits, dict):
        raise ValueError(f"Rasgos inválidos para sitio {site_name!r}")
    traits = {}
    for key, value in encoded_traits.items():
        if (
            not isinstance(key, str)
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0.0 <= value <= 1.0
        ):
            raise ValueError(
                f"Rasgo inválido para sitio {site_name!r}: {key!r}"
            )
        traits[key] = float(value)

    return Site(
        x=d["x"],
        y=d["y"],
        name=site_name,
        category=category,
        population=numeric_fields["population"],
        popcap=numeric_fields["popcap"],
        is_capital=is_capital,
        traits=traits,
    )


def _validate_figure_integer(
    value: Any, field: str, figure_name: str, *, minimum: int = 0,
    allow_none: bool = False,
) -> None:
    if allow_none and value is None:
        return
    if type(value) is not int or value < minimum:
        raise ValueError(
            f"Campo {field!r} inválido para {figure_name}: "
            f"se esperaba un entero >= {minimum}"
        )


def _validate_figure_text(value: Any, field: str, figure_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"Campo {field!r} inválido para {figure_name}: se esperaba texto no vacío"
        )


def _validate_figure_number(
    value: Any, field: str, figure_name: str, *,
    minimum: float | None = None, maximum: float | None = None,
) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or (minimum is not None and value < minimum)
        or (maximum is not None and value > maximum)
    ):
        raise ValueError(
            f"Campo {field!r} inválido para {figure_name}: valor numérico fuera de rango"
        )


def _validate_figure_kingdom_id(value: Any, figure_name: str) -> None:
    _validate_figure_integer(value, "kingdom_id", figure_name)


def _validate_figure_dates(
    born_month: Any, died_month: Any, figure_name: str,
    expected_death_month: Any = None,
) -> None:
    _validate_figure_integer(born_month, "born_month", figure_name)
    _validate_figure_integer(
        died_month, "died_month", figure_name, allow_none=True
    )
    if died_month is not None and died_month < born_month:
        raise ValueError(f"Fecha de muerte anterior al nacimiento para {figure_name}")
    if expected_death_month is not None:
        _validate_figure_integer(
            expected_death_month, "expected_death_month", figure_name
        )
        if expected_death_month < born_month:
            raise ValueError(
                f"Fecha de muerte esperada anterior al nacimiento para {figure_name}"
            )


def _serialize_leader(l: Leader) -> dict[str, Any]:
    _validate_figure_integer(l.id, "id", "líder", minimum=1)
    _validate_figure_kingdom_id(l.kingdom_id, "líder")
    _validate_figure_text(l.name, "name", "líder")
    _validate_figure_text(l.title, "title", "líder")
    _validate_figure_dates(
        l.born_month, l.died_month, "líder", l.expected_death_month
    )
    _validate_figure_integer(l.battles_won, "battles_won", "líder")
    _validate_figure_integer(l.battles_lost, "battles_lost", "líder")
    return {
        "id": l.id,
        "name": l.name,
        "kingdom_id": l.kingdom_id,
        "title": l.title,
        "born_month": l.born_month,
        "died_month": l.died_month,
        "expected_death_month": l.expected_death_month,
        "battles_won": l.battles_won,
        "battles_lost": l.battles_lost,
    }


def _deserialize_figure_kingdom_id(d: dict[str, Any], figure_name: str) -> int:
    kingdom_id = d["kingdom_id"]
    _validate_figure_kingdom_id(kingdom_id, figure_name)
    return kingdom_id


def _deserialize_leader(d: dict[str, Any]) -> Leader:
    _validate_figure_integer(d["id"], "id", "líder", minimum=1)
    _validate_figure_text(d["name"], "name", "líder")
    _validate_figure_text(d["title"], "title", "líder")
    _validate_figure_dates(
        d["born_month"], d["died_month"], "líder", d["expected_death_month"]
    )
    _validate_figure_integer(d["battles_won"], "battles_won", "líder")
    _validate_figure_integer(d["battles_lost"], "battles_lost", "líder")
    return Leader(
        id=d["id"],
        name=d["name"],
        kingdom_id=_deserialize_figure_kingdom_id(d, "líder"),
        title=d["title"],
        born_month=d["born_month"],
        died_month=d["died_month"],
        expected_death_month=d["expected_death_month"],
        battles_won=d["battles_won"],
        battles_lost=d["battles_lost"],
    )


def _serialize_hero(h: Hero) -> dict[str, Any]:
    _validate_figure_integer(h.id, "id", "héroe", minimum=1)
    _validate_figure_kingdom_id(h.kingdom_id, "héroe")
    _validate_figure_text(h.name, "name", "héroe")
    _validate_figure_number(h.strength, "strength", "héroe", minimum=0.0)
    if not isinstance(h.battle_deeds, list) or any(
        not isinstance(deed, str) for deed in h.battle_deeds
    ):
        raise ValueError("Campo 'battle_deeds' inválido para héroe")
    return {
        "id": h.id,
        "name": h.name,
        "kingdom_id": h.kingdom_id,
        "strength": h.strength,
        "battle_deeds": list(h.battle_deeds),
    }


def _deserialize_hero(d: dict[str, Any]) -> Hero:
    _validate_figure_integer(d["id"], "id", "héroe", minimum=1)
    _validate_figure_text(d["name"], "name", "héroe")
    _validate_figure_number(d["strength"], "strength", "héroe", minimum=0.0)
    battle_deeds = d.get("battle_deeds", [])
    if not isinstance(battle_deeds, list) or any(
        not isinstance(deed, str) for deed in battle_deeds
    ):
        raise ValueError("Campo 'battle_deeds' inválido para héroe")
    return Hero(
        id=d["id"],
        name=d["name"],
        kingdom_id=_deserialize_figure_kingdom_id(d, "héroe"),
        strength=d["strength"],
        battle_deeds=list(battle_deeds),
    )


def _serialize_notable(n: Notable) -> dict[str, Any]:
    _validate_figure_integer(n.id, "id", "notable", minimum=1)
    _validate_figure_kingdom_id(n.kingdom_id, "notable")
    _validate_figure_text(n.name, "name", "notable")
    _validate_figure_text(n.role, "role", "notable")
    for field in ("ambition", "piety", "greed"):
        _validate_figure_number(
            getattr(n, field), field, "notable", minimum=0.0, maximum=1.0
        )
    _validate_figure_dates(n.born_month, n.died_month, "notable")
    return {
        "id": n.id,
        "name": n.name,
        "kingdom_id": n.kingdom_id,
        "role": n.role,
        "ambition": n.ambition,
        "piety": n.piety,
        "greed": n.greed,
        "born_month": n.born_month,
        "died_month": n.died_month,
    }


def _deserialize_notable(d: dict[str, Any]) -> Notable:
    _validate_figure_integer(d["id"], "id", "notable", minimum=1)
    _validate_figure_text(d["name"], "name", "notable")
    _validate_figure_text(d["role"], "role", "notable")
    for field in ("ambition", "piety", "greed"):
        _validate_figure_number(
            d[field], field, "notable", minimum=0.0, maximum=1.0
        )
    _validate_figure_dates(d["born_month"], d["died_month"], "notable")
    return Notable(
        id=d["id"],
        name=d["name"],
        kingdom_id=_deserialize_figure_kingdom_id(d, "notable"),
        role=d["role"],
        ambition=d["ambition"],
        piety=d["piety"],
        greed=d["greed"],
        born_month=d["born_month"],
        died_month=d["died_month"],
    )


def _serialize_kingdom(k: Kingdom) -> dict[str, Any]:
    for field, minimum in (
        ("war_exhaustion", 0),
        ("years_since_founding", 0),
        ("founded_month", 0),
        ("last_gov_shift_month", None),
        ("tech_level", 0),
        ("golden_age_until", None),
        ("drought_until", None),
        ("_last_disaster_month", None),
        ("_last_plague_month", None),
        ("wars_won", 0),
        ("wars_lost", 0),
    ):
        value = getattr(k, field)
        if type(value) is not int or (minimum is not None and value < minimum):
            expectation = "un entero" if minimum is None else f"un entero >= {minimum}"
            raise ValueError(
                f"Campo {field!r} inválido para reino {k.id!r}: "
                f"se esperaba {expectation}"
            )
    for partner_id, months in k.trader_kindred.items():
        if type(partner_id) is not int or partner_id < 0 or type(months) is not int or months < 0:
            raise ValueError(
                f"Antigüedad comercial inválida para reino {k.id!r}: "
                f"{partner_id!r} -> {months!r}"
            )
    for field in ("at_war", "civilized", "collapsed"):
        if type(getattr(k, field)) is not bool:
            raise ValueError(
                f"Indicador {field!r} inválido para reino {k.id!r}: "
                "se esperaba un booleano"
            )
    return {
        "id": k.id,
        "name": k.name,
        "race": k.race.name,
        "government": k.government.name,
        "color": list(k.color),
        "sites": [_serialize_site(s) for s in k.sites],
        "total_population": float(k.total_population),
        "at_war": k.at_war,
        "army_size": float(k.army_size),
        "army_pos": list(k.army_pos) if k.army_pos is not None else None,
        "war_exhaustion": k.war_exhaustion,
        "years_since_founding": k.years_since_founding,
        "leader_id": k.leader.id if k.leader is not None else None,
        "hero_id": k.hero.id if k.hero is not None else None,
        "notable_ids": [n.id for n in k.notables],
        "founded_month": k.founded_month,
        "population_history": [float(p) for p in k.population_history],
        "last_gov_shift_month": k.last_gov_shift_month,
        "tech_level": k.tech_level,
        "tech_progress": float(k.tech_progress),
        "techs": sorted(k.techs),
        "mods": {ak: float(av) for ak, av in k.mods.items()},
        "culture": {ak: float(av) for ak, av in k.culture.items()},
        "civilized": k.civilized,
        "golden_age_until": k.golden_age_until,
        "drought_until": k.drought_until,
        "happiness": float(k.happiness),
        "faith": k.faith,
        "temples": sorted(k.temples),
        "trade_routes": sorted(k.trade_routes),
        "trader_kindred": {str(pid): m for pid, m in k.trader_kindred.items()},
        "_last_disaster_month": k._last_disaster_month,
        "_last_plague_month": k._last_plague_month,
        "wars_won": k.wars_won,
        "wars_lost": k.wars_lost,
        "collapsed": k.collapsed,
    }


def _deserialize_kingdom(
    d: dict[str, Any],
    races_by_name: dict[str, Race],
    governments_by_name: dict[str, GovernmentType],
    leaders_by_id: dict[int, Leader],
    heroes_by_id: dict[int, Hero],
    notables_by_id: dict[int, Notable],
) -> Kingdom:
    sites = [_deserialize_site(sd) for sd in d["sites"]]
    race_name = d["race"]
    if race_name not in races_by_name:
        raise ValueError(f"Raza inexistente en reino {d.get('id')!r}: {race_name!r}")
    government_name = d["government"]
    if government_name not in governments_by_name:
        raise ValueError(
            f"Gobierno inexistente en reino {d.get('id')!r}: {government_name!r}"
        )
    race = races_by_name[race_name]
    government = governments_by_name[government_name]
    color = tuple(d["color"])

    for field in ("at_war", "civilized", "collapsed"):
        if type(d[field]) is not bool:
            raise ValueError(
                f"Indicador {field!r} inválido para reino {d.get('id')!r}: "
                "se esperaba un booleano"
            )

    k = Kingdom(
        id=d["id"],
        name=d["name"],
        race=race,
        government=government,
        color=color,
        sites=sites,
        total_population=float(d["total_population"]),
        at_war=d["at_war"],
        army_size=float(d["army_size"]),
        army_pos=tuple(d["army_pos"]) if d["army_pos"] is not None else None,
        war_exhaustion=int(d["war_exhaustion"]),
        years_since_founding=int(d["years_since_founding"]),
        leader=None,  # se asigna después
        hero=None,  # se asigna después
        notables=[],  # se asigna después
        founded_month=int(d["founded_month"]),
        population_history=[float(p) for p in d.get("population_history", [])],
        last_gov_shift_month=int(d["last_gov_shift_month"]),
        tech_level=int(d["tech_level"]),
        tech_progress=float(d["tech_progress"]),
        techs=set(d.get("techs", [])),
        mods={ak: float(av) for ak, av in d.get("mods", {}).items()},
        culture={ak: float(av) for ak, av in d.get("culture", {}).items()},
        civilized=d["civilized"],
        golden_age_until=int(d["golden_age_until"]),
        drought_until=int(d["drought_until"]),
        happiness=float(d["happiness"]),
        faith=d["faith"],
        temples=set(d.get("temples", [])),
        trade_routes=set(d.get("trade_routes", [])),
        trader_kindred={int(pid): int(m) for pid, m in d.get("trader_kindred", {}).items()},
        _last_disaster_month=int(d.get("_last_disaster_month", -9999)),
        _last_plague_month=int(d.get("_last_plague_month", -9999)),
        wars_won=int(d["wars_won"]),
        wars_lost=int(d["wars_lost"]),
        collapsed=d["collapsed"],
    )

    # Re-enlazar referencias y verificar que cada figura pertenece al reino.
    leader_id = d.get("leader_id")
    if leader_id is not None:
        if type(leader_id) is not int or leader_id < 1:
            raise ValueError(f"Referencia a líder inválida para el reino {k.id!r}: {leader_id!r}")
        if leader_id not in leaders_by_id:
            raise ValueError(
                f"El reino {k.id!r} referencia un líder inexistente: {leader_id!r}"
            )
        k.leader = leaders_by_id[leader_id]
        if k.leader.kingdom_id != k.id:
            raise ValueError(
                f"El líder {k.leader.id!r} no pertenece al reino {k.id!r}"
            )
    hero_id = d.get("hero_id")
    if hero_id is not None:
        if type(hero_id) is not int or hero_id < 1:
            raise ValueError(f"Referencia a héroe inválida para el reino {k.id!r}: {hero_id!r}")
        if hero_id not in heroes_by_id:
            raise ValueError(
                f"El reino {k.id!r} referencia un héroe inexistente: {hero_id!r}"
            )
        k.hero = heroes_by_id[hero_id]
        if k.hero.kingdom_id != k.id:
            raise ValueError(
                f"El héroe {k.hero.id!r} no pertenece al reino {k.id!r}"
            )
    encoded_notable_ids = d.get("notable_ids", [])
    if not isinstance(encoded_notable_ids, list):
        raise ValueError(f"Lista de referencias a notables inválida para el reino {k.id!r}")
    if any(type(nid) is not int or nid < 1 for nid in encoded_notable_ids):
        raise ValueError(f"El reino {k.id!r} contiene una referencia a notable inválida")
    if len(encoded_notable_ids) != len(set(encoded_notable_ids)):
        raise ValueError(f"El reino {k.id!r} contiene referencias a notables duplicadas")
    for notable_id in encoded_notable_ids:
        if notable_id not in notables_by_id:
            raise ValueError(
                f"El reino {k.id!r} referencia un notable inexistente: {notable_id!r}"
            )
    k.notables = [notables_by_id[nid] for nid in encoded_notable_ids]
    for notable in k.notables:
        if notable.kingdom_id != k.id:
            raise ValueError(
                f"El notable {notable.id!r} no pertenece al reino {k.id!r}"
            )

    return k


def _serialize_war(w: War) -> dict[str, Any]:
    # No coercionar campos numéricos: int(1.5) o int(True) ocultaría
    # corrupción en memoria y produciría un checkpoint que parece válido.
    for field, value, minimum in (
        ("id", w.id, 1),
        ("start_month", w.start_month, 0),
        ("battles", w.battles, 0),
        ("total_dead", w.total_dead, 0),
    ):
        if type(value) is not int or value < minimum:
            raise ValueError(
                f"Campo {field!r} inválido para la guerra {w.id!r}: "
                f"se esperaba un entero >= {minimum}"
            )
    if w.end_month is not None and (
        type(w.end_month) is not int or w.end_month < w.start_month
    ):
        raise ValueError(
            f"Mes final inválido para la guerra {w.id!r}: {w.end_month!r}"
        )
    if not isinstance(w.battle_sites, list):
        raise ValueError(f"Lista de sitios de batalla inválida para la guerra {w.id!r}")
    for site in w.battle_sites:
        if (
            not isinstance(site, (list, tuple))
            or len(site) != 2
            or any(type(coordinate) is not int for coordinate in site)
        ):
            raise ValueError(
                f"Coordenadas inválidas de sitio de batalla para la guerra {w.id!r}"
            )
    return {
        "id": w.id,
        "side_a_id": w.side_a.id,
        "side_b_id": w.side_b.id,
        "start_month": w.start_month,
        "name": w.name,
        "cause": w.cause,
        "end_month": w.end_month,
        "victor_id": w.victor.id if w.victor is not None else None,
        "battles": w.battles,
        "total_dead": w.total_dead,
        "battle_sites": [list(bs) for bs in w.battle_sites],
        "cobelligerents_a": [c.id for c in w.cobelligerents_a],
        "cobelligerents_b": [c.id for c in w.cobelligerents_b],
    }


def _deserialize_war(
    d: dict[str, Any],
    kingdoms_by_id: dict[int, Kingdom],
) -> War:
    side_a_id = d["side_a_id"]
    side_b_id = d["side_b_id"]
    if any(type(kid) is not int or kid < 0 for kid in (side_a_id, side_b_id)):
        raise ValueError(f"Referencias a bandos inválidas para la guerra {d.get('id')!r}")
    if side_a_id not in kingdoms_by_id or side_b_id not in kingdoms_by_id:
        missing_id = side_a_id if side_a_id not in kingdoms_by_id else side_b_id
        raise ValueError(
            f"La guerra {d.get('id')!r} referencia un reino inexistente: {missing_id}"
        )
    side_a = kingdoms_by_id[side_a_id]
    side_b = kingdoms_by_id[side_b_id]
    if side_a is side_b:
        raise ValueError(f"La guerra {d['id']!r} no puede enfrentar un reino consigo mismo")

    victor_id = d.get("victor_id")
    if victor_id is not None and (type(victor_id) is not int or victor_id < 0):
        raise ValueError(f"Referencia a vencedor inválida para la guerra {d['id']!r}: {victor_id!r}")
    if victor_id is not None and victor_id not in kingdoms_by_id:
        raise ValueError(
            f"La guerra {d.get('id')!r} referencia un reino inexistente como vencedor: {victor_id}"
        )
    victor = kingdoms_by_id[victor_id] if victor_id is not None else None
    if victor is not None and victor not in (side_a, side_b):
        raise ValueError(
            f"El vencedor de la guerra {d['id']!r} no pertenece a ninguno de sus bandos principales"
        )

    cob_ids_a = d.get("cobelligerents_a", [])
    cob_ids_b = d.get("cobelligerents_b", [])
    if not isinstance(cob_ids_a, list) or not isinstance(cob_ids_b, list):
        raise ValueError(f"Listas de cobeligerantes inválidas para la guerra {d['id']!r}")
    if any(type(kid) is not int or kid < 0 for kid in cob_ids_a + cob_ids_b):
        raise ValueError(f"Referencia a cobeligerante inválida para la guerra {d['id']!r}")
    if len(cob_ids_a) != len(set(cob_ids_a)):
        raise ValueError(f"La guerra {d['id']!r} contiene cobeligerantes duplicados en el bando A")
    if len(cob_ids_b) != len(set(cob_ids_b)):
        raise ValueError(f"La guerra {d['id']!r} contiene cobeligerantes duplicados en el bando B")
    if set(cob_ids_a) & set(cob_ids_b):
        raise ValueError(f"La guerra {d['id']!r} asigna un cobeligerante a ambos bandos")

    for kingdom_id in cob_ids_a + cob_ids_b:
        if kingdom_id not in kingdoms_by_id:
            raise ValueError(
                f"La guerra {d.get('id')!r} referencia un reino inexistente "
                f"como cobeligerante: {kingdom_id}"
            )
    cobelligerents_a = [kingdoms_by_id[cid] for cid in cob_ids_a]
    cobelligerents_b = [kingdoms_by_id[cid] for cid in cob_ids_b]
    primary_ids = {side_a.id, side_b.id}
    if primary_ids & (set(cob_ids_a) | set(cob_ids_b)):
        raise ValueError(
            f"La guerra {d['id']!r} repite un bando principal como cobeligerante"
        )

    start_month = d["start_month"]
    if type(start_month) is not int or start_month < 0:
        raise ValueError(
            f"Mes inicial inválido para la guerra {d.get('id')!r}: {start_month!r}"
        )
    end_month = d["end_month"]
    if end_month is not None and (
        type(end_month) is not int or end_month < start_month
    ):
        raise ValueError(
            f"Mes final inválido para la guerra {d.get('id')!r}: {end_month!r}"
        )
    battles = d["battles"]
    if type(battles) is not int or battles < 0:
        raise ValueError(
            f"Cantidad de batallas inválida para la guerra {d.get('id')!r}: {battles!r}"
        )
    total_dead = d["total_dead"]
    if type(total_dead) is not int or total_dead < 0:
        raise ValueError(
            f"Total de bajas inválido para la guerra {d.get('id')!r}: {total_dead!r}"
        )

    for field in ("name", "cause"):
        if not isinstance(d[field], str):
            raise ValueError(
                f"Campo {field!r} inválido para la guerra {d.get('id')!r}: "
                "se esperaba texto"
            )

    battle_sites = d.get("battle_sites", [])
    if not isinstance(battle_sites, list):
        raise ValueError(f"Lista de sitios de batalla inválida para la guerra {d['id']!r}")
    for battle_site in battle_sites:
        if (
            not isinstance(battle_site, (list, tuple))
            or len(battle_site) != 2
            or any(type(coordinate) is not int for coordinate in battle_site)
        ):
            raise ValueError(
                f"Coordenadas inválidas de sitio de batalla para la guerra {d['id']!r}"
            )
        x, y = battle_site
        # Las coordenadas históricas pertenecen al mapa del mundo y se validan
        # contra sus dimensiones en engine_from_checkpoint.
    w = War(
        id=d["id"],
        side_a=side_a,
        side_b=side_b,
        start_month=start_month,
        name=d["name"],
        cause=d["cause"],
        end_month=end_month,
        victor=victor,
        battles=battles,
        total_dead=total_dead,
        battle_sites=[tuple(bs) for bs in battle_sites],
        cobelligerents_a=cobelligerents_a,
        cobelligerents_b=cobelligerents_b,
    )
    return w


def _serialize_beast(b: Beast) -> dict[str, Any]:
    return {
        "id": b.id,
        "name": b.name,
        "race": b.race.name,
        "x": b.x,
        "y": b.y,
        "hp": int(b.hp),
        "power": int(b.power),
        "aggression": int(b.aggression),
    }


def _deserialize_beast(d: dict[str, Any], races_by_name: dict[str, Race]) -> Beast:
    beast_id = d["id"]
    if type(beast_id) is not int or beast_id < 1:
        raise ValueError(f"ID inválido de bestia en checkpoint: {beast_id!r}")
    name = d["name"]
    if not isinstance(name, str) or not name:
        raise ValueError(f"Nombre inválido para bestia {beast_id!r}")
    race_name = d["race"]
    if not isinstance(race_name, str) or race_name not in races_by_name:
        raise ValueError(
            f"Raza inexistente en bestia {beast_id!r}: {race_name!r}"
        )
    for field in ("x", "y", "hp", "power", "aggression"):
        value = d[field]
        if type(value) is not int or value < 0:
            raise ValueError(
                f"Campo {field!r} inválido para bestia {beast_id!r}: "
                "se esperaba un entero no negativo"
            )
    if d["aggression"] > 2:
        raise ValueError(
            f"Agresividad inválida para bestia {beast_id!r}: se esperaba 0, 1 o 2"
        )
    return Beast(
        id=beast_id,
        name=name,
        race=races_by_name[race_name],
        x=d["x"],
        y=d["y"],
        hp=d["hp"],
        power=d["power"],
        aggression=d["aggression"],
    )


def _encode_params(params: dict) -> dict[str, Any]:
    """Codifica los parámetros de un evento para serialización JSON segura.

    Convierte tipos NumPy y otros valores no primitivos a sus equivalentes
    Python puros. Rechaza floats no finitos (NaN, Infinity, -Infinity).
    Lanza ValueError si encuentra un tipo que no puede
    serializarse de forma segura.

    Cada diccionario de usuario se representa de manera inequívoca mediante
    un envoltorio tipado con clave ``__checkpoint_kind__`` igual a ``"dict"``
    y una lista de pares ``[clave, valor]`` en ``items``. Esto garantiza que
    ningún diccionario de usuario pueda confundirse con un array NumPy
    codificado ni con ninguna otra estructura interna.
    """
    encoded: dict[str, Any] = {}
    for key, val in params.items():
        if isinstance(val, np.ndarray):
            encoded[str(key)] = _encode_ndarray(val)
        elif isinstance(val, np.integer):
            encoded[str(key)] = int(val)
        elif isinstance(val, np.floating):
            fval = float(val)
            if not math.isfinite(fval):
                raise ValueError(
                    f"Valor float no finito en parámetro {key!r}: {fval!r}"
                )
            encoded[str(key)] = fval
        elif isinstance(val, np.bool_):
            encoded[str(key)] = bool(val)
        elif isinstance(val, bool):
            encoded[str(key)] = val
        elif isinstance(val, int):
            encoded[str(key)] = val
        elif isinstance(val, float):
            if not math.isfinite(val):
                raise ValueError(
                    f"Valor float no finito en parámetro {key!r}: {val!r}"
                )
            encoded[str(key)] = val
        elif isinstance(val, str):
            encoded[str(key)] = val
        elif val is None:
            encoded[str(key)] = None
        elif isinstance(val, list):
            encoded[str(key)] = [_encode_params_item(v) for v in val]
        elif isinstance(val, dict):
            encoded[str(key)] = {
                "__checkpoint_kind__": "dict",
                "items": [
                    [str(sk), _encode_params_item(sv)] for sk, sv in val.items()
                ],
            }
        else:
            raise ValueError(
                f"Tipo de parámetro no serializable en evento: "
                f"{type(val).__name__} para clave {key!r}"
            )
    return encoded


def _encode_params_item(val: Any) -> Any:
    """Codifica un ítem individual dentro de una lista de parámetros."""
    if isinstance(val, np.ndarray):
        return _encode_ndarray(val)
    if isinstance(val, np.integer):
        return int(val)
    if isinstance(val, np.floating):
        fval = float(val)
        if not math.isfinite(fval):
            raise ValueError(f"Valor float no finito en ítem de lista: {fval!r}")
        return fval
    if isinstance(val, np.bool_):
        return bool(val)
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Valor float no finito en ítem de lista: {val!r}")
        return val
    if isinstance(val, str):
        return val
    if val is None:
        return None
    if isinstance(val, list):
        return [_encode_params_item(v) for v in val]
    if isinstance(val, dict):
        return {
            "__checkpoint_kind__": "dict",
            "items": [
                [str(sk), _encode_params_item(sv)] for sk, sv in val.items()
            ],
        }
    raise ValueError(f"Tipo de parámetro no serializable: {type(val).__name__}")


def _encode_params_v1(params: dict) -> dict[str, Any]:
    """Codifica parámetros en formato v1: diccionarios planos, sin envoltorio tipado.

    Se usa para checkpoints versión 1. Ningún diccionario se envuelve con
    __checkpoint_kind__; todos se recorren recursivamente como dicts planos.
    """
    encoded: dict[str, Any] = {}
    for key, val in params.items():
        if isinstance(val, np.ndarray):
            encoded[str(key)] = _encode_ndarray(val)
        elif isinstance(val, np.integer):
            encoded[str(key)] = int(val)
        elif isinstance(val, np.floating):
            fval = float(val)
            if not math.isfinite(fval):
                raise ValueError(
                    f"Valor float no finito en parámetro {key!r}: {fval!r}"
                )
            encoded[str(key)] = fval
        elif isinstance(val, np.bool_):
            encoded[str(key)] = bool(val)
        elif isinstance(val, bool):
            encoded[str(key)] = val
        elif isinstance(val, int):
            encoded[str(key)] = val
        elif isinstance(val, float):
            if not math.isfinite(val):
                raise ValueError(
                    f"Valor float no finito en parámetro {key!r}: {val!r}"
                )
            encoded[str(key)] = val
        elif isinstance(val, str):
            encoded[str(key)] = val
        elif val is None:
            encoded[str(key)] = None
        elif isinstance(val, list):
            encoded[str(key)] = [_encode_params_item_v1(v) for v in val]
        elif isinstance(val, dict):
            encoded[str(key)] = _encode_params_v1(val)
        else:
            raise ValueError(
                f"Tipo de parámetro no serializable en evento: "
                f"{type(val).__name__} para clave {key!r}"
            )
    return encoded


def _encode_params_item_v1(val: Any) -> Any:
    """Codifica un ítem individual dentro de una lista (formato v1)."""
    if isinstance(val, np.ndarray):
        return _encode_ndarray(val)
    if isinstance(val, np.integer):
        return int(val)
    if isinstance(val, np.floating):
        fval = float(val)
        if not math.isfinite(fval):
            raise ValueError(f"Valor float no finito en ítem de lista: {fval!r}")
        return fval
    if isinstance(val, np.bool_):
        return bool(val)
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Valor float no finito en ítem de lista: {val!r}")
        return val
    if isinstance(val, str):
        return val
    if val is None:
        return None
    if isinstance(val, list):
        return [_encode_params_item_v1(v) for v in val]
    if isinstance(val, dict):
        return _encode_params_v1(val)
    raise ValueError(f"Tipo de parámetro no serializable: {type(val).__name__}")


def _decode_params(params: dict | None, checkpoint_version: int = 2) -> dict:
    """Decodifica los parámetros de un evento restaurados desde JSON.

    Reconstruye arrays NumPy y preserva los tipos primitivos originales.

    El parámetro ``checkpoint_version`` determina cómo interpretar los
    diccionarios anidados:

    * v1 (checkpoints antiguos): todos los diccionarios son planos y se
      recorren recursivamente. No se interpreta ``__checkpoint_kind__`` como
      marcador interno.
    * v2 (checkpoints nuevos): los diccionarios de usuario se representan
      con un envoltorio tipado (clave ``__checkpoint_kind__`` igual a
      ``"dict"`` y lista de pares en ``items``).
    """
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise ValueError("Parámetros de evento inválidos en checkpoint")
    if checkpoint_version == 1:
        return _decode_params_v1(params)
    elif checkpoint_version == 2:
        return _decode_params_v2(params)
    else:
        raise ValueError(
            f"Versión de parámetros no soportada: {checkpoint_version}"
        )


def _decode_params_v1(params: dict | None) -> dict:
    """Decoder para checkpoints versión 1.

    Todos los diccionarios son planos; ningún marcador interno se interpreta.
    """
    if params is None:
        return {}
    decoded: dict = {}
    for key, val in params.items():
        if isinstance(val, dict) and _is_encoded_ndarray(val):
            decoded[key] = _decode_ndarray(val)
        elif isinstance(val, dict):
            decoded[key] = _decode_params_v1(val)
        elif isinstance(val, list):
            decoded[key] = [_decode_params_item_v1(v) for v in val]
        else:
            decoded[key] = val
    return decoded


def _decode_params_item_v1(val: Any) -> Any:
    """Decodifica un ítem individual (formato v1)."""
    if isinstance(val, dict) and _is_encoded_ndarray(val):
        return _decode_ndarray(val)
    if isinstance(val, dict):
        return _decode_params_v1(val)
    if isinstance(val, list):
        return [_decode_params_item_v1(v) for v in val]
    return val


def _decode_typed_dict_items(val: dict[str, Any]) -> list:
    """Valida el envoltorio v2 de un diccionario antes de reconstruirlo."""
    if set(val) != {"__checkpoint_kind__", "items"}:
        raise ValueError("Envoltorio de diccionario v2 inválido: claves inesperadas")
    items = val["items"]
    if not isinstance(items, list):
        raise ValueError("Envoltorio de diccionario v2 inválido: 'items' debe ser una lista")
    validated = []
    seen_keys = set()
    for pair in items:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
        ):
            raise ValueError(
                "Envoltorio de diccionario v2 inválido: cada elemento debe ser "
                "un par [clave_string, valor]"
            )
        if pair[0] in seen_keys:
            raise ValueError(
                "Envoltorio de diccionario v2 inválido: clave duplicada"
            )
        seen_keys.add(pair[0])
        validated.append(pair)
    return validated


def _decode_params_v2(params: dict | None) -> dict:
    """Decoder para checkpoints versión 2.

    Los diccionarios de usuario se representan con un envoltorio tipado
    (clave ``__checkpoint_kind__`` igual a ``"dict"`` y lista de pares en
    ``items``).
    """
    if params is None:
        return {}
    decoded: dict = {}
    for key, val in params.items():
        if isinstance(val, dict) and val.get("__checkpoint_kind__") == "dict":
            items = _decode_typed_dict_items(val)
            decoded[key] = {k: _decode_params_item_v2(v) for k, v in items}
        elif isinstance(val, dict) and _is_encoded_ndarray(val):
            decoded[key] = _decode_ndarray(val)
        elif isinstance(val, dict):
            decoded[key] = _decode_params_v2(val)
        elif isinstance(val, list):
            decoded[key] = [_decode_params_item_v2(v) for v in val]
        else:
            decoded[key] = val
    return decoded


def _decode_params_item_v2(val: Any) -> Any:
    """Decodifica un ítem individual (formato v2)."""
    if isinstance(val, dict) and val.get("__checkpoint_kind__") == "dict":
        items = _decode_typed_dict_items(val)
        return {k: _decode_params_item_v2(v) for k, v in items}
    if isinstance(val, dict) and _is_encoded_ndarray(val):
        return _decode_ndarray(val)
    if isinstance(val, dict):
        return _decode_params_v2(val)
    if isinstance(val, list):
        return [_decode_params_item_v2(v) for v in val]
    return val


def _validate_event_kingdom_ids(kingdom_ids: Any) -> None:
    """Reject malformed or repeated kingdom references in a chronicle event."""
    if (
        not isinstance(kingdom_ids, (list, tuple))
        or any(type(kid) is not int or kid < 0 for kid in kingdom_ids)
        or len(set(kingdom_ids)) != len(kingdom_ids)
    ):
        raise ValueError("Referencias de reino inválidas en evento de checkpoint")


def _serialize_event(e: Event, checkpoint_version: int = 2) -> dict[str, Any]:
    _validate_event_kingdom_ids(e.kingdom_ids)
    if checkpoint_version == 1:
        params_encoded = _encode_params_v1(e.params)
    elif checkpoint_version == 2:
        params_encoded = _encode_params(e.params)
    else:
        raise ValueError(
            f"Versión de parámetros no soportada: {checkpoint_version}"
        )
    return {
        "id": e.id,
        "month": e.month,
        "type": e.type.name,
        "text": e.text,
        "kingdom_ids": list(e.kingdom_ids),
        "params": params_encoded,
        "msg_key": e.msg_key,
    }


def _deserialize_event(d: dict[str, Any], checkpoint_version: int = 2) -> Event:
    if not isinstance(d, dict):
        raise ValueError("Registro de evento inválido en checkpoint")
    event_type_name = d.get("type")
    try:
        event_type = EventType[event_type_name]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"Tipo de evento inválido en checkpoint: {event_type_name!r}"
        ) from exc

    event_id = d.get("id")
    if not isinstance(event_id, int) or isinstance(event_id, bool) or event_id < 1:
        raise ValueError(f"ID de evento inválido en checkpoint: {event_id!r}")

    month = d.get("month")
    if not isinstance(month, int) or isinstance(month, bool) or month < 0:
        raise ValueError(f"Mes de evento inválido en checkpoint: {month!r}")

    kingdom_ids = d.get("kingdom_ids", [])
    _validate_event_kingdom_ids(kingdom_ids)

    text_value = d.get("text")
    if not isinstance(text_value, str):
        raise ValueError("Texto de evento inválido en checkpoint")
    msg_key = d.get("msg_key", "")
    if not isinstance(msg_key, str):
        raise ValueError("Clave de mensaje de evento inválida en checkpoint")
    params = _decode_params(d.get("params", {}), checkpoint_version)
    if not isinstance(params, dict):
        raise ValueError("Parámetros de evento inválidos en checkpoint")

    return Event(
        id=event_id,
        month=month,
        type=event_type,
        text=text_value,
        kingdom_ids=tuple(kingdom_ids),
        params=params,
        msg_key=msg_key,
    )


# ---------------------------------------------------------------------------
# API principal
# ---------------------------------------------------------------------------

def checkpoint_to_dict(engine: SimEngine, checkpoint_version: int = CHECKPOINT_VERSION) -> dict[str, Any]:
    if type(checkpoint_version) is not int or checkpoint_version not in (1, 2):
        raise ValueError(
            f"Versión de checkpoint incompatible: "
            f"esperada 1 o 2, encontrada {checkpoint_version!r}"
        )
    """Convierte un SimEngine completo a un diccionario JSON-serializable.

    Incluye todo el estado mutable necesario para reconstruir el motor
    exactamente: RNG, contadores de ID, mapas, crónica, guerras, líderes,
    héroes, bestias, notables, sitios y atributos privados de los reinos.

    El parámetro ``checkpoint_version`` determina el formato de serialización
    de los parámetros de eventos:

    * v1: diccionarios planos, sin envoltorio tipado.
    * v2: diccionarios envueltos con ``__checkpoint_kind__`` y ``items``.
    """
    # Indexar razas y gobiernos por nombre.
    # TRIBAL_GOVERNMENT es una constante de módulo que puede no estar en
    # engine.governments (se usa directamente en _found_kingdom), así que
    # la aseguramos para que el gobierno de los reinos tribales sea hallable.
    all_governments = list(engine.governments)
    if TRIBAL_GOVERNMENT.name not in {g.name for g in all_governments}:
        all_governments.append(TRIBAL_GOVERNMENT)
    races_by_name = {r.name: r for r in engine.races}
    governments_by_name = {g.name: g for g in all_governments}

    # Primera pasada: serializar reinos (sin re-enlazar aún)
    kingdom_dicts = [_serialize_kingdom(k) for k in engine.kingdoms]
    _validate_trade_route_references(kingdom_dicts)

    # Indexar líderes, héroes y notables por ID para re-enlace
    leaders_by_id: dict[int, Leader] = {}
    heroes_by_id: dict[int, Hero] = {}
    notables_by_id: dict[int, Notable] = {}

    def register_figure(index, figure, kingdom, serializer, figure_name):
        record = serializer(figure)
        if record["kingdom_id"] != kingdom.id:
            raise ValueError(
                f"El {figure_name} {figure.id!r} no pertenece al reino {kingdom.id!r}"
            )
        if figure.id in index:
            raise ValueError(
                f"ID duplicado de {figure_name} en checkpoint: {figure.id!r}"
            )
        index[figure.id] = record

    for k in engine.kingdoms:
        if k.leader is not None:
            register_figure(leaders_by_id, k.leader, k, _serialize_leader, "líder")
        if k.hero is not None:
            register_figure(heroes_by_id, k.hero, k, _serialize_hero, "héroe")
        for n in k.notables:
            register_figure(notables_by_id, n, k, _serialize_notable, "notable")

    # Serializar guerras (por ID de reino)
    war_dicts = [_serialize_war(w) for w in engine.wars]
    _validate_war_outcomes(war_dicts)
    _validate_war_participation(kingdom_dicts, war_dicts)

    # Serializar bestias
    beast_dicts = [_serialize_beast(b) for b in engine.beasts]

    # Serializar relaciones
    relations_encoded = {}
    for (a_id, b_id), rel in engine.relations.items():
        relations_encoded[f"{a_id}|{b_id}"] = rel.name
    _validate_war_relations(relations_encoded, war_dicts)

    # Serializar crónica
    event_dicts = [_serialize_event(e, checkpoint_version) for e in engine.chronicle.events]
    by_kingdom = {}
    for kid, ev_list in engine.chronicle._by_kingdom.items():
        by_kingdom[str(kid)] = [e.id for e in ev_list]

    # Los contadores de entidades deben conservar enteros positivos exactos.
    # No se convierten valores: hacerlo ocultaría corrupción del estado en memoria.
    for counter_name, counter_value, records, entity_name in (
        ("_next_war_id", engine._next_war_id, war_dicts, "guerra"),
        ("_next_leader_id", engine._next_leader_id, list(leaders_by_id.values()), "líder"),
        ("_next_hero_id", engine._next_hero_id, list(heroes_by_id.values()), "héroe"),
        ("_next_beast_id", engine._next_beast_id, beast_dicts, "bestia"),
        ("_next_notable_id", engine._next_notable_id, list(notables_by_id.values()), "notable"),
    ):
        if type(counter_value) is not int or counter_value < 1:
            raise ValueError(
                f"Contador {counter_name!r} inválido al serializar checkpoint: "
                "se esperaba un entero positivo"
            )
        max_id = max((record["id"] for record in records), default=0)
        if counter_value <= max_id:
            raise ValueError(
                f"Contador {counter_name!r} inconsistente al serializar checkpoint: "
                f"debe superar el ID máximo de {entity_name} ({max_id})"
            )

    # Validar el memorial de reinos caídos con las mismas reglas que el restaurador.
    fallen_records = engine.fallen
    if not isinstance(fallen_records, list):
        raise ValueError("Lista de reinos caídos inválida al serializar checkpoint")
    for item in fallen_records:
        if not isinstance(item, dict):
            raise ValueError("Registro de reino caído inválido al serializar checkpoint")
        if not {"name", "race", "color", "month", "at_war"}.issubset(item):
            raise ValueError("Registro de reino caído incompleto al serializar checkpoint")
        if not isinstance(item["name"], str) or not isinstance(item["race"], str):
            raise ValueError("Nombre o raza inválidos en registro de reino caído")
        color = item["color"]
        if (
            not isinstance(color, (list, tuple))
            or len(color) != 3
            or any(type(channel) is not int or not 0 <= channel <= 255 for channel in color)
        ):
            raise ValueError("Color inválido en registro de reino caído")
        if type(item["month"]) is not int or item["month"] < 0:
            raise ValueError("Mes inválido en registro de reino caído")
        if type(item["at_war"]) is not bool:
            raise ValueError("Estado de guerra inválido en registro de reino caído")

    # El contador de colores también forma parte del estado persistente.
    # Cero es válido para un motor recién creado; bool no es un entero válido.
    color_counter = getattr(engine, "_color_counter", None)
    if type(color_counter) is not int or color_counter < 0:
        raise ValueError(
            "Contador de colores inválido al serializar checkpoint: "
            "se esperaba un entero no negativo"
        )

    # Siguiente ID de evento del contador de instancia de Chronicle
    next_event_id = getattr(engine.chronicle, "_next_event_id", 1)
    if type(next_event_id) is not int or next_event_id < 1:
        raise ValueError("Contador de eventos inválido al serializar checkpoint")
    # Defensa: si por algún motivo el contador está por debajo del máximo ID
    # existente, adelantarlo para evitar colisiones.
    max_event_id = max((e.id for e in engine.chronicle.events), default=0)
    if next_event_id <= max_event_id:
        next_event_id = max_event_id + 1

    return {
        "_checkpoint_version": checkpoint_version,
        "_checkpoint_type": "simengine",
        "month": engine.month,
        "seed": engine.world.config.seed,
        "world_config": _serialize_world_config(engine.world.config),
        "world_maps": {
            name: _encode_ndarray(getattr(engine.world, name))
            for name in ("height", "temperature", "precipitation", "drainage", "biome", "prosperity", "rivers")
        },
        "rng_state": _encode_rng_state(engine.rng),
        "races": [_serialize_race(r) for r in engine.races],
        "governments": [_serialize_government(g) for g in all_governments],
        "kingdoms": kingdom_dicts,
        "leaders": list(leaders_by_id.values()),
        "heroes": list(heroes_by_id.values()),
        "notables": list(notables_by_id.values()),
        "wars": war_dicts,
        "beasts": beast_dicts,
        "relations": relations_encoded,
        "chronicle": {
            "_next_event_id": next_event_id,
            "events": event_dicts,
            "_by_kingdom": by_kingdom,
        },
        "fallen": list(fallen_records),
        "_next_war_id": engine._next_war_id,
        "_next_leader_id": engine._next_leader_id,
        "_next_hero_id": engine._next_hero_id,
        "_next_beast_id": engine._next_beast_id,
        "_next_notable_id": engine._next_notable_id,
        "_milestones": sorted(engine._milestones),
        "_world_techs": sorted(engine._world_techs),
        "_color_counter": engine._color_counter,
        "_occupancy": _encode_ndarray(engine._occupancy),
        "_battle_heat": _encode_ndarray(engine._battle_heat),
    }



def _index_unique_by_id(records, deserialize, entity_name: str):
    """Reconstruye un índice por ID y rechaza IDs inválidos o duplicados."""
    indexed = {}
    for record in records:
        entity = deserialize(record)
        if type(entity.id) is not int or entity.id < 1:
            raise ValueError(
                f"ID inválido de {entity_name} en checkpoint: {entity.id!r}"
            )
        if entity.id in indexed:
            raise ValueError(
                f"ID duplicado de {entity_name} en checkpoint: {entity.id!r}"
            )
        indexed[entity.id] = entity
    return indexed


def _kingdom_index_by_id(kingdoms: list[Kingdom]) -> dict[int, Kingdom]:
    """Indexa reinos sin permitir que IDs repetidos redirijan referencias."""
    indexed = {}
    for kingdom in kingdoms:
        if kingdom.id in indexed:
            raise ValueError(
                f"ID duplicado de reino en checkpoint: {kingdom.id!r}"
            )
        indexed[kingdom.id] = kingdom
    return indexed


def _validate_war_relations(
    relation_records: dict[str, str],
    war_records: list[dict[str, Any]],
) -> None:
    """Ensure persisted WAR diplomacy links are backed by an active conflict."""
    active_opposing_pairs: set[tuple[int, int]] = set()
    required_war_pairs: set[tuple[int, int]] = set()
    for war in war_records:
        if war.get("end_month") is not None:
            continue
        side_a = [war["side_a_id"], *war.get("cobelligerents_a", [])]
        side_b = [war["side_b_id"], *war.get("cobelligerents_b", [])]
        for first_id in side_a:
            for second_id in side_b:
                active_opposing_pairs.add(
                    (min(first_id, second_id), max(first_id, second_id))
                )
        # The engine records direct diplomatic WAR links for each primary
        # opponent and for each co-belligerent against the opposing primary.
        required_war_pairs.add(
            (min(war["side_a_id"], war["side_b_id"]),
             max(war["side_a_id"], war["side_b_id"]))
        )
        for kingdom_id in war.get("cobelligerents_a", []):
            enemy_id = war["side_b_id"]
            required_war_pairs.add((min(kingdom_id, enemy_id), max(kingdom_id, enemy_id)))
        for kingdom_id in war.get("cobelligerents_b", []):
            enemy_id = war["side_a_id"]
            required_war_pairs.add((min(kingdom_id, enemy_id), max(kingdom_id, enemy_id)))

    persisted_war_pairs: set[tuple[int, int]] = set()
    for key, relation_name in relation_records.items():
        if relation_name != "WAR":
            continue
        first_id, second_id = (int(part) for part in key.split("|"))
        pair = (first_id, second_id)
        if pair not in active_opposing_pairs:
            raise ValueError(
                f"La relación diplomática {key!r} indica guerra sin un conflicto activo"
            )
        persisted_war_pairs.add(pair)

    missing_war_pairs = required_war_pairs - persisted_war_pairs
    if missing_war_pairs:
        first_id, second_id = min(missing_war_pairs)
        raise ValueError(
            f"Falta la relación diplomática de guerra para el conflicto activo "
            f"{first_id!r}<->{second_id!r}"
        )

def _validate_war_outcomes(war_records: list[dict[str, Any]]) -> None:
    """Reject a winner recorded before the corresponding war has ended."""
    for war in war_records:
        if war.get("victor_id") is not None and war.get("end_month") is None:
            raise ValueError(
                f"La guerra {war.get('id')!r} tiene un vencedor pero sigue activa"
            )


def _validate_war_participation(
    kingdom_records: list[dict[str, Any]],
    war_records: list[dict[str, Any]],
) -> None:
    """Ensure kingdom war flags match participation in active wars."""
    active_participants: set[int] = set()
    for war in war_records:
        if war.get("end_month") is not None:
            continue
        active_participants.add(war["side_a_id"])
        active_participants.add(war["side_b_id"])
        active_participants.update(war.get("cobelligerents_a", []))
        active_participants.update(war.get("cobelligerents_b", []))

    for kingdom in kingdom_records:
        kingdom_id = kingdom["id"]
        if kingdom["at_war"] is not (kingdom_id in active_participants):
            raise ValueError(
                f"Estado de guerra inconsistente para el reino {kingdom_id!r}: "
                "no coincide con su participación en guerras activas"
            )


def _validate_trade_route_references(kingdom_records: list[dict[str, Any]]) -> None:
    """Reject trade routes that point to missing kingdoms or back to self."""
    kingdom_ids = {record["id"] for record in kingdom_records}
    for record in kingdom_records:
        kingdom_id = record["id"]
        routes = record.get("trade_routes", [])
        if not isinstance(routes, list):
            raise ValueError(
                f"Rutas comerciales inválidas para el reino {kingdom_id!r}"
            )
        for partner_id in routes:
            if type(partner_id) is not int or partner_id < 0:
                raise ValueError(
                    f"Referencia comercial inválida para el reino {kingdom_id!r}: "
                    f"{partner_id!r}"
                )
            if partner_id == kingdom_id:
                raise ValueError(
                    f"El reino {kingdom_id!r} no puede tener una ruta comercial consigo mismo"
                )
            if partner_id not in kingdom_ids:
                raise ValueError(
                    f"La ruta comercial del reino {kingdom_id!r} referencia "
                    f"un reino inexistente: {partner_id!r}"
                )

        kindred = record.get("trader_kindred", {})
        if not isinstance(kindred, dict):
            raise ValueError(
                f"Antigüedad de rutas comerciales inválida para el reino {kingdom_id!r}"
            )
        for raw_partner_id, months in kindred.items():
            if not isinstance(raw_partner_id, str):
                raise ValueError(
                    f"Referencia de antigüedad comercial inválida para el reino {kingdom_id!r}"
                )
            try:
                partner_id = int(raw_partner_id)
            except ValueError as exc:
                raise ValueError(
                    f"Referencia de antigüedad comercial inválida para el reino {kingdom_id!r}: "
                    f"{raw_partner_id!r}"
                ) from exc
            if str(partner_id) != raw_partner_id or partner_id < 0:
                raise ValueError(
                    f"Referencia de antigüedad comercial inválida para el reino {kingdom_id!r}: "
                    f"{raw_partner_id!r}"
                )
            if partner_id == kingdom_id or partner_id not in kingdom_ids:
                raise ValueError(
                    f"La antigüedad comercial del reino {kingdom_id!r} referencia "
                    f"un reino inválido: {partner_id!r}"
                )
            if partner_id not in routes:
                raise ValueError(
                    f"La antigüedad comercial del reino {kingdom_id!r} "
                    f"no corresponde a una ruta activa: {partner_id!r}"
                )
            if type(months) is not int or months < 0:
                raise ValueError(
                    f"Antigüedad comercial inválida para la ruta "
                    f"{kingdom_id!r}->{partner_id!r}: {months!r}"
                )

    # Las rutas se crean, actualizan y eliminan en ambos extremos del vínculo.
    records_by_id = {record["id"]: record for record in kingdom_records}
    for record in kingdom_records:
        kingdom_id = record["id"]
        kindred = record.get("trader_kindred", {})
        for partner_id in record.get("trade_routes", []):
            partner = records_by_id[partner_id]
            partner_routes = partner.get("trade_routes", [])
            if kingdom_id not in partner_routes:
                raise ValueError(
                    f"La ruta comercial {kingdom_id!r}->{partner_id!r} "
                    "no tiene una referencia recíproca"
                )
            partner_kindred = partner.get("trader_kindred", {})
            raw_partner_id = str(partner_id)
            raw_kingdom_id = str(kingdom_id)
            if raw_partner_id not in kindred or raw_kingdom_id not in partner_kindred:
                raise ValueError(
                    f"Falta la antigüedad comercial recíproca para la ruta "
                    f"{kingdom_id!r}<->{partner_id!r}"
                )
            if kindred[raw_partner_id] != partner_kindred[raw_kingdom_id]:
                raise ValueError(
                    f"La antigüedad comercial no coincide para la ruta "
                    f"{kingdom_id!r}<->{partner_id!r}"
                )


def engine_from_checkpoint(state: dict[str, Any]) -> SimEngine:
    """Reconstruye un SimEngine desde un diccionario de checkpoint.

    Valida la versión y lanza ValueError si el formato es incompatible o
    el checkpoint está corrupto. No se confía ciegamente en el contenido.
    """
    if not isinstance(state, dict):
        raise ValueError("Checkpoint inválido: se esperaba un objeto/diccionario")

    # --- Validación de versión y tipo ---
    checkpoint_version = state.get("_checkpoint_version")
    if type(checkpoint_version) is not int or checkpoint_version not in (1, 2):
        raise ValueError(
            f"Versión de checkpoint incompatible: "
            f"esperada 1 o 2, encontrada {checkpoint_version!r}"
        )
    if state.get("_checkpoint_type") != "simengine":
        raise ValueError(
            f"Tipo de checkpoint inválido: "
            f"{state.get('_checkpoint_type')!r}"
        )
    checkpoint_month = state.get("month")
    if type(checkpoint_month) is not int or checkpoint_month < 0:
        raise ValueError("Mes del checkpoint inválido: se esperaba un entero no negativo")

    # --- Reconstruir mundo base ---
    world_config = _deserialize_world_config(state["world_config"])
    checkpoint_seed = state.get("seed")
    if type(checkpoint_seed) is not int or checkpoint_seed < 0:
        raise ValueError("Semilla del checkpoint inválida: se esperaba un entero no negativo")
    if checkpoint_seed != world_config.seed:
        raise ValueError("Semilla del checkpoint inconsistente con world_config.seed")
    expected_shape = (world_config.height, world_config.width)
    required_world_maps = (
        "height", "temperature", "precipitation", "drainage",
        "biome", "prosperity", "rivers",
    )
    world_maps_encoded = state["world_maps"]
    if not isinstance(world_maps_encoded, dict):
        raise ValueError("Mapas de mundo inválidos en checkpoint: se esperaba un objeto/diccionario")
    missing_maps = [name for name in required_world_maps if name not in world_maps_encoded]
    if missing_maps:
        raise ValueError(
            f"Mapas de mundo ausentes en checkpoint: {', '.join(missing_maps)}"
        )
    world_maps = {
        name: _decode_ndarray(world_maps_encoded[name])
        for name in required_world_maps
    }
    for name, array in world_maps.items():
        if array.shape != expected_shape:
            raise ValueError(
                f"Forma inválida para mapa {name!r}: "
                f"esperada {expected_shape}, encontrada {array.shape}"
            )

    # Los mapas ambientales se generan como valores reales normalizados.
    normalized_maps = (
        "height", "temperature", "precipitation", "drainage", "prosperity",
    )
    for name in normalized_maps:
        array = world_maps[name]
        if array.dtype.kind != "f" or not np.isfinite(array).all():
            raise ValueError(
                f"Valores inválidos para mapa {name!r}: "
                "se esperaba un array flotante finito"
            )
        if ((array < 0.0) | (array > 1.0)).any():
            raise ValueError(
                f"Valores fuera de rango para mapa {name!r}: se esperaba [0, 1]"
            )

    from worldsim.worldgen.biomes import Biome

    biome_map = world_maps["biome"]
    valid_biomes = {int(biome) for biome in Biome}
    if biome_map.dtype.kind not in "iu" or not np.isin(
        biome_map, tuple(valid_biomes)
    ).all():
        raise ValueError("Valores inválidos para mapa 'biome': ID de bioma desconocido")

    if world_maps["rivers"].dtype.kind != "b":
        raise ValueError("Tipo inválido para mapa 'rivers': se esperaba booleano")

    world = World(
        config=world_config,
        height=world_maps["height"],
        temperature=world_maps["temperature"],
        precipitation=world_maps["precipitation"],
        drainage=world_maps["drainage"],
        biome=world_maps["biome"],
        prosperity=world_maps["prosperity"],
        rivers=world_maps["rivers"],
    )

    # --- Reconstruir razas y gobiernos ---
    encoded_races = state["races"]
    if not isinstance(encoded_races, list):
        raise ValueError("Lista de razas inválida en checkpoint")
    encoded_governments = state["governments"]
    if not isinstance(encoded_governments, list):
        raise ValueError("Lista de gobiernos inválida en checkpoint")
    if any(not isinstance(item, dict) for item in encoded_races):
        raise ValueError("Registro de raza inválido en checkpoint")
    if any(not isinstance(item, dict) for item in encoded_governments):
        raise ValueError("Registro de gobierno inválido en checkpoint")
    race_names = [item.get("name") for item in encoded_races]
    if any(not isinstance(name, str) or not name for name in race_names):
        raise ValueError("Nombre de raza inválido en checkpoint")
    if len(race_names) != len(set(race_names)):
        raise ValueError("Nombres de raza duplicados en checkpoint")
    government_names = [item.get("name") for item in encoded_governments]
    if any(not isinstance(name, str) or not name for name in government_names):
        raise ValueError("Nombre de gobierno inválido en checkpoint")
    if len(government_names) != len(set(government_names)):
        raise ValueError("Nombres de gobierno duplicados en checkpoint")
    races = [_deserialize_race(d) for d in encoded_races]
    governments = [_deserialize_government(d) for d in encoded_governments]
    # Asegurar TRIBAL_GOVERNMENT (puede no estar serializada si no fue
    # parte de engine.governments original, pero los reinos la usan)
    if not any(g.name == "Tribal" for g in governments):
        governments.append(TRIBAL_GOVERNMENT)
    races_by_name = {r.name: r for r in races}
    governments_by_name = {g.name: g for g in governments}

    # --- Crear el motor sin ejecutar _spawn_kingdoms ni _spawn_beasts ---
    # Usamos __new__ para evitar __init__ y luego asignamos todo manualmente.
    engine = SimEngine.__new__(SimEngine)
    engine.world = world
    engine.races = races
    engine.governments = governments
    engine.rng = _decode_rng_state(state["rng_state"])
    engine.namegen = None  # se recreará abajo con el RNG restaurado
    engine.month = checkpoint_month
    engine.chronicle = Chronicle()
    engine.kingdoms = []
    engine.wars = []
    engine.beasts = []
    engine.relations = {}
    engine._occupancy = _decode_ndarray(state["_occupancy"])
    engine._battle_heat = _decode_ndarray(state["_battle_heat"])
    for name, array in (
        ("_occupancy", engine._occupancy),
        ("_battle_heat", engine._battle_heat),
    ):
        if array.shape != expected_shape:
            raise ValueError(
                f"Forma inválida para mapa interno {name!r}: "
                f"esperada {expected_shape}, encontrada {array.shape}"
            )
    if engine._occupancy.dtype.kind != "i" or (engine._occupancy < 0).any():
        raise ValueError(
            "Valores inválidos para mapa interno '_occupancy': "
            "se esperaban enteros con signo no negativos"
        )
    if (
        engine._battle_heat.dtype.kind != "f"
        or not np.isfinite(engine._battle_heat).all()
        or (engine._battle_heat < 0.0).any()
    ):
        raise ValueError(
            "Valores inválidos para mapa interno '_battle_heat': "
            "se esperaban flotantes finitos no negativos"
        )
    # Los siguientes IDs deben ser enteros positivos exactos; bool es subtipo de int.
    for counter_name in (
        "_next_war_id",
        "_next_leader_id",
        "_next_hero_id",
        "_next_beast_id",
        "_next_notable_id",
    ):
        counter_value = state.get(counter_name)
        if type(counter_value) is not int or counter_value < 1:
            raise ValueError(
                f"Contador {counter_name!r} inválido en checkpoint: "
                "se esperaba un entero positivo"
            )
        setattr(engine, counter_name, counter_value)
    encoded_milestones = state.get("_milestones", [])
    if not isinstance(encoded_milestones, list):
        raise ValueError("Lista de hitos inválida en checkpoint")
    if any(not isinstance(item, str) for item in encoded_milestones):
        raise ValueError("Hito inválido en checkpoint")
    encoded_world_techs = state.get("_world_techs", [])
    if not isinstance(encoded_world_techs, list):
        raise ValueError("Lista de tecnologías mundiales inválida en checkpoint")
    if any(not isinstance(item, str) for item in encoded_world_techs):
        raise ValueError("Tecnología mundial inválida en checkpoint")
    engine._milestones = set(encoded_milestones)
    engine._world_techs = set(encoded_world_techs)
    encoded_fallen = state.get("fallen", [])
    if not isinstance(encoded_fallen, list):
        raise ValueError("Lista de reinos caídos inválida en checkpoint")
    for item in encoded_fallen:
        if not isinstance(item, dict):
            raise ValueError("Registro de reino caído inválido en checkpoint")
        if not {"name", "race", "color", "month", "at_war"}.issubset(item):
            raise ValueError("Registro de reino caído incompleto en checkpoint")
        if not isinstance(item["name"], str) or not isinstance(item["race"], str):
            raise ValueError("Nombre o raza inválidos en registro de reino caído")
        color = item["color"]
        if (
            not isinstance(color, (list, tuple))
            or len(color) != 3
            or any(type(channel) is not int or not 0 <= channel <= 255 for channel in color)
        ):
            raise ValueError("Color inválido en registro de reino caído")
        if type(item["month"]) is not int or item["month"] < 0:
            raise ValueError("Mes inválido en registro de reino caído")
        if type(item["at_war"]) is not bool:
            raise ValueError("Estado de guerra inválido en registro de reino caído")
    engine.fallen = list(encoded_fallen)
    color_counter = state.get("_color_counter", 0)
    if type(color_counter) is not int or color_counter < 0:
        raise ValueError("Contador de colores inválido en checkpoint")
    engine._color_counter = color_counter

    # Recrear NameGenerator con el RNG restaurado
    from worldsim.data.namegen import NameGenerator
    engine.namegen = NameGenerator(engine.rng)

    # --- Reconstruir líderes, héroes y notables (primero, para re-enlace) ---
    encoded_leaders = state.get("leaders", [])
    encoded_heroes = state.get("heroes", [])
    encoded_notables = state.get("notables", [])
    if not isinstance(encoded_leaders, list):
        raise ValueError("Lista de líderes inválida en checkpoint")
    if not isinstance(encoded_heroes, list):
        raise ValueError("Lista de héroes inválida en checkpoint")
    if not isinstance(encoded_notables, list):
        raise ValueError("Lista de notables inválida en checkpoint")
    leaders_by_id = _index_unique_by_id(
        encoded_leaders, _deserialize_leader, "líder"
    )
    heroes_by_id = _index_unique_by_id(
        encoded_heroes, _deserialize_hero, "héroe"
    )
    notables_by_id = _index_unique_by_id(
        encoded_notables, _deserialize_notable, "notable"
    )

    # --- Reconstruir reinos ---
    encoded_kingdoms = state.get("kingdoms", [])
    if not isinstance(encoded_kingdoms, list):
        raise ValueError("Lista de reinos inválida en checkpoint")
    if any(not isinstance(item, dict) for item in encoded_kingdoms):
        raise ValueError("Registro de reino inválido en checkpoint")
    for d in encoded_kingdoms:
        k = _deserialize_kingdom(
            d, races_by_name, governments_by_name,
            leaders_by_id, heroes_by_id, notables_by_id,
        )
        engine.kingdoms.append(k)

    # Cada sitio activo debe corresponder a una única celda ocupada por su reino.
    # A la inversa, no puede haber celdas ocupadas sin un sitio que las reclame.
    site_coordinates = set()
    for kingdom in engine.kingdoms:
        if type(kingdom.id) is not int or kingdom.id < 0:
            raise ValueError(
                f"ID inválido de reino para mapa de ocupación: {kingdom.id!r}"
            )
        for site in kingdom.sites:
            if type(site.x) is not int or type(site.y) is not int:
                raise ValueError(
                    f"Coordenadas inválidas para sitio {site.name!r}: "
                    "se esperaban enteros"
                )
            if not (0 <= site.x < world_config.width and 0 <= site.y < world_config.height):
                raise ValueError(
                    f"Coordenadas fuera del mapa para sitio {site.name!r}: "
                    f"({site.x}, {site.y})"
                )
            coordinate = (site.x, site.y)
            if coordinate in site_coordinates:
                raise ValueError(
                    f"Sitios duplicados en mapa de ocupación: {coordinate!r}"
                )
            site_coordinates.add(coordinate)
            if int(engine._occupancy[site.y, site.x]) != kingdom.id + 1:
                raise ValueError(
                    f"Mapa de ocupación inconsistente para sitio {site.name!r} "
                    f"del reino {kingdom.id!r}"
                )
    if int(np.count_nonzero(engine._occupancy)) != len(site_coordinates):
        raise ValueError(
            "Mapa de ocupación inconsistente: contiene celdas sin un sitio asociado"
        )

    # --- Reconstruir guerras (después de los reinos) ---
    kingdoms_by_id = _kingdom_index_by_id(engine.kingdoms)
    # Las figuras serializadas son entidades activas vinculadas a un reino.
    # A diferencia de los eventos históricos, no deben sobrevivir huérfanas.
    for entity_name, entities in (
        ("líder", leaders_by_id),
        ("héroe", heroes_by_id),
        ("notable", notables_by_id),
    ):
        for entity in entities.values():
            if entity.kingdom_id not in kingdoms_by_id:
                raise ValueError(
                    f"El {entity_name} {entity.id!r} referencia un reino inexistente: "
                    f"{entity.kingdom_id!r}"
                )

    # Toda figura activa serializada debe estar enlazada desde su reino.
    # Evita conservar registros válidos por ID pero desconectados del estado.
    referenced_leaders = {
        kingdom.leader.id for kingdom in engine.kingdoms
        if kingdom.leader is not None
    }
    referenced_heroes = {
        kingdom.hero.id for kingdom in engine.kingdoms
        if kingdom.hero is not None
    }
    referenced_notables = {
        notable.id for kingdom in engine.kingdoms for notable in kingdom.notables
    }
    for entity_name, entities, referenced_ids in (
        ("líder", leaders_by_id, referenced_leaders),
        ("héroe", heroes_by_id, referenced_heroes),
        ("notable", notables_by_id, referenced_notables),
    ):
        unlinked_ids = set(entities) - referenced_ids
        if unlinked_ids:
            entity_id = min(unlinked_ids)
            raise ValueError(
                f"El {entity_name} {entity_id!r} no está asociado a un reino"
            )

    _validate_trade_route_references(encoded_kingdoms)
    encoded_wars = state.get("wars", [])
    if not isinstance(encoded_wars, list):
        raise ValueError("Lista de guerras inválida en checkpoint")
    if any(not isinstance(item, dict) for item in encoded_wars):
        raise ValueError("Registro de guerra inválido en checkpoint")
    seen_war_ids = set()
    for d in encoded_wars:
        war_id = d["id"]
        if type(war_id) is not int or war_id < 1:
            raise ValueError(f"ID inválido de guerra en checkpoint: {war_id!r}")
        if war_id in seen_war_ids:
            raise ValueError(f"ID duplicado de guerra en checkpoint: {war_id!r}")
        seen_war_ids.add(war_id)
        w = _deserialize_war(d, kingdoms_by_id)
        if w.start_month > checkpoint_month or (
            w.end_month is not None and w.end_month > checkpoint_month
        ):
            raise ValueError(
                f"La guerra {w.id!r} contiene meses posteriores al checkpoint "
                f"({checkpoint_month})"
            )
        for x, y in w.battle_sites:
            if not (0 <= x < world_config.width and 0 <= y < world_config.height):
                raise ValueError(
                    f"Coordenadas fuera del mapa en sitio de batalla de la guerra {w.id!r}: "
                    f"({x}, {y})"
                )
        engine.wars.append(w)

    _validate_war_outcomes(encoded_wars)
    _validate_war_participation(encoded_kingdoms, encoded_wars)

    # --- Reconstruir bestias ---
    encoded_beasts = state.get("beasts", [])
    if not isinstance(encoded_beasts, list):
        raise ValueError("Lista de bestias inválida en checkpoint")
    if any(not isinstance(item, dict) for item in encoded_beasts):
        raise ValueError("Registro de bestia inválido en checkpoint")
    beasts_by_id = _index_unique_by_id(
        encoded_beasts,
        lambda d: _deserialize_beast(d, races_by_name),
        "bestia",
    )
    engine.beasts = list(beasts_by_id.values())
    for beast in engine.beasts:
        if not (0 <= beast.x < world_config.width and 0 <= beast.y < world_config.height):
            raise ValueError(
                f"Coordenadas fuera del mapa para bestia {beast.id!r}: "
                f"({beast.x}, {beast.y})"
            )

    # Los contadores deben ser enteros positivos y apuntar después del mayor
    # ID aún presente. No se exige continuidad: algunos objetos históricos
    # (líderes/héroes) dejan de estar activos y ya no aparecen en el checkpoint.
    for counter_name, counter_value, records, entity_name in (
        ("_next_war_id", engine._next_war_id, engine.wars, "guerra"),
        ("_next_leader_id", engine._next_leader_id, leaders_by_id.values(), "líder"),
        ("_next_hero_id", engine._next_hero_id, heroes_by_id.values(), "héroe"),
        ("_next_beast_id", engine._next_beast_id, engine.beasts, "bestia"),
        ("_next_notable_id", engine._next_notable_id, notables_by_id.values(), "notable"),
    ):
        if type(counter_value) is not int or counter_value < 1:
            raise ValueError(
                f"Contador {counter_name} inválido: se esperaba un entero positivo"
            )
        max_id = max((record.id for record in records), default=0)
        if counter_value <= max_id:
            raise ValueError(
                f"Contador {counter_name} inconsistente: debe superar el ID máximo "
                f"de {entity_name} ({max_id})"
            )

    # --- Reconstruir relaciones ---
    encoded_relations = state.get("relations", {})
    if not isinstance(encoded_relations, dict):
        raise ValueError("Mapa de relaciones diplomáticas inválido en checkpoint")
    for key, rel_name in encoded_relations.items():
        try:
            a_str, b_str = key.split("|")
            a_id, b_id = int(a_str), int(b_str)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(f"Clave de relación diplomática inválida: {key!r}") from exc
        if a_id == b_id:
            raise ValueError(
                f"La relación diplomática no puede conectar el reino {a_id!r} consigo mismo"
            )
        if key != f"{min(a_id, b_id)}|{max(a_id, b_id)}":
            raise ValueError(f"Clave de relación diplomática no canónica: {key!r}")
        if a_id not in kingdoms_by_id or b_id not in kingdoms_by_id:
            raise ValueError(
                f"La relación diplomática {key!r} referencia un reino inexistente"
            )
        try:
            relation = Relation[rel_name]
        except (KeyError, TypeError) as exc:
            raise ValueError(
                f"Tipo de relación diplomática inválido para {key!r}: {rel_name!r}"
            ) from exc
        engine.relations[(a_id, b_id)] = relation
    _validate_war_relations(encoded_relations, encoded_wars)

    # --- Reconstruir crónica ---
    chronicle_state = state.get("chronicle", {})
    if not isinstance(chronicle_state, dict):
        raise ValueError("Crónica inválida en checkpoint")
    encoded_events = chronicle_state.get("events", [])
    if not isinstance(encoded_events, list):
        raise ValueError("Lista de eventos inválida en checkpoint")
    seen_event_ids = set()
    previous_event_id = 0
    for d in encoded_events:
        e = _deserialize_event(d, checkpoint_version)
        if e.month > checkpoint_month:
            raise ValueError(
                f"El evento {e.id!r} tiene un mes posterior al checkpoint "
                f"({checkpoint_month})"
            )
        if e.id in seen_event_ids:
            raise ValueError(f"ID duplicado de evento en checkpoint: {e.id!r}")
        if e.id <= previous_event_id:
            raise ValueError("IDs de eventos fuera de orden en checkpoint")
        seen_event_ids.add(e.id)
        previous_event_id = e.id
        engine.chronicle.events.append(e)
        # Los eventos históricos pueden referirse a reinos ya caídos o
        # absorbidos; no exigir que sus IDs sigan en engine.kingdoms.
        for kid in e.kingdom_ids:
            engine.chronicle._by_kingdom.setdefault(kid, []).append(e)

    # Restaurar el contador de instancia de Chronicle (NO tocar el global
    # _EVENT_ID de módulo, para no afectar a otros motores en el proceso).
    # Recuperación segura para checkpoints antiguos que pueden no tener
    # _next_event_id:
    #   - Si existe y es un entero válido (> max id existente), conservarlo.
    #   - Si no existe, es booleano, float, string, o es inconsistente
    #     (<= max id existente), calcular max(event.id) + 1.
    max_event_id = max((e.id for e in engine.chronicle.events), default=0)
    saved_next_id = chronicle_state.get("_next_event_id")
    if (
        saved_next_id is not None
        and isinstance(saved_next_id, int)
        and not isinstance(saved_next_id, bool)
        and saved_next_id > max_event_id
    ):
        engine.chronicle._next_event_id = saved_next_id
    else:
        engine.chronicle._next_event_id = max_event_id + 1

    # Invalidar cachés derivadas (se recomputan bajo demanda)
    engine._terr_cache = None
    engine._terr_cache_month = -1
    engine._inf_cache = None
    engine._inf_cache_month = -1
    engine._inf_cache_sig = None

    return engine


def checkpoint_to_json(engine: SimEngine) -> str:
    """Serializa un SimEngine a una cadena JSON.

    Usa ``allow_nan=False`` para impedir que valores no finitos
    (NaN, Infinity, -Infinity) aparezcan en el checkpoint serializado.
    """
    return json.dumps(
        checkpoint_to_dict(engine), ensure_ascii=False, indent=2, allow_nan=False
    )


def engine_from_json(json_str: str) -> SimEngine:
    """Reconstruye un SimEngine desde una cadena JSON."""
    state = json.loads(json_str)
    return engine_from_checkpoint(state)
