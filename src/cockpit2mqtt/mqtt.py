"""MQTT client with Home Assistant discovery."""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from typing import Any, Callable, Iterable

import paho.mqtt.client as mqtt

from . import __version__
from .config import Config
from .entities import ENTITIES, EVENT_TYPES, SWITCHES, Entity

log = logging.getLogger(__name__)

ONLINE, OFFLINE = "online", "offline"


def pretty_action(name: str) -> str:
    n = name.removeprefix("v_").removeprefix("pc_").replace("_", " ").strip()
    return n[:1].upper() + n[1:]


class HaMqtt:
    """Publishes state and discovery; hands commands to a callback."""

    def __init__(self, cfg: Config, on_command: Callable[[str, bytes], None]):
        self.cfg = cfg
        self.on_command = on_command
        m, b = cfg.mqtt, cfg.bridge
        self.base = f"{m.base_topic}/{b.device_id}"
        self.t_status = f"{self.base}/status"
        self.t_game = f"{self.base}/game"
        self.t_state = f"{self.base}/state"
        self.t_event = f"{self.base}/event"
        self.t_action = f"{self.base}/action"
        self.t_result = f"{self.base}/action_result"
        self.t_actions = f"{self.base}/actions"
        self.t_switch = f"{self.base}/switch"
        self.exclude = set(b.exclude)
        self.connected = threading.Event()
        self._game_online = False
        self._actions: list[dict[str, Any]] = []
        self._published_actions: set[str] = set()
        self._last_state: str | None = None
        self._last_attrs: dict[str, str] = {}

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=m.client_id,
            protocol=mqtt.MQTTv311,
        )
        if m.username:
            self.client.username_pw_set(m.username, m.password or None)
        if m.tls:
            self.client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        self.client.will_set(self.t_status, OFFLINE, qos=1, retain=True)
        self.client.reconnect_delay_set(min_delay=2, max_delay=60)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    # ── Connection ───────────────────────────────────────────────────────────

    def start(self) -> None:
        m = self.cfg.mqtt
        log.info("Connecting to MQTT broker %s:%s", m.host, m.port)
        self.client.connect_async(m.host, m.port, keepalive=30)
        self.client.loop_start()

    def stop(self) -> None:
        try:
            self.set_game(False)
            self.client.publish(self.t_status, OFFLINE, qos=1, retain=True).wait_for_publish(2)
        except Exception:  # noqa: BLE001 - best effort on shutdown
            pass
        self.client.disconnect()
        self.client.loop_stop()

    def _on_connect(self, client, userdata, flags, reason, props):
        if reason.is_failure:
            log.error("MQTT connection refused: %s", reason)
            return
        log.info("Connected to MQTT broker")
        self.connected.set()
        client.subscribe(
            [
                (self.t_action, 1),
                (f"{self.t_switch}/+/set", 1),
                (f"{self.cfg.mqtt.discovery_prefix}/status", 1),
            ]
        )
        self.publish_all()

    def _on_disconnect(self, client, userdata, flags, reason, props):
        self.connected.clear()
        if reason != 0:
            log.warning("MQTT connection lost (%s), reconnecting", reason)

    def _on_message(self, client, userdata, msg):
        if msg.topic == f"{self.cfg.mqtt.discovery_prefix}/status":
            if msg.payload == b"online":
                log.info("Home Assistant came online, sending discovery again")
                # Give HA a moment to subscribe before we resend everything.
                threading.Timer(2.0, self.publish_all).start()
            return
        if msg.retain:
            # Never replay an old command. A game action must come from a
            # deliberate press, not from a message the broker kept.
            log.warning("Ignored retained command on %s", msg.topic)
            return
        try:
            self.on_command(msg.topic, msg.payload)
        except Exception:  # noqa: BLE001
            log.exception("Command handler failed")

    # ── Publishing helpers ───────────────────────────────────────────────────

    def _pub(self, topic: str, payload: Any, retain: bool = False, qos: int = 0) -> None:
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        self.client.publish(topic, payload, qos=qos, retain=retain)

    def _device(self) -> dict[str, Any]:
        b = self.cfg.bridge
        return {
            "identifiers": [b.device_id],
            "name": b.device_name,
            "manufacturer": "cockpit2mqtt (unofficial)",
            "model": "Game telemetry bridge",
            "sw_version": __version__,
        }

    def _availability(self, game: bool = True) -> dict[str, Any]:
        items = [{"topic": self.t_status}]
        if game:
            items.append({"topic": self.t_game})
        return {"availability": items, "availability_mode": "all"}

    def _origin(self) -> dict[str, Any]:
        return {
            "name": "cockpit2mqtt",
            "sw_version": __version__,
            "support_url": "https://github.com/toluen-kodekrets/cockpit2mqtt",
        }

    def _disc_topic(self, platform: str, key: str) -> str:
        return f"{self.cfg.mqtt.discovery_prefix}/{platform}/{self.cfg.bridge.device_id}/{key}/config"

    def _entity_config(self, e: Entity) -> dict[str, Any]:
        uid = f"{self.cfg.bridge.device_id}_{e.key}"
        # A JSON null renders as "None", which Home Assistant shows as unknown.
        tpl = f"{{{{ value_json.{e.key} }}}}"
        if e.platform == "binary_sensor":
            tpl = (
                f"{{% if value_json.{e.key} is none %}}None"
                f"{{% elif value_json.{e.key} %}}ON{{% else %}}OFF{{% endif %}}"
            )
        cfg: dict[str, Any] = {
            "name": e.name,
            "unique_id": uid,
            "state_topic": self.t_state,
            "value_template": tpl,
            "device": self._device(),
            "origin": self._origin(),
            **self._availability(),
        }
        if e.icon:
            cfg["icon"] = e.icon
        if not e.enabled:
            cfg["enabled_by_default"] = False
        if e.attributes:
            cfg["json_attributes_topic"] = f"{self.base}/attributes/{e.attributes}"
        cfg.update(e.extra)
        return cfg

    # ── Discovery ────────────────────────────────────────────────────────────

    def publish_all(self) -> None:
        if not self.connected.is_set():
            return
        self._pub(self.t_status, ONLINE, retain=True, qos=1)
        self._pub(self.t_game, ONLINE if self._game_online else OFFLINE, retain=True, qos=1)
        for e in ENTITIES:
            topic = self._disc_topic(e.platform, e.key)
            if e.key in self.exclude:
                self._pub(topic, "", retain=True)
                continue
            self._pub(topic, self._entity_config(e), retain=True)

        # Bridge-level entities: they stay available while the game is off.
        self._pub(
            self._disc_topic("binary_sensor", "game_connected"),
            {
                "name": "Game connected",
                "unique_id": f"{self.cfg.bridge.device_id}_game_connected",
                "state_topic": self.t_game,
                "payload_on": ONLINE,
                "payload_off": OFFLINE,
                "device_class": "connectivity",
                "entity_category": "diagnostic",
                "device": self._device(),
                "origin": self._origin(),
                **self._availability(game=False),
            },
            retain=True,
        )
        self._pub(
            self._disc_topic("event", "game_event"),
            {
                "name": "Player event",
                "unique_id": f"{self.cfg.bridge.device_id}_game_event",
                "state_topic": self.t_event,
                "event_types": EVENT_TYPES,
                "icon": "mdi:account-alert",
                "device": self._device(),
                "origin": self._origin(),
                **self._availability(game=False),
            },
            retain=True,
        )
        self._publish_action_entities()
        if self._last_state is not None:
            self._pub(self.t_state, self._last_state, retain=True)
        for name, payload in self._last_attrs.items():
            self._pub(f"{self.base}/attributes/{name}", payload, retain=True)

    def _publish_action_entities(self) -> None:
        dev = self.cfg.bridge.device_id
        enabled = self.cfg.bridge.actions
        names = {a["action_name"] for a in self._actions} if enabled else set()

        self._pub(
            self._disc_topic("sensor", "action_result"),
            {
                "name": "Last action",
                "unique_id": f"{dev}_action_result",
                "state_topic": self.t_result,
                "value_template": "{{ value_json.status }}",
                "json_attributes_topic": self.t_result,
                "icon": "mdi:gesture-tap-button",
                "entity_category": "diagnostic",
                "device": self._device(),
                "origin": self._origin(),
                **self._availability(game=False),
            }
            if enabled
            else "",
            retain=True,
        )

        for a in self._actions if enabled else []:
            name = a["action_name"]
            cat = a.get("category") or ""
            cfg = {
                "name": pretty_action(name),
                "unique_id": f"{dev}_action_{name}",
                "command_topic": self.t_action,
                "payload_press": name,
                "icon": "mdi:gesture-tap",
                "device": self._device(),
                "origin": self._origin(),
                **self._availability(),
            }
            if cat:
                cfg["json_attributes_topic"] = f"{self.base}/attributes/action_{name}"
                self._pub(
                    f"{self.base}/attributes/action_{name}",
                    {"action": name, "category": cat, "holdable": bool(a.get("holdable"))},
                    retain=True,
                )
            self._pub(self._disc_topic("button", f"action_{name}"), cfg, retain=True)

        # Remove buttons for actions that the game no longer offers.
        for gone in self._published_actions - names:
            if self._actions or not enabled:
                self._pub(self._disc_topic("button", f"action_{gone}"), "", retain=True)
        if self._actions or not enabled:
            self._published_actions = set(names)

        for key, (state_key, candidates, _on, title, icon) in SWITCHES.items():
            action = next((c for c in candidates if c in names), None)
            topic = self._disc_topic("switch", key)
            if not action:
                if self._actions or not enabled:
                    self._pub(topic, "", retain=True)
                continue
            tpl = (
                f"{{% set v = value_json.{state_key} %}}"
                "{% if v is none %}None"
                + (
                    "{% elif v in ['deployed', 'deploying'] %}ON"
                    if key == "landing_gear"
                    else "{% elif v %}ON"
                )
                + "{% else %}OFF{% endif %}"
            )
            self._pub(
                topic,
                {
                    "name": title,
                    "unique_id": f"{dev}_switch_{key}",
                    "state_topic": self.t_state,
                    "value_template": tpl,
                    "command_topic": f"{self.t_switch}/{key}/set",
                    "icon": icon,
                    "device": self._device(),
                    "origin": self._origin(),
                    **self._availability(),
                },
                retain=True,
            )

    def set_actions(self, actions: Iterable[dict[str, Any]], known: set[str] | None = None) -> None:
        self._actions = sorted(actions, key=lambda a: (a.get("category", ""), a["action_name"]))
        if known is not None:
            self._published_actions |= known
        self._pub(self.t_actions, self._actions, retain=True)
        if self.connected.is_set():
            self._publish_action_entities()

    @property
    def published_actions(self) -> set[str]:
        return set(self._published_actions)

    # ── Runtime publishing ───────────────────────────────────────────────────

    def set_game(self, online: bool) -> None:
        if online == self._game_online:
            return
        self._game_online = online
        log.info("Game telemetry %s", "connected" if online else "disconnected")
        self._pub(self.t_game, ONLINE if online else OFFLINE, retain=True, qos=1)

    def publish_state(self, state: dict[str, Any], attrs: dict[str, Any], force: bool = False) -> bool:
        clean = {k: v for k, v in state.items() if k not in self.exclude}
        payload = json.dumps(clean, separators=(",", ":"), ensure_ascii=False, sort_keys=True)
        sent = False
        if force or payload != self._last_state:
            self._last_state = payload
            self._pub(self.t_state, payload, retain=True)
            sent = True
        for name, value in attrs.items():
            p = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
            if self._last_attrs.get(name) != p:
                self._last_attrs[name] = p
                self._pub(f"{self.base}/attributes/{name}", p, retain=True)
        return sent

    def publish_event(self, event_type: str) -> None:
        log.info("Event: %s", event_type)
        self._pub(self.t_event, {"event_type": event_type})

    def publish_result(self, action: str, status: str, message: str = "") -> None:
        self._pub(
            self.t_result,
            {"status": status, "action": action, "message": message, "time": time.time()},
            retain=True,
        )
