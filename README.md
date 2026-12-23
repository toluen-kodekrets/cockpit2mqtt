# cockpit2mqtt

[![tests](https://github.com/toluen-kodekrets/cockpit2mqtt/actions/workflows/tests.yml/badge.svg)](https://github.com/toluen-kodekrets/cockpit2mqtt/actions/workflows/tests.yml)

**Unofficial** bridge that sends the live game telemetry of your own Star Citizen
client to MQTT, with [Home Assistant MQTT discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery).
Home Assistant gets a device with sensors for your character, ship, location and
contract, plus buttons and switches that trigger game actions.

![Home Assistant dashboard with a cockpit annunciator panel, pilot vitals, ship status, ship controls and quick actions](docs/showcase.png)

*Example Home Assistant dashboard. The annunciator panel uses
[annunciator-grid-card](https://github.com/Fallen-Hero/annunciator-grid-card).*

### Example: ESP32 display

<img src="docs/esp32-display.jpg" alt="Small ESP32 touch display showing the ship name, the number of active warnings and the annunciator lamps" width="480">

*The same entities on a small ESP32 desk display, showing the annunciator lamps
and the number of active warnings.*

It uses the official telemetry service that the game hosts on your PC
(`127.0.0.1:2942`), described in the [Star Citizen SDK](https://github.com/cig-oss/starcitizen-sdk).
It does not read game memory or files, other than the telemetry passphrase (from
`user.cfg` or your profile settings).

> This project is unofficial and independent. It is neither endorsed nor supported
> by Roberts Space Industries or Cloud Imperium Games.

```
Star Citizen ──gRPC 127.0.0.1:2942──▶ cockpit2mqtt (on the gaming PC) ──MQTT──▶ broker ──▶ Home Assistant
             ◀──── TriggerGameAction ───                                ◀── button / switch press ──
```

## What you get in Home Assistant

One device, *Star Citizen*, with about 100 entities. Many are disabled by default;
turn on the ones you want.

| Group | Entities (examples) |
|---|---|
| Game | Game state (menu, loading, in game), game connected, FPS, ping, shard |
| Player | Location, star system, jurisdiction, armistice zone, CrimeStat, aUEC balance, health, oxygen, food, hydration, body and outside temperature, locomotion, operator mode |
| Contract | Tracked contract, current objective, progress, end time |
| Vehicle | Vehicle, hull, shields (with faces as attributes), lights, doors, master mode, quantum drive state, destination, ETA and distance, landed, landing gear, speed, fuel, power per system, warnings (major, missile, per system) |
| Alerts | `normal` / `warning` / `danger` / `critical` for health, oxygen, body temperature, radiation and hydrogen fuel (quantum fuel and outside temperature start disabled), from the SDK field catalog's limits: the same as StarDeck's gauge colours |
| Events | `event.<device>_player_event`: `spawn`, `dead`, `downed`, `respawn`, `enter_seat`, `leave_seat` |
| Controls | One button per action that the game offers (about 190; a useful set is enabled, the rest start disabled), switches that show the real state (ship lights, landing gear, VTOL, doors, door locks, ship/shields/thrusters/weapons power, G-Safe, decoupled mode), and a *Last action* sensor with the result |

Self-destruct, eject, emergency exit and jettison cargo start disabled and have a
warning icon. Enable them yourself if you really want them on a dashboard.

While the game is not running, the game entities show as *unavailable*. Values that
do not apply right now (vehicle values while on foot) show as *unknown*, and so do values
the SDK field catalog marks as "no reading", such as altitude in space.

A change (landing gear, lights, quantum state, warnings, alerts, health, shields) reaches
Home Assistant within about a quarter of a second. Values that change all the time while
you move (speed, altitude, heading, heart rate, FPS) are sent once a second, so Home
Assistant is not flooded with 20 updates a second.

## Requirements

- Windows PC with Star Citizen (the bridge runs on the same PC as the game).
- Python 3.11 or newer: `winget install -e --id Python.Python.3.13 --scope user`
- An MQTT broker that Home Assistant uses (Mosquitto or EMQX app, or any other broker).

## Install

1. Download this repository (Code > Download ZIP) and unpack it.
2. In PowerShell, in the unpacked folder:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -EnableTelemetry -EnableActions
   ```

   This creates a virtual environment in `%LOCALAPPDATA%\cockpit2mqtt`, writes
   `%APPDATA%\cockpit2mqtt\config.toml`, adds a shortcut to your Startup folder and
   starts the bridge in the background.

   `-EnableTelemetry` turns the telemetry service on, unless it is already on in the
   game options (they are saved in your profile; the script then changes nothing, so
   other tools such as StarDeck keep their passphrase). Otherwise it adds these lines
   to the game's `user.cfg`, with a random passphrase (`-EnableActions` adds the last
   line):

   ```
   server.game.telemetry.enabled = 1
   server.game.telemetry.passphrase = <random>
   server.game.telemetry.trigger.actions.enabled = 1
   ```

   Without `-EnableTelemetry`, turn the service on in the game yourself:
   *Options > Comms, FOIP, VR & Head Tracking > Game Telemetry: Yes* (and
   *Game Telemetry Actions: Yes* for the controls). The bridge finds the passphrase
   by itself; you can also paste it (*Game Telemetry Passphrase*) into `passphrase`
   in the config.

3. Edit `%APPDATA%\cockpit2mqtt\config.toml` and set your broker under `[mqtt]`.
4. Test, then restart the bridge:

   ```powershell
   & "$env:LOCALAPPDATA\cockpit2mqtt\venv\Scripts\python.exe" -m cockpit2mqtt --check
   powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
   ```

The device appears in Home Assistant under *Settings > Devices & services > MQTT*.
To update, run the install script again from a newer copy. To remove, run it with
`-Uninstall` (stop the bridge, then run `cockpit2mqtt --remove` first if you also
want the device gone from Home Assistant).

## Configuration

See [`config.example.toml`](src/cockpit2mqtt/config.example.toml). The options:

| Option | Default | Meaning |
|---|---|---|
| `game.passphrase` | empty | Telemetry passphrase. Empty: read `server.game.telemetry.passphrase` from `user.cfg`, else the passphrase the game saved in your profile (`user\client\0\Profiles\default\attributes.xml`, read only). |
| `game.user_cfg` | auto | Path to `user.cfg`. |
| `mqtt.host`, `port`, `username`, `password`, `tls` | | Your broker. |
| `mqtt.base_topic` | `cockpit2mqtt` | Topic prefix. |
| `bridge.device_name` | `Star Citizen` | Device name in Home Assistant. |
| `bridge.min_interval` | `0.25` | A change goes out at once, at most once per this many seconds. |
| `bridge.update_interval` | `1.0` | Seconds between updates of values that change all the time (speed, altitude, heading, heart rate, FPS). |
| `bridge.actions` | `true` | Create buttons and switches for game actions. |
| `bridge.exclude` | `[]` | Entity keys to leave out, for example `["player_name", "uec_balance"]`. |

Secrets can also come from the environment: `C2M_GAME_PASSPHRASE`,
`C2M_MQTT_USERNAME`, `C2M_MQTT_PASSWORD`, `C2M_MQTT_HOST`.

Command line: `cockpit2mqtt [--config FILE] [--check] [--list-actions] [--remove] [--verbose]`.

## MQTT topics

With `base = cockpit2mqtt/<device_id>`:

| Topic | Direction | Payload |
|---|---|---|
| `base/status` | out, retained | `online` / `offline` (bridge, last will) |
| `base/game` | out, retained | `online` / `offline` (game telemetry) |
| `base/state` | out, retained | JSON with every value |
| `base/attributes/<name>` | out, retained | JSON attributes (location hierarchy, shield faces) |
| `base/event` | out | `{"event_type": "dead"}` |
| `base/actions` | out, retained | The actions the game offers |
| `base/action` | in | An action name, or `{"action": "v_invoke_ping", "hold_ms": 1500}` for holdable actions |
| `base/switch/<key>/set` | in | `ON` / `OFF`. Keys: `lights`, `landing_gear`, `vtol`, `doors`, `door_locks`, `power`, `shields_power`, `thrusters_power`, `weapons_power`, `gsafe`, `decoupled` |
| `base/action_result` | out, retained | `{"status": "ok", "action": "...", "message": ""}` |

## Stale data and death

Two states follow the rules of CIG's own [StarDeck](https://github.com/cig-oss/sc-stardeck-plugin)
plugin:

- **Telemetry stale** turns on when the frame number holds still for 5 seconds while you
  are in game (the game keeps re-sending its last frame). Sensors keep their last value,
  so grey them out in your dashboard while this is on.
- **Dead** turns on with the death event or when health drops to zero, and turns off on
  respawn, when health rises, when you leave the game, or after 30 seconds.

## Example dashboards

- [`examples/dashboard-showcase.yaml`](examples/dashboard-showcase.yaml): the dashboard in
  the screenshot above. Create a new dashboard, open the raw configuration editor and
  paste the file.
- [`examples/annunciator-card.yaml`](examples/annunciator-card.yaml): only the cockpit
  annunciator panel, as a manual card for any dashboard.

Both need [annunciator-grid-card](https://github.com/Fallen-Hero/annunciator-grid-card)
(HACS) and assume the default device name *Star Citizen*.

## StarDeck layouts

[StarDeck](https://github.com/cig-oss/sc-stardeck-plugin) is CIG's Stream Deck plugin.
`tools/stardeck_dashboard.py` turns its deck profiles into a Home Assistant dashboard:
every page (PILOT, SHIP, WEP, IFCS, SELF, SOCIAL, MINE, SALV, SCAN) becomes a view with the
deck's key grid, drawn with annunciator-grid-card, and an **Auto** view shows the page
that StarDeck would show for your seat and mode. Keys use StarDeck's labels and rules:
toggles light up when on, gauges colour at the catalog's low thresholds, everything greys
out while the telemetry is stale and turns red while you are dead, and destructive
actions need a long press.

Ready-made dashboards are in [`examples/stardeck/`](examples/stardeck/) for the
Stream Deck + XL, XL, MK.2 and +. To build another deck or change the device name:

```bash
git clone https://github.com/cig-oss/sc-stardeck-plugin
python tools/stardeck_dashboard.py --stardeck sc-stardeck-plugin --deck plus-xl > deck.yaml
python tools/stardeck_dashboard.py --stardeck sc-stardeck-plugin --deck plus-xl --list-entities
```

Create a dashboard with the URL `sc-stardeck`, open the raw configuration editor and
paste the file. `--list-entities` prints the entities it uses; enable the disabled ones
under the Star Citizen device (most buttons start disabled). The bridge also creates a
switch for every toggle in the SDK field catalog (`src/cockpit2mqtt/data/fields.toml`),
such as cruise control, ESP, speed limiter and the weapon pip settings.

### The real StarDeck graphics

To show StarDeck's own key art instead of annunciator lamps, use
[cockpit-kiosk](https://github.com/toluen-kodekrets/cockpit-kiosk): it runs your installed
StarDeck plugin on the gaming PC and shows its keys in a web page, which you can put in a
Webpage card.

## Known limitations

- **LOCK** (pitch/yaw lock) is not in the telemetry and has no game action, so the
  annunciator shows it as a dark placeholder.
- **Hydrogen fuel** can read 0 % while the engines are off
  ([SDK issue #25](https://github.com/cig-oss/starcitizen-sdk/issues/25)).
- **Quantum fuel** readings can be unreliable; the example dashboard leaves them out.
- The schemas follow the game version. After a patch, update the `.proto` files (see
  *Development*).

## Use game actions fairly

The [Star Citizen Developer Terms](LICENSE-RSI.txt) (section 4) say that **the player
controls each action**: a game action must come from a deliberate press by the player,
and an automatic update must never trigger a gameplay action. The game also limits
actions to non-combat ones and rate limits them.

So:

- Use the buttons and switches from a dashboard, a wall panel, a Stream Deck or a
  physical button that you press.
- **Do not** call them from automations, scripts on a timer or anything that reacts
  to telemetry. Turning your room lights red when shields drop is fine; lowering the
  landing gear because the altitude dropped is not.

The bridge helps: it ignores retained command messages, refuses actions that the game
does not list, and limits the rate (`action_min_interval_ms`, `actions_per_second`).
Set `bridge.actions = false` if you only want the sensors.

## Data and privacy

- The bridge reads telemetry from the game on your PC and sends it only to the MQTT
  broker you configure. It sends nothing anywhere else and does not log telemetry
  values.
- Keep the broker on your own network. The data includes your player handle, your
  location and your aUEC balance; leave them out with `bridge.exclude` if you like.
- The game's telemetry connection is not encrypted. Keep *Local Services Access* on
  *Local Only*; the bridge runs on the same PC and does not need more.
- The log file is `%LOCALAPPDATA%\cockpit2mqtt\cockpit2mqtt.log` (connection events
  and actions only). Delete that folder and `%APPDATA%\cockpit2mqtt` to remove all data.

Questions and problems: [GitHub issues](https://github.com/toluen-kodekrets/cockpit2mqtt/issues).

## Ideas

- Flash the room lights when `event.star_citizen_player_event` fires `dead`.
- Dim the lights while *Quantum drive* is `traveling`.
- A dashboard with location, contract and ship status on a tablet next to your desk,
  with buttons for ship lights and landing gear.

## Development

```bash
pip install -e ".[dev]"
pytest                                  # unit tests and an end-to-end test with a local broker
python tools/mock_game.py --passphrase test   # a fake game on 127.0.0.1:2942
python tools/gen_proto.py               # regenerate after copying new .proto files into proto/
```

The schemas can change with every game patch. When a new SDK release comes out, copy
its `.proto` files into `proto/`, run `tools/gen_proto.py`, update `NOTICE.md` and
check `entities.py` against the changes.

## License

The bridge code is MIT licensed ([`LICENSE`](LICENSE)). The `.proto` schemas and the
Python code generated from them come from the Star Citizen SDK and are under the Star
Citizen Developer Terms and Licence ([`LICENSE-RSI.txt`](LICENSE-RSI.txt)); see
[`NOTICE.md`](NOTICE.md). Free, non-commercial use only.

Star Citizen is a trademark of Cloud Imperium Games.
