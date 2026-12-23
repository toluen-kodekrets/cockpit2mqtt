"""Turn telemetry frames into a flat state, and describe the Home Assistant entities.

Every value in the state dict is JSON-friendly. A value of ``None`` means "does
not apply right now" (for example vehicle values while on foot). Home Assistant
shows those as *unknown*.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Any

from .proto import types_pb2 as T
from . import catalog

# ── Enum helpers ─────────────────────────────────────────────────────────────


def _enum(enum_type, prefix: str, value: int) -> str | None:
    try:
        name = enum_type.Name(value)
    except ValueError:
        return None
    name = name.removeprefix(prefix).lower()
    return None if name == "unspecified" else name


def _enum_options(enum_type, prefix: str) -> list[str]:
    out = []
    for name in enum_type.keys():
        n = name.removeprefix(prefix).lower()
        if n != "unspecified":
            out.append(n)
    return out


GAME_STATE = (T.GameState, "GAME_STATE_")
LOCOMOTION = (T.ActorLocomotionState, "ACTOR_LOCOMOTION_STATE_")
CREW_ROLE = (T.ActorCrewRole, "ACTOR_CREW_ROLE_")
OPERATOR_MODE = (T.ActorOperatorMode, "ACTOR_OPERATOR_MODE_")
QUANTUM = (T.QuantumTravelState, "QUANTUM_TRAVEL_STATE_")
MASTER_MODE = (T.VehicleMasterMode, "VEHICLE_MASTER_MODE_")
DEPLOYMENT = (T.VehicleComponentDeploymentState, "VEHICLE_COMPONENT_DEPLOYMENT_STATE_")
VEHICLE_TYPE = (T.VehicleType, "VEHICLE_TYPE_")
ANNUNCIATOR = (T.VehicleAnnunciator.AnnunciatorState, "ANNUNCIATOR_STATE_")
EVENT_TYPE = (T.GameEvent.GameEventType, "GAME_EVENT_TYPE_ACTOR_")
CM_TYPE = (T.Countermeasures.CountermeasureType, "COUNTERMEASURE_TYPE_")

ANNUNCIATORS = {
    "pwr": "Power",
    "wpn": "Weapons",
    "thr": "Thrusters",
    "shld": "Shields",
    "cool": "Cooling",
    "qdrv": "Quantum drive",
    "radr": "Radar",
    "prox": "Proximity",
    "hit": "Incoming hit",
    "misl": "Missile",
}

POWER = {
    "powerplants": "Power plants",
    "engines": "Engines",
    "weapons": "Weapons power",
    "coolers": "Coolers",
    "life_support": "Life support",
    "gravity_generators": "Gravity generators",
    "sensors": "Sensors",
    "shield_generators": "Shield generators",
    "shield_emitters": "Shield emitters",
}

EVENT_TYPES = _enum_options(*EVENT_TYPE)


def _pct(gauge) -> float | None:
    if gauge is None or gauge.max <= 0:
        return None
    return round(100.0 * gauge.current / gauge.max, 1)


def _r(value: float | None, nd: int = 1) -> float | None:
    if value is None:
        return None
    return round(float(value), nd)


# ── Frame → state ────────────────────────────────────────────────────────────


@dataclass
class Memory:
    """Values that the game sends only now and then."""

    contract_revision: int | None = None
    contract: dict[str, Any] = field(default_factory=dict)


def extract(frame, mem: Memory) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Return (state, attributes, events) for one TelemetryStreamResponse."""
    s: dict[str, Any] = {}
    attrs: dict[str, Any] = {}

    # Game
    g = frame.game
    s["game_state"] = _enum(*GAME_STATE, g.state)
    s["menu_open"] = g.menu_open
    s["game_mode"] = g.game_mode or None
    dbg = g.debug if g.HasField("debug") else None
    s["fps"] = _r(dbg.fps, 0) if dbg else None
    s["gpu_ms"] = _r(dbg.gpu_ms, 1) if dbg and dbg.HasField("gpu_ms") else None
    net = dbg.network if dbg and dbg.HasField("network") else None
    s["ping"] = _r(net.ping_ms, 0) if net else None
    s["packet_loss"] = _r(net.packet_loss_percent, 1) if net else None
    srv = dbg.server if dbg and dbg.HasField("server") else None
    s["server_fps"] = _r(srv.fps, 1) if srv else None
    s["shard"] = (dbg.shard_name or dbg.shard_id or None) if dbg else None

    # Actor
    has_actor = frame.HasField("actor")
    a = frame.actor
    s["player_present"] = has_actor
    if has_actor:
        v, st, env = a.vitals, a.state, a.environment
        s["health"] = _pct(v.health)
        s["oxygen"] = _pct(v.oxygen)
        s["hunger"] = _pct(v.hunger)
        s["thirst"] = _pct(v.thirst)
        s["body_temperature"] = _r(v.body_temperature.current, 1)
        s["heart_rate"] = _r(v.heart_rate, 0)
        s["gravity"] = _r(v.gravity, 2)
        s["pressure"] = _r(v.pressure, 2)
        s["intoxication"] = v.intoxication_level
        s["external_temperature"] = _r(env.external_temperature, 0)
        s["radiation"] = _r(env.ambient_radiation_rate, 2)
        s["breathable"] = env.breathable_atmosphere
        s["locomotion"] = _enum(*LOCOMOTION, st.locomotion)
        seated = st.locomotion == T.ACTOR_LOCOMOTION_STATE_SEATED
        s["crew_role"] = _enum(*CREW_ROLE, st.crew_role) if seated else None
        s["seat"] = (st.seat_name or None) if seated else None
        s["operator_mode"] = (
            _enum(*OPERATOR_MODE, st.operator_mode) if st.HasField("operator_mode") else None
        )
        s["uec_balance"] = st.uec_balance
        s["crime_stat"] = st.crime_stat
        s["player_name"] = st.player_name or None
        if st.HasField("location"):
            loc = st.location
            names = [h.display_name or h.id for h in loc.hierarchy]
            s["location"] = names[-1] if names else None
            s["system"] = names[0] if names else None
            s["jurisdiction"] = (
                (loc.jurisdiction.display_name or loc.jurisdiction.id)
                if loc.HasField("jurisdiction")
                else None
            )
            s["armistice"] = loc.armistice_zone
            attrs["location"] = {
                "hierarchy": names,
                "ids": [h.id for h in loc.hierarchy],
            }
        else:
            s["location"] = s["system"] = s["jurisdiction"] = None
            s["armistice"] = None
        # Contract: details come once per revision, keep the last ones.
        if st.HasField("tracked_contract"):
            tc = st.tracked_contract
            if tc.HasField("details"):
                d = tc.details
                ends = None
                if d.HasField("ends_at_unix_ms"):
                    ends = dt.datetime.fromtimestamp(
                        d.ends_at_unix_ms / 1000, tz=dt.timezone.utc
                    ).isoformat()
                mem.contract = {
                    "contract": d.title or None,
                    "contract_giver": d.giver_name or None,
                    "contract_objective": (
                        d.current_objective.text if d.HasField("current_objective") else None
                    ),
                    "contract_progress": (
                        f"{d.objectives_completed}/{d.objectives_total}"
                        if d.objectives_total
                        else None
                    ),
                    "contract_ends": ends,
                }
                mem.contract_revision = tc.revision
            elif mem.contract_revision != tc.revision:
                # New revision but no details yet: keep the old ones for now.
                pass
            s.update(mem.contract)
        else:
            mem.contract_revision = None
            mem.contract = {}
    for key in (
        "contract", "contract_giver", "contract_objective", "contract_progress", "contract_ends",
    ):
        s.setdefault(key, None)

    # Vehicle
    has_vehicle = frame.HasField("vehicle")
    s["in_vehicle"] = has_vehicle
    vs = frame.vehicle.state if has_vehicle else None
    s["vehicle"] = (vs.name or vs.class_name or None) if vs else None
    s["vehicle_manufacturer"] = (vs.manufacturer or None) if vs else None
    s["vehicle_type"] = _enum(*VEHICLE_TYPE, vs.type) if vs else None
    s["vehicle_lights"] = vs.lights_enabled if vs else None
    s["vehicle_health"] = (
        _r(vs.health * 100, 1) if vs and vs.HasField("health") else None
    )
    if vs and vs.HasField("shields"):
        s["shields"] = _r(vs.shields.level * 100, 1)
        attrs["shields"] = {"faces": [_r(f * 100, 1) for f in vs.shields.faces]}
    else:
        s["shields"] = None
    doors = vs.doors if vs and vs.HasField("doors") else None
    s["doors_open"] = (
        None if doors is None or doors.open_state == 0
        else doors.open_state == T.VehicleDoorState.DOOR_OPEN_STATE_OPENED
    )
    s["doors_unlocked"] = (
        None if doors is None or doors.lock_state == 0
        else doors.lock_state == T.VehicleDoorState.DOOR_LOCK_STATE_UNLOCKED
    )
    mm = vs.master_mode if vs and vs.HasField("master_mode") else None
    s["master_mode"] = _enum(*MASTER_MODE, mm.mode) if mm else None
    qt = vs.quantum_travel if vs and vs.HasField("quantum_travel") else None
    s["quantum_state"] = _enum(*QUANTUM, qt.state) if qt else None
    s["quantum_destination"] = (
        (qt.destination.display_name or qt.destination.id)
        if qt and qt.HasField("destination") else None
    )
    s["quantum_eta"] = _r(qt.eta_seconds, 0) if qt and qt.HasField("eta_seconds") else None
    s["quantum_distance"] = (
        _r(qt.remaining_distance_m / 1000, 0) if qt and qt.HasField("remaining_distance_m") else None
    )
    s["quantum_spool"] = _r(qt.spool_ratio * 100, 0) if qt else None

    fl = vs.flight if vs and vs.HasField("flight") else None
    if fl:
        fst, ins = fl.state, fl.instruments
        s["landed"] = fst.is_landed
        s["landing_gear"] = _enum(*DEPLOYMENT, fst.gear) if fst.HasField("gear") else None
        s["vtol"] = _enum(*DEPLOYMENT, fst.vtol) if fst.HasField("vtol") else None
        s["speed"] = _r(ins.speed, 0)
        s["hydrogen_fuel"] = _r(ins.hydrogen_fuel * 100, 0)
        s["quantum_fuel"] = (
            _r(ins.quantum_fuel * 100, 0) if ins.HasField("quantum_fuel") else None
        )
        s["altitude"] = _r(ins.altitude, -1) if ins.HasField("altitude") else None
        s["radar_altitude"] = _r(ins.radar_altitude, -1)
        s["heading"] = _r(ins.heading, 0)
        s["g_force"] = _r(ins.g_meter.current, 1) if ins.HasField("g_meter") else None
        s["boost_reserves"] = _r(ins.boost.reserves * 100, 0)
        st_ = fl.settings
        s["coupled"] = st_.ifcs_coupled.active if st_.ifcs_coupled.enabled else None
        s["gsafe"] = st_.ifcs_g_safe.active if st_.ifcs_g_safe.enabled else None
        s["esp"] = st_.ifcs_esp.active if st_.ifcs_esp.enabled else None
        s["cruise_control"] = (
            st_.ifcs_cruise_mode.active if st_.ifcs_cruise_mode.enabled else None
        )
    else:
        for key in (
            "landed", "landing_gear", "vtol", "speed", "hydrogen_fuel", "quantum_fuel", "altitude",
            "radar_altitude", "heading", "g_force", "boost_reserves", "coupled", "gsafe", "esp",
            "cruise_control",
        ):
            s[key] = None

    pw = vs.power if vs and vs.HasField("power") else None
    for key in POWER:
        s[f"power_{key}"] = getattr(pw, key) if pw else None

    an = vs.annunciators if vs and vs.HasField("annunciators") else None
    worst = None
    for key in ANNUNCIATORS:
        val = _enum(*ANNUNCIATOR, getattr(an, key)) if an else None
        s[f"warn_{key}"] = val
    if an:
        levels = [getattr(an, k) for k in ANNUNCIATORS]
        worst = max(levels) if levels else 0
    s["major_warning"] = (worst >= T.VehicleAnnunciator.ANNUNCIATOR_STATE_MAJOR_FLASHING) if an else None
    s["missile_warning"] = (
        an.misl >= T.VehicleAnnunciator.ANNUNCIATOR_STATE_MINOR_FLASHING if an else None
    )

    # Weapons
    has_weapons = frame.HasField("weapons")
    w = frame.weapons
    s["weapon_group"] = (w.preset_name or None) if has_weapons else None
    s["gimbals_locked"] = w.settings.gimbals_locked if has_weapons else None
    decoy = noise = None
    if has_weapons:
        for cm in w.countermeasures:
            kind = _enum(*CM_TYPE, cm.type)
            if kind == "decoy":
                decoy = (decoy or 0) + cm.amount
            elif kind == "noise":
                noise = (noise or 0) + cm.amount
    s["decoys"] = decoy
    s["noise"] = noise

    s.update(catalog.toggle_states(frame))

    events = []
    if frame.HasField("events"):
        for ev in frame.events.events:
            name = _enum(*EVENT_TYPE, ev.type)
            if name:
                events.append(name)

    # "No reading" values (altitude in space, a zero balance before it loads) are unknown.
    for key in catalog.FIELD_OF:
        if key in s and catalog.no_reading(key, s[key]):
            s[key] = None
    for key, val in s.items():
        if isinstance(val, float) and not math.isfinite(val):
            s[key] = None
    for key, akey in catalog.alert_keys().items():
        s[akey] = catalog.alert_level(key, s.get(key))

    # Keep keys stable even when the actor is missing.
    for e in ENTITIES:
        s.setdefault(e.key, None)
    return s, attrs, events


# ── Publishing: which changes go out at once ─────────────────────────────────

# Values that change every frame while you move. They go out with the regular update
# (bridge.update_interval); a change of anything else goes out at once (bridge.min_interval).
SLOW_KEYS = {
    "speed", "altitude", "radar_altitude", "heading", "g_force", "boost_reserves",
    "quantum_eta", "quantum_distance", "heart_rate", "body_temperature", "gravity", "pressure",
    "external_temperature", "radiation", "fps", "gpu_ms", "ping", "packet_loss", "server_fps",
}
# Numbers that go out at once, but only when they moved at least this much.
DEADBAND = {
    "health": 1.0, "oxygen": 1.0, "hunger": 1.0, "thirst": 1.0, "vehicle_health": 1.0,
    "shields": 1.0, "hydrogen_fuel": 1.0, "quantum_fuel": 1.0, "quantum_spool": 5.0,
}


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def significant_change(old: dict[str, Any] | None, new: dict[str, Any]) -> bool:
    """True when new differs from the last published state in a way worth sending now."""
    if old is None:
        return True
    for key, val in new.items():
        if key in SLOW_KEYS:
            continue
        prev = old.get(key)
        if val == prev:
            continue
        if _num(val) and _num(prev) and abs(val - prev) < DEADBAND.get(key, 0.0):
            continue
        return True
    return False


# ── Entity descriptions ──────────────────────────────────────────────────────


@dataclass
class Entity:
    key: str
    platform: str  # sensor | binary_sensor
    name: str
    icon: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    attributes: str | None = None  # key in the attributes dict


def _sensor(key, name, icon=None, enabled=True, attributes=None, **extra):
    return Entity(key, "sensor", name, icon, extra, enabled, attributes)


def _binary(key, name, icon=None, enabled=True, **extra):
    return Entity(key, "binary_sensor", name, icon, extra, enabled)


def _enum_sensor(key, name, enum_def, icon=None, enabled=True):
    return _sensor(key, name, icon, enabled, device_class="enum", options=_enum_options(*enum_def))


PCT = {"unit_of_measurement": "%", "state_class": "measurement"}
DIAG = {"entity_category": "diagnostic"}

ENTITIES: list[Entity] = [
    # Game
    _enum_sensor("game_state", "Game state", GAME_STATE, "mdi:gamepad-variant"),
    _binary("menu_open", "Menu open", "mdi:menu", enabled=False),
    _sensor("game_mode", "Game mode", "mdi:controller", enabled=False),
    _sensor("fps", "FPS", "mdi:speedometer", enabled=False, unit_of_measurement="fps",
            state_class="measurement", **DIAG),
    _sensor("gpu_ms", "GPU frame time", "mdi:expansion-card", enabled=False,
            unit_of_measurement="ms", state_class="measurement", **DIAG),
    _sensor("ping", "Ping", "mdi:lan-pending", enabled=False, unit_of_measurement="ms",
            state_class="measurement", **DIAG),
    _sensor("packet_loss", "Packet loss", "mdi:lan-disconnect", enabled=False, **PCT, **DIAG),
    _sensor("server_fps", "Server FPS", "mdi:server", enabled=False,
            unit_of_measurement="fps", state_class="measurement", **DIAG),
    _sensor("shard", "Shard", "mdi:server-network", enabled=False, **DIAG),
    # Player
    _binary("player_present", "In universe", "mdi:account-astronaut"),
    _binary("dead", "Dead", "mdi:skull"),
    _binary("stale", "Telemetry stale", "mdi:timer-sand-paused", device_class="problem"),
    _sensor("player_name", "Player", "mdi:account"),
    _sensor("uec_balance", "aUEC balance", "mdi:cash", unit_of_measurement="aUEC",
            state_class="measurement"),
    _sensor("crime_stat", "CrimeStat", "mdi:handcuffs", state_class="measurement"),
    _sensor("location", "Location", "mdi:map-marker", attributes="location"),
    _sensor("system", "Star system", "mdi:star-four-points"),
    _sensor("jurisdiction", "Jurisdiction", "mdi:gavel"),
    _binary("armistice", "Armistice zone", "mdi:shield-check"),
    _enum_sensor("locomotion", "Locomotion", LOCOMOTION, "mdi:walk"),
    _enum_sensor("crew_role", "Crew role", CREW_ROLE, "mdi:account-tie-hat", enabled=False),
    _sensor("seat", "Seat", "mdi:seat-passenger", enabled=False),
    _enum_sensor("operator_mode", "Operator mode", OPERATOR_MODE, "mdi:monitor-dashboard"),
    _sensor("health", "Health", "mdi:heart-pulse", **PCT),
    _sensor("oxygen", "Oxygen", "mdi:gas-cylinder", **PCT),
    _sensor("hunger", "Food", "mdi:food-drumstick", **PCT),
    _sensor("thirst", "Hydration", "mdi:cup-water", **PCT),
    _sensor("body_temperature", "Body temperature", None, device_class="temperature",
            unit_of_measurement="°C", state_class="measurement"),
    _sensor("heart_rate", "Heart rate", "mdi:heart", unit_of_measurement="bpm",
            state_class="measurement"),
    _sensor("gravity", "Gravity", "mdi:earth-arrow-down", enabled=False,
            unit_of_measurement="G", state_class="measurement"),
    _sensor("pressure", "Pressure", "mdi:gauge", enabled=False, unit_of_measurement="atm",
            state_class="measurement"),
    _sensor("intoxication", "Intoxication", "mdi:pill", enabled=False),
    _sensor("external_temperature", "Outside temperature", None, device_class="temperature",
            unit_of_measurement="°C", state_class="measurement"),
    _sensor("radiation", "Radiation", "mdi:radioactive", enabled=False,
            state_class="measurement"),
    _binary("breathable", "Breathable air", "mdi:weather-windy"),
    # Contract
    _sensor("contract", "Contract", "mdi:file-document-outline"),
    _sensor("contract_giver", "Contract giver", "mdi:account-tie", enabled=False),
    _sensor("contract_objective", "Contract objective", "mdi:flag-checkered"),
    _sensor("contract_progress", "Contract progress", "mdi:progress-check"),
    _sensor("contract_ends", "Contract ends", "mdi:timer-sand", device_class="timestamp"),
    # Vehicle
    _binary("in_vehicle", "In vehicle", "mdi:rocket-launch"),
    _sensor("vehicle", "Vehicle", "mdi:rocket"),
    _sensor("vehicle_manufacturer", "Manufacturer", "mdi:factory", enabled=False),
    _enum_sensor("vehicle_type", "Vehicle type", VEHICLE_TYPE, "mdi:car-side", enabled=False),
    _binary("vehicle_lights", "Ship lights", "mdi:car-light-high"),
    _sensor("vehicle_health", "Hull", "mdi:wrench", **PCT),
    _sensor("shields", "Shields", "mdi:shield", attributes="shields", **PCT),
    _binary("doors_open", "Doors", None, device_class="door"),
    _binary("doors_unlocked", "Doors lock", None, device_class="lock"),
    _enum_sensor("master_mode", "Master mode", MASTER_MODE, "mdi:toggle-switch"),
    _enum_sensor("quantum_state", "Quantum drive", QUANTUM, "mdi:star-shooting"),
    _sensor("quantum_destination", "Quantum destination", "mdi:map-marker-path"),
    _sensor("quantum_eta", "Quantum ETA", "mdi:timer-outline", device_class="duration",
            unit_of_measurement="s"),
    _sensor("quantum_distance", "Quantum distance", "mdi:map-marker-distance",
            unit_of_measurement="km", device_class="distance"),
    _sensor("quantum_spool", "Quantum spool", "mdi:progress-clock", enabled=False, **PCT),
    _binary("landed", "Landed", "mdi:airplane-landing"),
    _enum_sensor("landing_gear", "Landing gear", DEPLOYMENT, "mdi:airplane-landing"),
    _enum_sensor("vtol", "VTOL", DEPLOYMENT, "mdi:quadcopter"),
    _sensor("speed", "Speed", None, device_class="speed", unit_of_measurement="m/s",
            state_class="measurement"),
    _sensor("hydrogen_fuel", "Hydrogen fuel", "mdi:fuel", **PCT),
    _sensor("quantum_fuel", "Quantum fuel", "mdi:fuel-cell", **PCT),
    _sensor("altitude", "Altitude", "mdi:altimeter", device_class="distance",
            unit_of_measurement="m", state_class="measurement", enabled=False),
    _sensor("radar_altitude", "Radar altitude", "mdi:altimeter", device_class="distance",
            unit_of_measurement="m", state_class="measurement", enabled=False),
    _sensor("heading", "Heading", "mdi:compass", unit_of_measurement="°", enabled=False),
    _sensor("g_force", "G-force", "mdi:arrow-collapse-down", unit_of_measurement="G",
            state_class="measurement", enabled=False),
    _sensor("boost_reserves", "Boost reserves", "mdi:rocket-launch-outline", enabled=False,
            **PCT),
    _binary("coupled", "Coupled mode", "mdi:link-variant", enabled=False),
    _binary("gsafe", "G-Safe", "mdi:human-handsup", enabled=False),
    _binary("cruise_control", "Cruise control", "mdi:speedometer-medium", enabled=False),
    _binary("esp", "ESP", "mdi:target-account", enabled=False),
    _binary("gimbals_locked", "Gimbals locked", "mdi:crosshairs-gps", enabled=False),
    _binary("major_warning", "Major warning", None, device_class="problem"),
    _binary("missile_warning", "Missile warning", "mdi:alert-octagram", device_class="safety"),
    _sensor("weapon_group", "Weapon group", "mdi:pistol", enabled=False),
    _sensor("decoys", "Decoys", "mdi:firework", enabled=False, state_class="measurement"),
    _sensor("noise", "Noise", "mdi:blur", enabled=False, state_class="measurement"),
]
ENTITIES += [
    _binary(f"power_{k}", n, "mdi:power", enabled=k in ("powerplants", "engines", "shield_generators"),
            device_class="power")
    for k, n in POWER.items()
]
ENTITIES += [
    _enum_sensor(f"warn_{k}", f"Warning {n.lower()}", ANNUNCIATOR, "mdi:alert", enabled=False)
    for k, n in ANNUNCIATORS.items()
]

# Alert level from the SDK catalog's limits (the same as StarDeck's gauge colours).
_NAMES = {e.key: e.name for e in ENTITIES}
ENTITIES += [
    _sensor(akey, f"{_NAMES[key]} alert", "mdi:alert-circle-outline",
            enabled=key not in ("quantum_fuel", "external_temperature"),
            device_class="enum", options=list(catalog.ALERT_LEVELS))
    for key, akey in catalog.alert_keys().items()
]

ENTITY_BY_KEY = {e.key: e for e in ENTITIES}

# ── Controls ─────────────────────────────────────────────────────────────────


@dataclass
class Switch:
    """A switch that sends an on/off (or toggle) action and shows a telemetry state."""

    key: str
    name: str
    icon: str
    state_key: str
    on: str | None
    off: str | None
    toggle: str | None = None
    on_values: tuple[str, ...] | None = None
    invert: bool = False

    def is_on(self, value) -> bool | None:
        if value is None:
            return None
        result = value in self.on_values if self.on_values else bool(value)
        return not result if self.invert else result

    def template(self) -> str:
        test = f"v in {list(self.on_values)!r}" if self.on_values else "v"
        if self.invert:
            test = f"not ({test})"
        return (
            f"{{% set v = value_json.{self.state_key} %}}"
            f"{{% if v is none %}}None{{% elif {test} %}}ON{{% else %}}OFF{{% endif %}}"
        )

    def usable(self, actions: set[str]) -> bool:
        return bool((self.on in actions and self.off in actions) or self.toggle in actions)


SWITCHES: dict[str, Switch] = {
    s.key: s
    for s in [
        Switch("lights", "Ship lights", "mdi:car-light-high", "vehicle_lights",
               "v_lights_on", "v_lights_off", "v_lights"),
        Switch("landing_gear", "Landing gear", "mdi:airplane-landing", "landing_gear",
               "v_deploy_landing_system", "v_retract_landing_system", "v_toggle_landing_system",
               on_values=("deployed", "deploying")),
        Switch("vtol", "VTOL", "mdi:quadcopter", "vtol",
               "v_vtol_on", "v_vtol_off", "v_vtol_toggle", on_values=("deployed", "deploying")),
        Switch("doors", "Ship doors", "mdi:door", "doors_open",
               "v_open_all_doors", "v_close_all_doors", "v_toggle_all_doors"),
        Switch("door_locks", "Ship door locks", "mdi:lock", "doors_unlocked",
               "v_lock_all_doors", "v_unlock_all_doors", "v_toggle_all_doorlocks", invert=True),
        Switch("power", "Ship power", "mdi:power", "power_powerplants",
               "v_power_set_on", "v_power_set_off", "v_power_toggle"),
        Switch("shields_power", "Shields power", "mdi:shield-sun", "power_shield_generators",
               "v_power_set_shields_on", "v_power_set_shields_off", "v_power_toggle_shields"),
        Switch("thrusters_power", "Thrusters power", "mdi:rocket-launch", "power_engines",
               "v_power_set_thrusters_on", "v_power_set_thrusters_off", "v_power_toggle_thrusters"),
        Switch("weapons_power", "Weapons power", "mdi:pistol", "power_weapons",
               "v_power_set_weapons_on", "v_power_set_weapons_off", "v_power_toggle_weapons"),
        Switch("gsafe", "G-Safe", "mdi:human-handsup", "gsafe",
               "v_ifcs_gsafe_on", "v_ifcs_gsafe_off", "v_ifcs_toggle_gforce_safety"),
        Switch("decoupled", "Decoupled mode", "mdi:link-variant-off", "coupled",
               "v_ifcs_vector_decoupling_on", "v_ifcs_vector_decoupling_off",
               "v_ifcs_vector_decoupling_toggle", invert=True),
    ]
}

# Every other toggle in the SDK field catalog becomes a toggle-only switch.
for _t in catalog.new_toggles():
    SWITCHES[_t.id] = Switch(_t.id, _t.name, catalog.ICONS.get(_t.id, "mdi:toggle-switch"),
                             _t.state_key, None, None, _t.action, invert=_t.invert)

# Actions that should never be one stray tap away. Their buttons start disabled
# and get a warning icon; enable them in Home Assistant if you really want them.
DANGEROUS_ACTIONS = {"v_self_destruct", "v_eject", "v_emergency_exit", "v_jettison_volatile_cargo"}

# Buttons enabled by default. Everything else is created disabled, so the device
# page stays readable (the game offers close to 200 actions).
DEFAULT_ACTIONS = {
    "v_atc_request", "v_toggle_docking_request", "v_flightready", "v_toggle_qdrive_engagement",
    "v_invoke_ping", "v_master_mode_set_nav", "v_master_mode_set_scm", "v_vtol_toggle",
    "v_target_hail", "v_starmap", "mobiglas", "toggle_flashlight", "toggleEquipHelmet",
    "visor_wipe", "v_light_amplification_toggle", "v_ifcs_reset_gmeter_max", "emote_wave",
    "emote_salute",
}

CATEGORY_ICONS = {
    "lights_controller": "mdi:car-light-high",
    "player": "mdi:account",
    "player_emotes": "mdi:emoticon-outline",
    "player_input_optical_tracking": "mdi:head-cog",
    "seat_general": "mdi:seat",
    "spaceship_docking": "mdi:ferry",
    "spaceship_general": "mdi:rocket",
    "spaceship_mining": "mdi:pickaxe",
    "spaceship_movement": "mdi:rocket-launch",
    "spaceship_power": "mdi:power",
    "spaceship_quantum": "mdi:star-shooting",
    "spaceship_radar": "mdi:radar",
    "spaceship_salvage": "mdi:recycle",
    "spaceship_scanning": "mdi:magnify-scan",
    "spaceship_target_hailing": "mdi:phone-in-talk",
    "spaceship_weapons": "mdi:crosshairs",
}
