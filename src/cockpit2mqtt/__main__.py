"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import logging
import logging.handlers
import pathlib
import signal
import sys

from . import __version__
from .config import default_config_dir, default_log_dir, load, resolve_passphrase

EXAMPLE = pathlib.Path(__file__).with_name("config.example.toml")


def setup_logging(verbose: bool, log_file: bool) -> pathlib.Path | None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    if sys.stderr is not None:  # pythonw.exe has no console
        h = logging.StreamHandler()
        h.setFormatter(fmt)
        root.addHandler(h)
    path = None
    if log_file:
        d = default_log_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / "cockpit2mqtt.log"
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    for noisy in ("grpc", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return path


def cmd_init(path: pathlib.Path | None) -> int:
    target = path or default_config_dir() / "config.toml"
    if target.exists():
        print(f"{target} already exists, not overwriting it.")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"Wrote {target}. Edit it, then run: cockpit2mqtt --check")
    return 0


async def _list_actions(cfg) -> int:
    import grpc

    from .proto import api_pb2, api_pb2_grpc

    passphrase = resolve_passphrase(cfg.game)
    if not passphrase:
        print("No passphrase configured.")
        return 2
    async with grpc.aio.insecure_channel(f"{cfg.game.host}:{cfg.game.port}") as ch:
        stub = api_pb2_grpc.GameTelemetryServiceStub(ch)
        md = (("authorization", f"Bearer {passphrase}"),)
        try:
            resp = await stub.ListTriggerableActions(
                api_pb2.ListTriggerableActionsRequest(), metadata=md, timeout=5
            )
        except grpc.aio.AioRpcError as err:
            print(f"Game: {err.code().name}: {err.details()}")
            return 1
    for a in sorted(resp.actions, key=lambda a: (a.category, a.action_name)):
        print(f"{a.category:<24} {a.action_name}{'  (holdable)' if a.holdable else ''}")
    print(f"{len(resp.actions)} actions")
    return 0


async def _check(cfg) -> int:
    import grpc
    import paho.mqtt.client as mqtt

    from .proto import api_pb2, api_pb2_grpc

    ok = True
    print(f"Config: {cfg.path or '(defaults)'}")
    passphrase = resolve_passphrase(cfg.game)
    print(f"Passphrase: {'found' if passphrase else 'MISSING'}")
    if passphrase:
        try:
            async with grpc.aio.insecure_channel(f"{cfg.game.host}:{cfg.game.port}") as ch:
                stub = api_pb2_grpc.GameTelemetryServiceStub(ch)
                md = (("authorization", f"Bearer {passphrase}"),)
                stream = stub.TelemetryStream(api_pb2.TelemetryStreamRequest(), metadata=md)
                frame = await asyncio.wait_for(stream.read(), 5)
                stream.cancel()
                print(f"Game: connected, frame {frame.header.sequence}")
        except grpc.aio.AioRpcError as err:
            print(f"Game: {err.code().name}: {err.details()} (is the game running with telemetry on?)")
        except (asyncio.TimeoutError, TimeoutError):
            print("Game: no frame within 5 s")

    m = cfg.mqtt
    result: dict = {}
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{m.client_id}_check")
    if m.username:
        c.username_pw_set(m.username, m.password or None)
    if m.tls:
        c.tls_set()
    c.on_connect = lambda c, u, f, rc, p: result.setdefault("rc", rc)
    try:
        c.connect(m.host, m.port, 10)
        c.loop_start()
        for _ in range(50):
            if "rc" in result:
                break
            await asyncio.sleep(0.1)
        c.loop_stop()
        rc = result.get("rc")
        if rc is not None and not rc.is_failure:
            print(f"MQTT: connected to {m.host}:{m.port}")
        else:
            print(f"MQTT: {rc or 'no answer'}")
            ok = False
        c.disconnect()
    except OSError as err:
        print(f"MQTT: {err}")
        ok = False
    return 0 if ok else 1


async def _remove(cfg) -> int:
    """Delete this bridge's device from Home Assistant (clears retained topics)."""
    import paho.mqtt.client as mqtt

    m, b = cfg.mqtt, cfg.bridge
    patterns = [f"{m.discovery_prefix}/+/{b.device_id}/+/config", f"{m.base_topic}/{b.device_id}/#"]
    found: set[str] = set()
    ready: dict = {}
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{m.client_id}_remove")
    if m.username:
        c.username_pw_set(m.username, m.password or None)
    if m.tls:
        c.tls_set()
    c.on_connect = lambda c, u, f, rc, p: ready.setdefault("rc", rc)
    c.on_message = lambda c, u, msg: found.add(msg.topic) if msg.retain and msg.payload else None
    c.connect(m.host, m.port, 10)
    c.loop_start()
    for _ in range(50):
        if "rc" in ready:
            break
        await asyncio.sleep(0.1)
    for p in patterns:
        c.subscribe(p)
    await asyncio.sleep(3)
    # Discovery first, so Home Assistant removes the entities before the state goes.
    for topic in sorted(found, key=lambda t: not t.startswith(m.discovery_prefix)):
        c.publish(topic, b"", qos=1, retain=True).wait_for_publish(5)
    c.loop_stop()
    c.disconnect()
    print(f"Removed {len(found)} retained topics for device {b.device_id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="cockpit2mqtt",
        description="Star Citizen game telemetry to MQTT / Home Assistant (unofficial).",
    )
    p.add_argument("-c", "--config", type=pathlib.Path, help="config file (TOML)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--no-log-file", action="store_true", help="log to the console only")
    p.add_argument("--init", action="store_true", help="write an example config and exit")
    p.add_argument("--check", action="store_true", help="test the game and MQTT connections")
    p.add_argument("--list-actions", action="store_true", help="list the game actions and exit")
    p.add_argument("--remove", action="store_true",
                   help="remove this device from Home Assistant and exit (stop the bridge first)")
    p.add_argument("--version", action="version", version=f"cockpit2mqtt {__version__}")
    args = p.parse_args(argv)

    if args.init:
        return cmd_init(args.config)

    cfg = load(args.config)
    if args.check:
        return asyncio.run(_check(cfg))
    if args.list_actions:
        return asyncio.run(_list_actions(cfg))
    if args.remove:
        return asyncio.run(_remove(cfg))

    log_path = setup_logging(args.verbose, not args.no_log_file)
    log = logging.getLogger("cockpit2mqtt")
    log.info("cockpit2mqtt %s starting (config: %s, log: %s)", __version__,
             cfg.path or "defaults", log_path or "console")

    from .bridge import Bridge

    bridge = Bridge(cfg)

    async def runner():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, bridge.stop)
            except (NotImplementedError, RuntimeError):
                pass  # Windows: Ctrl+C raises KeyboardInterrupt instead
        await bridge.run()

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass
    log.info("Stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
