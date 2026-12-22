"""A fake game: serves GameTelemetryService so you can test without Star Citizen.

    python tools/mock_game.py --passphrase test --port 2942

It flies a simulated ship: quantum travel, landing, a death now and then.
The actions v_lights and v_toggle_landing_system change the simulated state.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import sys
import time

import grpc

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from cockpit2mqtt.proto import api_pb2, api_pb2_grpc, types_pb2 as T  # noqa: E402

ACTIONS = [
    ("v_lights", "lights_controller", False),
    ("v_lights_on", "lights_controller", False),
    ("v_lights_off", "lights_controller", False),
    ("v_self_destruct", "spaceship_general", False),
    ("v_toggle_landing_system", "vehicle_flight", False),
    ("v_invoke_ping", "vehicle_sensors", True),
    ("v_master_mode_set_scm", "vehicle_master_mode", False),
    ("v_open_all_doors", "vehicle_doors", False),
    ("v_close_all_doors", "vehicle_doors", False),
    ("pc_emote_wave", "emotes", False),
]


class Sim:
    def __init__(self):
        self.t0 = time.monotonic()
        self.seq = 0
        self.lights = False
        self.gear_down = True
        self.pending_events: list[int] = []
        self.revision = 1
        self.triggers: list[str] = []

    def frame(self) -> api_pb2.TelemetryStreamResponse:
        self.seq += 1
        t = time.monotonic() - self.t0
        f = api_pb2.TelemetryStreamResponse()
        f.header.sequence = self.seq
        f.header.game_time_unix_ms = int(time.time() * 1000)
        f.game.state = T.GAME_STATE_IN_GAME
        f.game.game_mode = "SC_Default"

        a = f.actor
        a.vitals.health.current, a.vitals.health.max = 80 + 10 * math.sin(t / 7), 100
        a.vitals.oxygen.current, a.vitals.oxygen.max = 100, 100
        a.vitals.hunger.current, a.vitals.hunger.max = 63, 100
        a.vitals.thirst.current, a.vitals.thirst.max = 41, 100
        a.vitals.body_temperature.current = 37.0
        a.vitals.heart_rate = 72 + 5 * math.sin(t)
        a.vitals.gravity = 0.0
        a.environment.external_temperature = -120
        a.environment.breathable_atmosphere = False
        st = a.state
        st.locomotion = T.ACTOR_LOCOMOTION_STATE_SEATED
        st.crew_role = T.ACTOR_CREW_ROLE_PILOT
        st.seat_name = "Pilot"
        st.operator_mode = T.ACTOR_OPERATOR_MODE_FLIGHT
        st.uec_balance = 1_234_567
        st.player_name = "MockPilot"
        for i, n in [("Stanton", "Stanton"), ("Crusader", "Crusader"), ("Orison", "Orison")]:
            h = st.location.hierarchy.add()
            h.id, h.display_name = i, n
        st.location.jurisdiction.id = "Crusader"
        st.location.jurisdiction.display_name = "Crusader Industries"
        st.location.armistice_zone = True
        st.tracked_contract.revision = self.revision
        if self.seq % 40 == 1:
            d = st.tracked_contract.details
            d.contract_id = "mock-1"
            d.title = "Haul cargo to Port Tressler"
            d.giver_name = "Covalex"
            d.current_objective.text = "Deliver 3/8 boxes to Port Tressler"
            d.objectives_completed, d.objectives_total = 1, 3
            d.ends_at_unix_ms = int((time.time() + 3600) * 1000)

        v = f.vehicle.state
        v.name, v.class_name, v.manufacturer = "Anvil Asgard", "ANVL_Asgard", "Anvil Aerospace"
        v.type = T.VEHICLE_TYPE_SPACESHIP
        v.lights_enabled = self.lights
        v.health = 0.97
        v.shields.level = 0.8
        v.shields.faces.extend([0.9, 0.7])
        v.doors.open_state = T.VehicleDoorState.DOOR_OPEN_STATE_CLOSED
        v.doors.lock_state = T.VehicleDoorState.DOOR_LOCK_STATE_LOCKED
        v.master_mode.mode = T.VEHICLE_MASTER_MODE_NAVIGATION
        v.master_mode.spooled = True
        phase = int(t // 20) % 3
        qt = v.quantum_travel
        qt.state = [T.QUANTUM_TRAVEL_STATE_IDLE, T.QUANTUM_TRAVEL_STATE_TRAVELING,
                    T.QUANTUM_TRAVEL_STATE_COOLDOWN][phase]
        if phase == 1:
            qt.destination.id, qt.destination.display_name = "PortTressler", "Port Tressler"
            qt.eta_seconds = 20 - (t % 20)
            qt.remaining_distance_m = (20 - (t % 20)) * 1.0e6
        fl = v.flight
        fl.state.is_landed = self.gear_down and phase == 0
        fl.state.vtol = T.VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED
        fl.state.gear = (T.VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED if self.gear_down
                         else T.VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED)
        fl.instruments.speed = 0 if phase == 0 else 220 + 10 * math.sin(t)
        fl.instruments.hydrogen_fuel = 0.85
        fl.instruments.quantum_fuel = 0.6
        fl.instruments.heading = (t * 3) % 360
        fl.settings.ifcs_coupled.enabled = True
        fl.settings.ifcs_coupled.active = True
        p = v.power
        p.powerplants = p.engines = p.coolers = p.life_support = True
        p.shield_generators = p.shield_emitters = p.sensors = True
        an = v.annunciators
        for k in ("pwr", "wpn", "thr", "shld", "cool", "qdrv", "radr", "prox", "hit", "misl"):
            setattr(an, k, T.VehicleAnnunciator.ANNUNCIATOR_STATE_NOMINAL)

        w = f.weapons
        w.preset_name = "All Weapons"
        cm = w.countermeasures.add()
        cm.type, cm.amount = T.Countermeasures.COUNTERMEASURE_TYPE_DECOY, 24

        if self.seq % 600 == 300:
            self.pending_events.append(T.GameEvent.GAME_EVENT_TYPE_ACTOR_DEAD)
        for ev in self.pending_events:
            f.events.events.add().type = ev
        self.pending_events.clear()
        return f


class Service(api_pb2_grpc.GameTelemetryServiceServicer):
    def __init__(self, sim: Sim, passphrase: str, interval: float, with_actions: bool):
        self.sim, self.passphrase, self.interval = sim, passphrase, interval
        self.with_actions = with_actions

    async def _auth(self, context) -> None:
        md = dict(context.invocation_metadata())
        if md.get("authorization") != f"Bearer {self.passphrase}":
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "wrong passphrase")

    async def TelemetryStream(self, request, context):
        await self._auth(context)
        while True:
            yield self.sim.frame()
            await asyncio.sleep(self.interval)

    async def ListTriggerableActions(self, request, context):
        await self._auth(context)
        resp = api_pb2.ListTriggerableActionsResponse()
        if self.with_actions:
            for name, cat, hold in ACTIONS:
                resp.actions.add(action_name=name, category=cat, holdable=hold)
        return resp

    async def TriggerGameAction(self, request, context):
        await self._auth(context)
        S = api_pb2
        name = request.action_name
        if not self.with_actions:
            return S.TriggerGameActionResponse(status=S.TRIGGER_GAME_ACTION_STATUS_UNKNOWN_ACTION)
        known = {a[0]: a for a in ACTIONS}
        if name not in known:
            return S.TriggerGameActionResponse(status=S.TRIGGER_GAME_ACTION_STATUS_UNKNOWN_ACTION)
        if request.HasField("hold_ms") and request.hold_ms and not known[name][2]:
            return S.TriggerGameActionResponse(status=S.TRIGGER_GAME_ACTION_STATUS_HOLD_NOT_ALLOWED)
        self.sim.triggers.append(name)
        if name == "v_lights":
            self.sim.lights = not self.sim.lights
        elif name in ("v_lights_on", "v_lights_off"):
            self.sim.lights = name == "v_lights_on"
        elif name == "v_toggle_landing_system":
            self.sim.gear_down = not self.sim.gear_down
        print(f"[mock] action {name}", flush=True)
        return S.TriggerGameActionResponse(status=S.TRIGGER_GAME_ACTION_STATUS_OK)


async def serve(port: int, passphrase: str, interval: float, with_actions: bool = True,
                host: str = "127.0.0.1"):
    sim = Sim()
    server = grpc.aio.server()
    api_pb2_grpc.add_GameTelemetryServiceServicer_to_server(
        Service(sim, passphrase, interval, with_actions), server
    )
    bound = server.add_insecure_port(f"{host}:{port}")
    await server.start()
    return server, sim, bound


async def _main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=2942)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--passphrase", default="test")
    p.add_argument("--interval-ms", type=int, default=50)
    p.add_argument("--no-actions", action="store_true")
    a = p.parse_args()
    server, _sim, bound = await serve(a.port, a.passphrase, a.interval_ms / 1000,
                                      not a.no_actions, a.host)
    print(f"Mock game on {a.host}:{bound}, passphrase '{a.passphrase}'", flush=True)
    await server.wait_for_termination()


if __name__ == "__main__":
    asyncio.run(_main())
