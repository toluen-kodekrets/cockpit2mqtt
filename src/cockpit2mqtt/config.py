"""Configuration: a TOML file, with environment variables for secrets."""

from __future__ import annotations

import os
import pathlib
import re
import socket
import sys
import tomllib
from dataclasses import dataclass, field

APP = "cockpit2mqtt"

# Where the game usually keeps user.cfg. The first file that exists wins.
USER_CFG_CANDIDATES = [
    r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user.cfg",
    r"C:\Program Files\Roberts Space Industries\StarCitizen\PTU\user.cfg",
    r"D:\Roberts Space Industries\StarCitizen\LIVE\user.cfg",
    r"D:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user.cfg",
]


def default_config_dir() -> pathlib.Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(pathlib.Path.home() / "AppData" / "Roaming")
        return pathlib.Path(base) / APP
    base = os.environ.get("XDG_CONFIG_HOME") or str(pathlib.Path.home() / ".config")
    return pathlib.Path(base) / APP


def default_log_dir() -> pathlib.Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
        return pathlib.Path(base) / APP
    base = os.environ.get("XDG_STATE_HOME") or str(pathlib.Path.home() / ".local" / "state")
    return pathlib.Path(base) / APP


@dataclass
class GameConfig:
    host: str = "127.0.0.1"
    port: int = 2942
    passphrase: str = ""
    # Path to user.cfg. Used to read the passphrase when `passphrase` is empty.
    user_cfg: str = ""


@dataclass
class MqttConfig:
    host: str = "homeassistant.local"
    port: int = 1883
    username: str = ""
    password: str = ""
    tls: bool = False
    client_id: str = ""
    discovery_prefix: str = "homeassistant"
    base_topic: str = APP


@dataclass
class BridgeConfig:
    # Unique id of this bridge. Becomes the device id in Home Assistant.
    device_id: str = ""
    device_name: str = "Star Citizen"
    # A change (gear, lights, quantum, warnings, alerts, health...) goes out at once, at most
    # once per min_interval seconds. Values that change all the time while you move (speed,
    # altitude, heading, heart rate, FPS...) go out every update_interval seconds.
    min_interval: float = 0.25
    update_interval: float = 1.0
    # Let Home Assistant buttons and switches trigger game actions.
    actions: bool = True
    # Minimum milliseconds between two triggers of the same action.
    action_min_interval_ms: int = 300
    # Maximum number of triggered actions per second, all actions together.
    actions_per_second: int = 4
    # Entity keys to leave out, for example ["player_name", "uec_balance"].
    exclude: list[str] = field(default_factory=list)


@dataclass
class Config:
    game: GameConfig = field(default_factory=GameConfig)
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    bridge: BridgeConfig = field(default_factory=BridgeConfig)
    path: pathlib.Path | None = None

    @property
    def state_dir(self) -> pathlib.Path:
        return (self.path.parent if self.path else default_config_dir())


def _apply(dc, values: dict, section: str) -> None:
    for key, value in values.items():
        if not hasattr(dc, key):
            raise ValueError(f"Unknown option [{section}] {key}")
        setattr(dc, key, value)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_") or "pc"


def load(path: pathlib.Path | None) -> Config:
    cfg = Config()
    if path is None:
        candidate = default_config_dir() / "config.toml"
        path = candidate if candidate.exists() else None
    if path is not None:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
        _apply(cfg.game, data.get("game", {}), "game")
        _apply(cfg.mqtt, data.get("mqtt", {}), "mqtt")
        _apply(cfg.bridge, data.get("bridge", {}), "bridge")
        cfg.path = pathlib.Path(path)

    # Secrets can come from the environment instead of the file.
    cfg.game.passphrase = os.environ.get("C2M_GAME_PASSPHRASE", cfg.game.passphrase)
    cfg.mqtt.username = os.environ.get("C2M_MQTT_USERNAME", cfg.mqtt.username)
    cfg.mqtt.password = os.environ.get("C2M_MQTT_PASSWORD", cfg.mqtt.password)
    cfg.mqtt.host = os.environ.get("C2M_MQTT_HOST", cfg.mqtt.host)

    if not cfg.bridge.device_id:
        cfg.bridge.device_id = f"{APP}_{_slug(socket.gethostname())}"
    cfg.bridge.device_id = _slug(cfg.bridge.device_id)
    if not cfg.mqtt.client_id:
        cfg.mqtt.client_id = cfg.bridge.device_id
    cfg.mqtt.base_topic = cfg.mqtt.base_topic.strip("/")
    cfg.bridge.update_interval = max(0.5, float(cfg.bridge.update_interval))
    cfg.bridge.min_interval = min(max(0.1, float(cfg.bridge.min_interval)), cfg.bridge.update_interval)
    return cfg


_PASS_RE = re.compile(r"^\s*server\.game\.telemetry\.passphrase\s*=?\s*(.*?)\s*$", re.IGNORECASE)


def find_user_cfg(cfg: GameConfig) -> pathlib.Path | None:
    candidates = [cfg.user_cfg] if cfg.user_cfg else USER_CFG_CANDIDATES
    for c in candidates:
        p = pathlib.Path(c)
        if p.is_file():
            return p
    return None


def passphrase_from_user_cfg(cfg: GameConfig) -> str:
    """Read server.game.telemetry.passphrase from user.cfg, if it is there."""
    p = find_user_cfg(cfg)
    if p is None:
        return ""
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        m = _PASS_RE.match(line)
        if m and m.group(1):
            return m.group(1).strip().strip('"')
    return ""


def resolve_passphrase(cfg: GameConfig) -> str:
    """Config first, then user.cfg, then the passphrase the game saved in the profile."""
    return cfg.passphrase or passphrase_from_user_cfg(cfg) or passphrase_from_profile(cfg)


def profile_attributes(cfg: GameConfig) -> pathlib.Path | None:
    """attributes.xml of the default profile, next to user.cfg."""
    candidates = [cfg.user_cfg] if cfg.user_cfg else USER_CFG_CANDIDATES
    for c in candidates:
        p = pathlib.Path(c).parent / "user" / "client" / "0" / "Profiles" / "default" / "attributes.xml"
        if p.is_file():
            return p
    return None


def passphrase_from_profile(cfg: GameConfig) -> str:
    """Read GameTelemetryPassphrase, which the game saves when it makes a passphrase.

    This only reads the player's own settings file. It lets the bridge follow the
    passphrase that the game options show, also after the player regenerates it.
    """
    import xml.etree.ElementTree as ET

    p = profile_attributes(cfg)
    if p is None:
        return ""
    try:
        root = ET.parse(p).getroot()
    except (OSError, ET.ParseError):
        return ""
    for attr in root.iter("Attr"):
        if attr.get("name") == "GameTelemetryPassphrase":
            return (attr.get("value") or "").strip()
    return ""
