import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))

from cockpit2mqtt.entities import ENTITIES, SWITCHES, Memory, extract  # noqa: E402
from cockpit2mqtt.proto import api_pb2  # noqa: E402
from mock_game import Sim  # noqa: E402


def test_extract_full_frame():
    sim = Sim()
    mem = Memory()
    state, attrs, events = extract(sim.frame(), mem)
    assert state["game_state"] == "in_game"
    assert state["vehicle"] == "Anvil Asgard"
    assert state["location"] == "Orison"
    assert state["system"] == "Stanton"
    assert state["jurisdiction"] == "Crusader Industries"
    assert state["armistice"] is True
    assert state["uec_balance"] == 1_234_567
    assert state["contract"] == "Haul cargo to Port Tressler"
    assert state["contract_progress"] == "1/3"
    assert state["landing_gear"] == "deployed"
    assert state["vtol"] == "retracted"
    assert state["gimbals_locked"] is False
    assert state["esp"] is None
    assert state["vehicle_lights"] is False
    assert state["decoys"] == 24
    assert state["major_warning"] is False
    assert attrs["location"]["hierarchy"] == ["Stanton", "Crusader", "Orison"]
    assert events == []
    # Every entity has a key, and the state is JSON-safe.
    assert {e.key for e in ENTITIES} <= set(state)
    json.dumps(state)


def test_contract_details_are_kept_between_revisions():
    sim = Sim()
    mem = Memory()
    extract(sim.frame(), mem)  # frame 1 carries the details
    state, _, _ = extract(sim.frame(), mem)  # frame 2 does not
    assert state["contract"] == "Haul cargo to Port Tressler"


def test_empty_frame_gives_nones():
    f = api_pb2.TelemetryStreamResponse()
    f.game.state = 1
    state, attrs, events = extract(f, Memory())
    assert state["game_state"] == "front_end"
    assert state["player_present"] is False
    assert state["in_vehicle"] is False
    assert state["vehicle"] is None
    assert state["health"] is None
    assert state["contract"] is None


def test_events():
    sim = Sim()
    sim.pending_events.append(2)
    _, _, events = extract(sim.frame(), Memory())
    assert events == ["dead"]


def test_switch_states():
    assert SWITCHES["landing_gear"].is_on("deploying") is True
    assert SWITCHES["landing_gear"].is_on("retracted") is False
    assert SWITCHES["vtol"].is_on("deployed") is True
    assert SWITCHES["door_locks"].is_on(False) is True  # doors_unlocked False -> locked
    assert SWITCHES["door_locks"].is_on(None) is None
    assert "not (v)" in SWITCHES["decoupled"].template()


def test_catalog_switches_resolve_from_a_frame():
    from cockpit2mqtt import catalog
    from cockpit2mqtt.entities import SWITCHES
    from cockpit2mqtt.proto import api_pb2

    f = api_pb2.TelemetryStreamResponse()
    st = catalog.toggle_states(f)
    assert set(st) == {t.state_key for t in catalog.new_toggles()}
    assert all(v is None for v in st.values()), "no vehicle: every toggle is unknown"

    s = f.vehicle.state.flight.settings
    s.ifcs_esp.enabled = True
    s.ifcs_esp.active = True
    s.ifcs_cruise_mode.enabled = False  # not installed
    s.flight_light_amplification = True
    f.weapons.settings.gimbals_locked = True
    st = catalog.toggle_states(f)
    assert st["sd_ifcs_esp"] is True
    assert st["sd_ifcs_cruise"] is None
    assert st["sd_light_amp"] is True
    assert SWITCHES["wpn_gimbal"].is_on(st["sd_wpn_gimbal"]) is False, "locked gimbals = switch off"
    assert SWITCHES["ifcs_esp"].toggle == "v_ifcs_toggle_esp"
    assert len(catalog.new_toggles()) == 17
