# The real StarDeck keys in Home Assistant

[StarDeck](https://github.com/cig-oss/sc-stardeck-plugin) ships `deckview`, a development
tool that plays the Stream Deck app for the real plugin and draws its keys in a browser.
`deckview-kiosk.patch` adds two things so Home Assistant can show it in an iframe:

- `--demo off` starts on the live game instead of demo data;
- `?kiosk` in the URL shows only the deck, fitted to the frame, with editing disabled.

Every key is drawn by StarDeck itself: icons, gauges, flight instruments, blinking lamps,
the stale and death tints, and its automatic page switching. Presses go to the plugin,
which sends the game action, so it is player-controlled like a Stream Deck key.

## Build (Windows binary, from Linux)

```bash
git clone https://github.com/cig-oss/sc-stardeck-plugin && cd sc-stardeck-plugin/deckview
git apply ../../cockpit2mqtt/contrib/deckview/deckview-kiosk.patch
cargo zigbuild --release --target x86_64-pc-windows-gnu   # or `cargo build --release` on Windows
```

## Run on the gaming PC

1. Copy `%APPDATA%\Elgato\StreamDeck\Plugins\com.cloudimperiumgames.stardeck.sdPlugin` to
   `%LOCALAPPDATA%\cockpit2mqtt\deckview\`. The marketplace build's `manifest.json` is
   encrypted, so replace it with one from `cargo xtask generate` in the StarDeck repo
   (same version as the installed plugin).
2. Put `deckview.exe` and `start-deckview.ps1` in the same folder and run
   `start-deckview.ps1 -HostIp <PC LAN IP>`. Add a Startup shortcut to run it at login.
3. In Home Assistant add a Webpage card with
   `http://<PC LAN IP>:8642/?kiosk#StarDeck%20Plus%20XL` and aspect ratio `51%`.

Listening on the LAN lets anyone on your network press the keys. Keep it on a trusted
network, or use `127.0.0.1` and view it on the PC only.

The patch changes StarDeck source code, which is under the Star Citizen Developer Terms
and Licence. Unofficial and independent, not made or endorsed by CIG.
