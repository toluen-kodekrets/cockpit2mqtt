"""The SDK field catalog (``data/fields.toml``) as data for the bridge.

``fields.toml`` comes from the Star Citizen SDK (``crates/sc-field-catalog``) and is the
registry that CIG's own tools (Telemetry Viewer, StarDeck) use: every telemetry value,
its label, and which game action mirrors it. The bridge uses it to create a switch for
every toggle that the hand-written entities do not cover yet.
"""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

CATALOG_PATH = Path(__file__).with_name("data") / "fields.toml"

# Catalog toggles that already have a hand-written switch (catalog id -> switch key).
COVERED = {
    "gear": "landing_gear",
    "vtol": "vtol",
    "ifcs_coupled": "decoupled",
    "ifcs_g_safe": "gsafe",
    "lights": "lights",
    "doors_open": "doors",
    "doors_lock": "door_locks",
    "pwr_engines": "thrusters_power",
    "pwr_weapons": "weapons_power",
    "pwr_shields": "shields_power",
    "pwr_all": "power",
}

ICONS = {
    "ifcs_esp": "mdi:target-account",
    "ifcs_gravity_comp": "mdi:arrow-collapse-down",
    "ifcs_cruise": "mdi:speedometer-medium",
    "ifcs_speed_limiter": "mdi:speedometer-slow",
    "ifcs_prox_assist": "mdi:radar",
    "ifcs_stability": "mdi:scale-balance",
    "ifcs_core": "mdi:chip",
    "ifcs_wind_comp": "mdi:weather-windy",
    "ifcs_command_behaviour": "mdi:steering",
    "light_amp": "mdi:weather-night",
    "wpn_gimbal": "mdi:crosshairs-gps",
    "wpn_stagger": "mdi:dots-horizontal",
    "wpn_prec_lines": "mdi:vector-line",
    "wpn_single_pip": "mdi:record-circle-outline",
    "wpn_lag_pip": "mdi:timer-sand",
    "wpn_pip_fade": "mdi:blur",
    "wpn_magnified": "mdi:magnify-plus-outline",
}

# Enum states that count as ON for a toggle (same as StarDeck's state-toggle key).
ON_ENUM_SUFFIXES = ("_DEPLOYED", "_DEPLOYING", "_OPENED", "_LOCKED")


@dataclass(frozen=True)
class CatalogToggle:
    id: str
    name: str
    path: str | None
    extract: str | None
    action: str
    invert: bool

    @property
    def state_key(self) -> str:
        return f"sd_{self.id}"


@cache
def fields() -> list[dict[str, Any]]:
    with CATALOG_PATH.open("rb") as fh:
        return tomllib.load(fh)["field"]


@cache
def toggles() -> list[CatalogToggle]:
    out = []
    for f in fields():
        access = f.get("access")
        if not isinstance(access, dict) or "Toggle" not in access:
            continue  # ReadOnly, or a Cycle (transformation)
        t = access["Toggle"]
        action, invert = (t, False) if isinstance(t, str) else (t["action"], bool(t.get("invert")))
        out.append(CatalogToggle(f["id"], f.get("long_label", f["label"]), f.get("path"),
                                 f.get("extract"), action, invert))
    return out


def new_toggles() -> list[CatalogToggle]:
    """Catalog toggles without a hand-written switch."""
    return [t for t in toggles() if t.id not in COVERED]


def _has(msg, name: str) -> bool:
    try:
        return msg.HasField(name)
    except ValueError:  # plain proto3 scalar or repeated field
        return True


def resolve(frame, path: str):
    """Follow ``a.b.c`` from the frame; None when a message on the way is absent."""
    obj = frame
    for part in path.split("."):
        if not _has(obj, part):
            return None
        obj = getattr(obj, part)
    return obj


def _as_bool(frame, path: str, value) -> bool | None:
    if value is None:
        return None
    if hasattr(value, "DESCRIPTOR") and {"enabled", "active"} <= set(value.DESCRIPTOR.fields_by_name):
        # Availability: not installed is "unknown", never "off".
        return bool(value.active) if value.enabled else None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        parent = resolve(frame, path.rsplit(".", 1)[0]) if "." in path else frame
        fd = parent.DESCRIPTOR.fields_by_name[path.rsplit(".", 1)[-1]]
        if fd.enum_type is None:
            return bool(value)
        if value == 0:
            return None  # UNSPECIFIED
        name = fd.enum_type.values_by_number.get(value)
        return None if name is None else name.name.endswith(ON_ENUM_SUFFIXES)
    return None


def _extract(frame, name: str) -> bool | None:
    if name == "AllPowerOn":
        power = resolve(frame, "vehicle.state.power")
        if power is None:
            return None
        return all(getattr(power, f.name) for f in power.DESCRIPTOR.fields)
    if name.startswith("FirstPresent("):
        if frame.HasField("turret"):
            return bool(frame.turret.light_amplification)
        settings = resolve(frame, "vehicle.state.flight.settings")
        return None if settings is None else bool(settings.flight_light_amplification)
    return None


def toggle_states(frame) -> dict[str, bool | None]:
    """State values for the catalog switches, keyed by ``sd_<id>``."""
    out: dict[str, bool | None] = {}
    for t in new_toggles():
        if t.path:
            out[t.state_key] = _as_bool(frame, t.path, resolve(frame, t.path))
        else:
            out[t.state_key] = _extract(frame, t.extract or "")
    return out


# ── Sentinels and alert levels ───────────────────────────────────────────────

# Bridge state key -> catalog field id, for values the catalog has rules for.
FIELD_OF = {
    "altitude": "alt",
    "radar_altitude": "radar_alt",
    "uec_balance": "uec",
    "hydrogen_fuel": "h2_fuel",
    "quantum_fuel": "qt_fuel",
    "health": "health",
    "oxygen": "oxygen",
    "body_temperature": "body_temp",
    "external_temperature": "ext_temp",
    "radiation": "ambient_radiation",
}

ALERT_LEVELS = ["normal", "warning", "danger", "critical"]


@cache
def _by_id() -> dict[str, dict[str, Any]]:
    return {f["id"]: f for f in fields()}


def no_reading(key: str, value: Any) -> bool:
    """True when the catalog says this raw value means "no reading" (shown as unknown)."""
    if isinstance(value, float) and not math.isfinite(value):
        return True
    f = _by_id().get(FIELD_OF.get(key, ""))
    if not f or value is None or isinstance(value, bool):
        return False
    if "zero_sentinel" in f and value in (0, ""):
        return True
    sen = f.get("sentinel")
    if sen and isinstance(value, (int, float)):
        if sen.get("abs_ge") is not None and abs(value) >= sen["abs_ge"]:
            return True
    return False


def alert_keys() -> dict[str, str]:
    """State key -> alert key, for every field with warning limits."""
    return {k: f"{k}_alert" for k, fid in FIELD_OF.items()
            if "low" in _by_id()[fid] or "high" in _by_id()[fid]}


def alert_level(key: str, value: Any) -> str | None:
    """normal / warning / danger / critical from the catalog's limits, None without a reading."""
    if value is None or isinstance(value, bool):
        return None
    f = _by_id()[FIELD_OF[key]]
    level = 0
    for side, worse in (("low", lambda v, t: v <= t), ("high", lambda v, t: v >= t)):
        for i, name in enumerate(ALERT_LEVELS[1:], start=1):
            t = (f.get(side) or {}).get(name)
            if t is not None and worse(value, t):
                level = max(level, i)
    return ALERT_LEVELS[level]
