"""The bridge: game telemetry (gRPC) in, MQTT out, commands back to the game."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

import grpc

from .config import Config, find_user_cfg, resolve_passphrase
from .entities import SWITCHES, Memory, extract, significant_change
from .mqtt import HaMqtt
from .proto import api_pb2, api_pb2_grpc
from .trackers import STALE_AFTER, LifeTracker, StaleTracker

log = logging.getLogger(__name__)

STATUS_PREFIX = "TRIGGER_GAME_ACTION_STATUS_"
FRAME_TIMEOUT = 10.0  # seconds without a frame before we reconnect
HEARTBEAT = 60.0  # resend the full state at least this often


class Bridge:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.loop: asyncio.AbstractEventLoop | None = None
        self.mqtt = HaMqtt(cfg, self._command_from_thread)
        self.stub: api_pb2_grpc.GameTelemetryServiceStub | None = None
        self.metadata: tuple[tuple[str, str], ...] = ()
        self.state: dict[str, Any] = {}
        self.actions: dict[str, dict[str, Any]] = {}
        self._last_trigger: dict[str, float] = {}
        self._recent: deque[float] = deque()
        self._stop = asyncio.Event()
        self._cache = cfg.state_dir / "actions.json"

    # ── Lifecycle ────────────────────────────────────────────────────────────

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        cached = self._load_cache()
        if cached:
            self.mqtt.set_actions(cached, known={a["action_name"] for a in cached})
            self.actions = {a["action_name"]: a for a in cached}
        self.mqtt.start()
        backoff = 2.0
        warned_no_pass = False
        try:
            while not self._stop.is_set():
                passphrase = resolve_passphrase(self.cfg.game)
                if not passphrase:
                    if not warned_no_pass:
                        where = find_user_cfg(self.cfg.game)
                        log.warning(
                            "No telemetry passphrase. Set [game] passphrase in the config, "
                            "or server.game.telemetry.passphrase in user.cfg (%s).",
                            where or "not found",
                        )
                        warned_no_pass = True
                    await self._sleep(15)
                    continue
                warned_no_pass = False
                try:
                    await self._session(passphrase)
                    backoff = 2.0
                except grpc.aio.AioRpcError as err:
                    code = err.code()
                    if code == grpc.StatusCode.UNAUTHENTICATED:
                        log.error("The game refused the passphrase. Copy it from the game again.")
                        backoff = 30.0
                    elif code == grpc.StatusCode.UNAVAILABLE:
                        log.debug("Game not reachable: %s", err.details())
                        backoff = min(backoff * 1.5, 15.0)
                    elif code == grpc.StatusCode.RESOURCE_EXHAUSTED:
                        backoff = 5.0
                    else:
                        log.warning("Telemetry stream ended: %s %s", code.name, err.details())
                        backoff = 5.0
                except (asyncio.TimeoutError, TimeoutError):
                    log.warning("No telemetry frames for %.0f s, reconnecting", FRAME_TIMEOUT)
                    backoff = 2.0
                finally:
                    self.stub = None
                    self.mqtt.set_game(False)
                await self._sleep(backoff)
        finally:
            self.mqtt.stop()

    def stop(self) -> None:
        self._stop.set()

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), seconds)
        except (asyncio.TimeoutError, TimeoutError):
            pass

    # ── Telemetry session ────────────────────────────────────────────────────

    async def _session(self, passphrase: str) -> None:
        g = self.cfg.game
        target = f"{g.host}:{g.port}"
        async with grpc.aio.insecure_channel(target) as channel:
            stub = api_pb2_grpc.GameTelemetryServiceStub(channel)
            md = (("authorization", f"Bearer {passphrase}"),)
            stream = stub.TelemetryStream(api_pb2.TelemetryStreamRequest(), metadata=md)
            mem = Memory()
            stale, life = StaleTracker(), LifeTracker()
            last_pub = 0.0
            last_full = 0.0
            published: dict[str, Any] | None = None
            last_frame = time.monotonic()
            first = True
            while not self._stop.is_set():
                try:
                    frame = await asyncio.wait_for(stream.read(), STALE_AFTER)
                except (asyncio.TimeoutError, TimeoutError):
                    now = time.monotonic()
                    if now - last_frame >= FRAME_TIMEOUT:
                        raise
                    if self.state and not self.state.get("stale"):
                        in_play = self._in_play(self.state)
                        if stale.tick(in_play, now):
                            self.state = {**self.state, "stale": True}
                            self.mqtt.publish_state(self.state, {})
                    continue
                last_frame = time.monotonic()
                if frame is grpc.aio.EOF:
                    log.info("The game closed the telemetry stream")
                    return
                if first:
                    first = False
                    self.stub, self.metadata = stub, md
                    log.info("Connected to the game at %s", target)
                    self.mqtt.set_game(True)
                    asyncio.create_task(self._refresh_actions())
                state, attrs, events = extract(frame, mem)
                now = time.monotonic()
                in_play = self._in_play(state)
                seq = frame.header.sequence if frame.HasField("header") else None
                state["stale"] = stale.observe(seq, in_play, now)
                state["dead"] = life.observe(
                    events, state.get("health"), bool(state.get("player_present")), now
                )
                self.state = state
                for ev in events:
                    self.mqtt.publish_event(ev)
                # A real change goes out at once (rate limited); a change held back by the
                # limit is still a change on the next frame, so it goes out 50 ms later.
                since = now - last_pub
                if (
                    since >= self.cfg.bridge.update_interval
                    or (since >= self.cfg.bridge.min_interval
                        and significant_change(published, state))
                ):
                    force = now - last_full >= HEARTBEAT
                    self.mqtt.publish_state(state, attrs, force=force)
                    published = state
                    last_pub = now
                    if force:
                        last_full = now

    @staticmethod
    def _in_play(state: dict[str, Any]) -> bool:
        return state.get("game_state") == "in_game" and not state.get("menu_open")

    async def _refresh_actions(self) -> None:
        if not self.cfg.bridge.actions or self.stub is None:
            return
        try:
            resp = await self.stub.ListTriggerableActions(
                api_pb2.ListTriggerableActionsRequest(), metadata=self.metadata, timeout=5
            )
        except grpc.aio.AioRpcError as err:
            log.warning("Could not list game actions: %s %s", err.code().name, err.details())
            return
        actions = [
            {"action_name": a.action_name, "category": a.category, "holdable": a.holdable}
            for a in resp.actions
        ]
        log.info("The game offers %d actions", len(actions))
        if not actions:
            log.info("No actions: turn on Game Telemetry Actions in the game options to use them")
        self.actions = {a["action_name"]: a for a in actions}
        self.mqtt.set_actions(actions)
        self._save_cache(actions)

    # ── Commands ─────────────────────────────────────────────────────────────

    def _command_from_thread(self, topic: str, payload: bytes) -> None:
        if self.loop is None:
            return
        self.loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self._command(topic, payload))
        )

    async def _command(self, topic: str, payload: bytes) -> None:
        text = payload.decode("utf-8", errors="replace").strip()
        if not self.cfg.bridge.actions:
            log.warning("Ignored command on %s: actions are off in the config", topic)
            return
        if topic == self.mqtt.t_action:
            hold_ms = None
            name = text
            if text.startswith("{"):
                try:
                    data = json.loads(text)
                    name = str(data.get("action", ""))
                    hold_ms = int(data["hold_ms"]) if data.get("hold_ms") else None
                except (ValueError, TypeError, KeyError):
                    self.mqtt.publish_result(text, "bad_request", "Payload is not valid JSON")
                    return
            await self.trigger(name, hold_ms)
            return
        prefix = f"{self.mqtt.t_switch}/"
        if topic.startswith(prefix) and topic.endswith("/set"):
            key = topic[len(prefix):-len("/set")]
            sw = SWITCHES.get(key)
            if sw is None:
                return
            want_on = text.upper() in ("ON", "1", "TRUE")
            current = sw.is_on(self.state.get(sw.state_key))
            if current is not None and current == want_on:
                log.info("%s is already %s", key, "on" if want_on else "off")
                return
            direct = sw.on if want_on else sw.off
            known = self.actions or {}
            if direct and (not known or direct in known):
                await self.trigger(direct)
            elif sw.toggle and current is not None:
                await self.trigger(sw.toggle)
            else:
                self.mqtt.publish_result(key, "not_available", "No action for this switch now")

    def _rate_ok(self, name: str) -> str | None:
        now = time.monotonic()
        min_gap = self.cfg.bridge.action_min_interval_ms / 1000
        if now - self._last_trigger.get(name, 0) < min_gap:
            return "Same action pressed too fast"
        while self._recent and now - self._recent[0] > 1.0:
            self._recent.popleft()
        if len(self._recent) >= self.cfg.bridge.actions_per_second:
            return "Too many actions per second"
        self._last_trigger[name] = now
        self._recent.append(now)
        return None

    async def trigger(self, name: str, hold_ms: int | None = None) -> str:
        if not name:
            return "bad_request"
        if self.actions and name not in self.actions:
            self.mqtt.publish_result(name, "unknown_action", "The game does not offer this action")
            return "unknown_action"
        if self.stub is None:
            self.mqtt.publish_result(name, "not_connected", "The game is not connected")
            return "not_connected"
        why = self._rate_ok(name)
        if why:
            log.info("Rate limited %s: %s", name, why)
            self.mqtt.publish_result(name, "rate_limited", why)
            return "rate_limited"
        req = api_pb2.TriggerGameActionRequest(action_name=name)
        if hold_ms:
            req.hold_ms = max(0, min(int(hold_ms), 10_000))
        try:
            resp = await self.stub.TriggerGameAction(req, metadata=self.metadata, timeout=3)
        except grpc.aio.AioRpcError as err:
            log.warning("Action %s failed: %s %s", name, err.code().name, err.details())
            self.mqtt.publish_result(name, "error", f"{err.code().name}: {err.details()}")
            return "error"
        status = api_pb2.TriggerGameActionStatus.Name(resp.status).removeprefix(STATUS_PREFIX).lower()
        log.info("Action %s -> %s %s", name, status, resp.message)
        self.mqtt.publish_result(name, status, resp.message)
        return status

    # ── Action cache (keeps buttons stable while the game is off) ────────────

    def _load_cache(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self._cache.read_text(encoding="utf-8"))
            return [a for a in data if isinstance(a, dict) and a.get("action_name")]
        except (OSError, ValueError):
            return []

    def _save_cache(self, actions: list[dict[str, Any]]) -> None:
        try:
            self._cache.parent.mkdir(parents=True, exist_ok=True)
            self._cache.write_text(json.dumps(actions, indent=1), encoding="utf-8")
        except OSError as err:
            log.debug("Could not save action cache: %s", err)
