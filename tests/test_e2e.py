"""End to end: mock game -> bridge -> local MQTT broker, and commands back."""

import asyncio
import json
import pathlib
import socket
import sys
import threading
import time

import paho.mqtt.client as mqtt
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))

from cockpit2mqtt.bridge import Bridge  # noqa: E402
from cockpit2mqtt.config import Config  # noqa: E402
from mock_game import serve  # noqa: E402

amqtt_broker = pytest.importorskip("amqtt.broker")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Listener:
    def __init__(self, port: int):
        self.msgs: dict[str, bytes] = {}
        self.lock = threading.Lock()
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="listener")
        self.c.on_message = self._on
        self.c.connect("127.0.0.1", port)
        self.c.subscribe("#")
        self.c.loop_start()

    def _on(self, c, u, m):
        with self.lock:
            self.msgs[m.topic] = m.payload

    def get(self, topic):
        with self.lock:
            return self.msgs.get(topic)

    def json(self, topic):
        v = self.get(topic)
        return json.loads(v) if v else None

    def stop(self):
        self.c.loop_stop()
        self.c.disconnect()


async def wait_for(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.1)
    return False


async def test_end_to_end(tmp_path):
    mport, gport = free_port(), free_port()
    broker = amqtt_broker.Broker(
        {
            "listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{mport}"}},
            "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}},
        }
    )
    await broker.start()
    server, sim, _ = await serve(gport, "secret", 0.05)

    cfg = Config()
    cfg.path = tmp_path / "config.toml"
    cfg.game.port = gport
    cfg.game.passphrase = "secret"
    cfg.mqtt.host, cfg.mqtt.port = "127.0.0.1", mport
    cfg.bridge.device_id = "testpc"
    cfg.mqtt.client_id = "testpc"
    cfg.bridge.update_interval = 0.5
    lis = Listener(mport)
    await asyncio.sleep(0.5)
    bridge = Bridge(cfg)
    task = asyncio.create_task(bridge.run())
    base = "cockpit2mqtt/testpc"
    try:
        assert await wait_for(lambda: lis.get(f"{base}/game") == b"online")
        assert await wait_for(lambda: lis.json(f"{base}/state") is not None)
        st = lis.json(f"{base}/state")
        assert st["vehicle"] == "Anvil Asgard"
        assert st["location"] == "Orison"

        assert await wait_for(
            lambda: lis.json("homeassistant/sensor/testpc/health/config") is not None
        )
        disc = lis.json("homeassistant/sensor/testpc/health/config")
        assert disc["unit_of_measurement"] == "%"
        assert disc["state_topic"] == f"{base}/state"
        assert await wait_for(
            lambda: lis.json("homeassistant/button/testpc/action_v_lights/config") is not None
        )
        # Discovery topics arrive in no fixed order; wait for each one before reading it.
        assert await wait_for(
            lambda: lis.json("homeassistant/switch/testpc/lights/config") is not None
        )
        assert lis.json("homeassistant/switch/testpc/lights/config")["command_topic"].endswith(
            "/switch/lights/set"
        )
        assert await wait_for(lambda: lis.json(f"{base}/attributes/location") is not None)
        assert lis.json(f"{base}/attributes/location")["hierarchy"][-1] == "Orison"

        # Button press.
        lis.c.publish(f"{base}/action", "v_toggle_landing_system")
        assert await wait_for(lambda: "v_toggle_landing_system" in sim.triggers)
        assert await wait_for(lambda: (lis.json(f"{base}/action_result") or {}).get("status") == "ok")

        # Switch: ON when off triggers once, ON again does nothing.
        lis.c.publish(f"{base}/switch/lights/set", "ON")
        assert await wait_for(lambda: sim.lights is True)
        assert await wait_for(lambda: lis.json(f"{base}/state")["vehicle_lights"] is True)
        n = sim.triggers.count("v_lights_on")
        lis.c.publish(f"{base}/switch/lights/set", "ON")
        await asyncio.sleep(0.8)
        assert sim.triggers.count("v_lights_on") == n

        # Off uses the explicit off action.
        lis.c.publish(f"{base}/switch/lights/set", "OFF")
        assert await wait_for(lambda: sim.lights is False)
        assert "v_lights_off" in sim.triggers

        # Dangerous buttons start disabled.
        assert await wait_for(
            lambda: lis.json("homeassistant/button/testpc/action_v_self_destruct/config") is not None
        )
        sd = lis.json("homeassistant/button/testpc/action_v_self_destruct/config")
        assert sd["enabled_by_default"] is False

        # Unknown action is refused by the bridge, not sent to the game.
        lis.c.publish(f"{base}/action", "v_not_a_real_action")
        assert await wait_for(
            lambda: (lis.json(f"{base}/action_result") or {}).get("status") == "unknown_action"
        )
        assert "v_not_a_real_action" not in sim.triggers

        # Hold on a holdable action works, on a normal one the game refuses.
        lis.c.publish(f"{base}/action", json.dumps({"action": "v_invoke_ping", "hold_ms": 800}))
        assert await wait_for(lambda: "v_invoke_ping" in sim.triggers)

        # Game goes away -> availability offline.
        await server.stop(0)
        assert await wait_for(lambda: lis.get(f"{base}/game") == b"offline", 20)
    finally:
        bridge.stop()
        await asyncio.wait_for(task, 10)
        lis.stop()
        try:
            await asyncio.wait_for(broker.shutdown(), 5)
        except (asyncio.TimeoutError, TimeoutError):
            pass  # amqtt sometimes hangs on shutdown
    assert (tmp_path / "actions.json").exists()
