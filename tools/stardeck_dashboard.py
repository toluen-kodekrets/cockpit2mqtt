"""Turn a StarDeck deck profile into a Home Assistant dashboard for cockpit2mqtt.

StarDeck is CIG's Stream Deck plugin (https://github.com/cig-oss/sc-stardeck-plugin). Its
deck profiles (``profiles/<deck>.toml``) lay out keys and dials per page: PILOT, SHIP, WEP,
IFCS, SELF, SOCIAL, MINE, SALV and SCAN. This tool reads one profile and its key labels
(``assets.toml``) and writes a Lovelace dashboard:

* one view per page, each page drawn as an ``annunciator-grid-card`` with the deck's
  key grid (https://github.com/Fallen-Hero/annunciator-grid-card, install it from HACS),
  plus tiles for the dials;
* an ``Auto`` view that shows the page StarDeck would show: the PILOT page in the pilot
  seat, SHIP in a crew seat, WEP in a gunner seat, SELF on foot or in EVA, and MINE, SALV
  or SCAN in those operator modes.

Keys follow StarDeck's rules: annunciators blink like the cockpit lamps, toggles light up
when the system is on, gauges colour at the catalog's low thresholds, every key greys out
while the telemetry is stale and turns red while you are dead. Destructive actions need a
long press, like StarDeck's hold-to-confirm.

Usage:
    git clone https://github.com/cig-oss/sc-stardeck-plugin
    python tools/stardeck_dashboard.py --stardeck sc-stardeck-plugin --deck plus-xl > dash.yaml
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cockpit2mqtt import catalog  # noqa: E402
from cockpit2mqtt.entities import DANGEROUS_ACTIONS, ENTITIES, SWITCHES  # noqa: E402
from cockpit2mqtt.mqtt import pretty_action  # noqa: E402

TEAL, TEAL_TXT = "#3ee0c8", "#03201c"
OFF, OFF_TXT = "#0b2a2a", "#2f8f86"
AMBER, RED = "#ffb000", "#ff3a2f"

# Catalog field id -> cockpit2mqtt entity key, for fields that StarDeck keys show.
FIELD_ENTITY = {
    "shields": "shields", "hull": "vehicle_health", "h2_fuel": "hydrogen_fuel",
    "qt_fuel": "quantum_fuel", "speed": "speed", "health": "health", "oxygen": "oxygen",
    "hunger": "hunger", "thirst": "thirst", "heart_rate": "heart_rate",
    "body_temp": "body_temperature", "ext_temp": "external_temperature",
    "breathable": "breathable", "crew_role": "crew_role", "locomotion": "locomotion",
    "gravity": "gravity", "pressure": "pressure", "intoxication": "intoxication",
    "ambient_radiation": "radiation", "uec": "uec_balance", "g_current": "g_force",
    "crime_stat": "crime_stat", "alt": "altitude", "heading": "heading",
    "boost_reserves": "boost_reserves",
}
# StarDeck "action" keys that show one value.
ACTION_KEYS = {
    "boost": ("boost_reserves", "BOOST", None),
    "master-mode": ("master_mode", "MODE", "v_master_mode_cycle"),
    "operator-mode": ("operator_mode", "OPER", None),
    "quantum-drive": ("quantum_state", "QT", "v_toggle_qdrive_engagement"),
    "mission": ("contract_progress", "MISSION", None),
    "pilot": ("crime_stat", "CRIME", None),
}
FI_METRIC = {"speed": "speed", "alt": "altitude", "hdg": "heading", "g": "g_force"}
DIALS = {
    "encoder-pilot": ["crime_stat", "jurisdiction"],
    "encoder-navigation": ["location", "system"],
    "encoder-mission": ["contract", "contract_progress"],
    "encoder-instruments": ["speed", "altitude"],
    "encoder-ship": ["vehicle_health", "shields"],
    "encoder-game": ["game_state", "fps"],
}


def slug(text: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text.lower())).strip("_")


class Names:
    """Entity IDs, the way Home Assistant derives them from cockpit2mqtt's names."""

    def __init__(self, prefix: str):
        self.p = prefix
        self.by_key = {e.key: f"{e.platform}.{prefix}_{slug(e.name)}" for e in ENTITIES}

    def key(self, key: str) -> str | None:
        return self.by_key.get(key)

    def switch(self, field_id: str) -> str | None:
        key = catalog.COVERED.get(field_id, field_id)
        sw = SWITCHES.get(key)
        return f"switch.{self.p}_{slug(sw.name)}" if sw else None

    def button(self, action: str) -> str:
        return f"button.{self.p}_{slug(pretty_action(action))}"

    @property
    def stale(self) -> str:
        return f"binary_sensor.{self.p}_telemetry_stale"

    @property
    def dead(self) -> str:
        return f"binary_sensor.{self.p}_dead"


class Builder:
    def __init__(self, root: Path, deck: str, prefix: str, path: str):
        self.root = root
        self.n = Names(prefix)
        self.path = path
        self.profile = tomllib.loads((root / "profiles" / f"{deck}.toml").read_text("utf-8"))
        decks = tomllib.loads((root / "profiles.toml").read_text("utf-8"))["device"]
        self.deck = next(d for d in decks if d["id"] == deck)
        assets = tomllib.loads((root / "assets.toml").read_text("utf-8"))["asset"]
        self.labels = {a["action"]: a["label"] for a in assets}
        self.confirm = {a["action"] for a in assets if a.get("hold_to_confirm")} | DANGEROUS_ACTIONS
        self.fields = {f["id"]: f for f in catalog.fields()}
        self.pages = {p["name"]: p for p in self.profile.get("page", [])}
        self.folders = {f["name"]: f for f in self.profile.get("folder", [])}
        self.missing: set[str] = set()
        self.used: set[str] = set()

    # ── Lamps ────────────────────────────────────────────────────────────────

    def _rules(self) -> list[dict]:
        return [
            {"name": "Stale", "source": "entity", "source_entity": self.n.stale,
             "kind": "state", "state": "on", "force_state": "off"},
            {"name": "Dead", "source": "entity", "source_entity": self.n.dead,
             "kind": "state", "state": "on", "force_state": "on", "color": RED},
        ]

    def _lamp(self, text: str, **kw) -> dict:
        lamp = {"color_behavior": "severity", "severity": "status", "primary_mode": "custom",
                "primary_text": text, "secondary_mode": "none", "tertiary_mode": "none",
                "alert_style": "none", "ack_rearm": "auto", "double_tap_action": "none",
                "hold_action": "more_info", "lamp_type": "status", "tap_action": "more_info",
                "enable_auto_styles": True, "auto_styles": self._rules()}
        lamp.update(kw)
        for k in ("entity", "tap_entity"):
            if lamp.get(k):
                self.used.add(lamp[k])
        for k in ("tap_service_target", "hold_service_target"):
            if lamp.get(k):
                self.used.add(lamp[k]["entity_id"])
        if "extra_rules" in lamp:
            lamp["auto_styles"] = lamp["auto_styles"] + lamp.pop("extra_rules")
        return lamp

    def _placeholder(self, text: str) -> dict:
        return self._lamp(text, cell_type="lamp", source_mode="derived",
                          derived_base_state="off", tap_action="none", hold_action="none")

    def _entity_or_missing(self, entity: str | None, what: str) -> str | None:
        if entity is None:
            self.missing.add(what)
        return entity

    def annunciator(self, field_id: str) -> dict:
        sys_ = field_id.removeprefix("ann_")
        e = self.n.key(f"warn_{sys_}")
        label = self.fields[field_id]["label"]
        if not e:
            return self._placeholder(label)
        sev = [
            {"name": "Major flashing", "source": "self", "kind": "state",
             "state": "major_flashing", "severity": "trip", "alert": "blink"},
            {"name": "Major", "source": "self", "kind": "state", "state": "major_on",
             "severity": "trip"},
            {"name": "Minor flashing", "source": "self", "kind": "state",
             "state": "minor_flashing", "severity": "warn", "alert": "blink"},
            {"name": "Minor", "source": "self", "kind": "state", "state": "minor_on",
             "severity": "warn"},
        ]
        return self._lamp(label, entity=e, lamp_type="alarm", eval_mode="state_equals",
                          on_states="nominal,minor_flashing,minor_on,major_flashing,major_on",
                          extra_rules=sev)

    def toggle(self, field_id: str, label: str | None = None) -> dict:
        label = label or self.fields[field_id]["label"]
        e = self._entity_or_missing(self.n.switch(field_id), f"switch for {field_id}")
        if not e:
            return self._placeholder(label)
        return self._lamp(label, entity=e, eval_mode="toggle", tap_action="toggle",
                          tap_target="entity", tap_entity=e)

    def gauge(self, field_id: str, label: str | None = None) -> dict:
        f = self.fields.get(field_id, {})
        label = label or f.get("label", field_id.upper())
        e = self._entity_or_missing(self.n.key(FIELD_ENTITY.get(field_id, "")),
                                    f"sensor for {field_id}")
        if not e:
            return self._placeholder(label)
        if e.startswith("binary_sensor."):
            return self._lamp(label, entity=e, eval_mode="toggle")
        rules = []
        low = f.get("low", {})
        for level, sev in (("critical", "trip"), ("danger", "trip"), ("warning", "warn")):
            if level in low:
                rules.append({"name": f"Low {level}", "source": "self", "kind": "numeric",
                              "rule": {"type": "below", "a": low[level], "inclusive": True},
                              "severity": sev, **({"alert": "blink"} if level == "critical" else {})})
        high = f.get("high", {})
        for level, sev in (("critical", "trip"), ("danger", "trip"), ("warning", "warn")):
            if level in high:
                rules.append({"name": f"High {level}", "source": "self", "kind": "numeric",
                              "rule": {"type": "above", "a": high[level], "inclusive": True},
                              "severity": sev})
        return self._lamp(label, entity=e, always_on=True, secondary_mode="state",
                          value_format={"mode": "auto", "decimals": 0, "unit": "auto"},
                          extra_rules=rules)

    def trigger(self, action: str, label: str | None = None) -> dict:
        label = label or self.labels.get(action) or pretty_action(action).upper()[:8]
        e = self.n.button(action)
        press = {"_action": "perform_action", "_service": "button.press",
                 "_service_target": {"entity_id": e}}
        if action in self.confirm:
            # StarDeck arms destructive actions on a long press only.
            return self._lamp(label, cell_type="lamp", source_mode="derived",
                              derived_base_state="off", severity="trip", tap_action="none",
                              **{f"hold{k}": v for k, v in press.items()})
        return self._lamp(label, cell_type="lamp", source_mode="derived",
                          derived_base_state="off", hold_action="none",
                          **{f"tap{k}": v for k, v in press.items()})

    def action_key(self, k: dict) -> dict:
        action = k["action"]
        settings = k.get("settings", {})
        if action == "flight-instrument":
            key = FI_METRIC.get(settings.get("fi_metric", "speed"))
            e = self.n.key(key) if key else None
            label = settings.get("fi_metric", "FI").upper()
            if not e:
                self.missing.add(f"flight instrument {settings.get('fi_metric')}")
                return self._placeholder(label)
            return self._lamp(label, entity=e, always_on=True, secondary_mode="state")
        key, label, press = ACTION_KEYS.get(action, (None, action.upper()[:8], None))
        e = self.n.key(key) if key else None
        if not e:
            self.missing.add(f"key {action}")
            return self._placeholder(label)
        lamp = self._lamp(label, entity=e, always_on=True, secondary_mode="state")
        if press:
            lamp.update(tap_action="perform_action", tap_service="button.press",
                        tap_service_target={"entity_id": self.n.button(press)})
            self.used.add(self.n.button(press))
        return lamp

    def status_key(self) -> dict:
        e = self.n.key("game_state")
        return self._lamp("GAME", entity=e, eval_mode="state_equals", on_states="in_game",
                          secondary_mode="state")

    def page_key(self, k: dict, here: str) -> dict:
        target = k["target"]
        page = self.pages.get(target) or self.folders.get(target) or {}
        label = k.get("label") or page.get("label") or target.upper()[:8]
        lit = here == target or here in k.get("also", [])
        return self._lamp(label, cell_type="lamp", source_mode="derived",
                          derived_base_state="on" if lit else "off", tap_action="navigate",
                          tap_navigation_path=f"/{self.path}/{slug(target)}", hold_action="none")

    def key(self, k: dict, here: str) -> dict:
        kind = k.get("kind")
        label = k.get("label") or k.get("settings", {}).get("label_text")
        if kind == "annunciator":
            return self.annunciator(k["field"])
        if kind == "state-toggle":
            f = self.fields[k["field"]]
            if "Toggle" not in f.get("access", {}):
                self.missing.add(f"cycle {k['field']}")
                return self._placeholder(label or f["label"])
            return self.toggle(k["field"], label)
        if kind == "gauge":
            return self.gauge(k["field"], label)
        if kind == "trigger":
            return self.trigger(k["game_action"], label)
        if kind in ("page", "folder"):
            return self.page_key(k, here)
        if kind == "status":
            return self.status_key()
        if "action" in k:
            return self.action_key(k)
        self.missing.add(f"key kind {kind}")
        return self._placeholder((label or "?")[:8])

    # ── Cards and views ─────────────────────────────────────────────────────

    def grid(self, page: dict, panel_id: str) -> dict:
        cols, rows = self.deck["columns"], self.deck["rows"]
        cells: dict[tuple[int, int], dict] = {}
        for k in page.get("key", []):
            x, y = (int(v) for v in k["at"].split(","))
            cells[(x, y)] = self.key(k, page["name"])
        entities = []
        for y in range(rows):
            for x in range(cols):
                entities.append(cells.get((x, y)) or {"cell_type": "spacer", "entity": ""})
        for i, e in enumerate(entities, 1):
            e["uid"] = f"{panel_id}_{i:02d}"
            if e.get("entity"):
                e["ack_slot"] = i
        return {
            "type": "custom:annunciator-grid-card", "config_version": 3, "panel_id": panel_id,
            "columns": cols, "panel_sizing": "auto_fit", "cell_width": 96, "cell_height": 72,
            "cell_gap": 6, "mullion": 3, "outer_frame": 8, "corner_style": "rounded",
            "corner_radius": 6, "font_size": 15, "font_weight": 800,
            "lamp_font_family": "condensed", "panel_theme": "avionics",
            "default_lamp_style": "modern", "default_lens_type": "glass", "imperfections": False,
            "unavailable_text": "—", "ack_rearm_default": "auto",
            "spacer_appearance": {"mode": "blend"},
            "header_controls": {c: {"enabled": False} for c in
                                ("acknowledge", "silence", "reset", "lamp_test",
                                 "clear_acknowledged")},
            "severity_colors": {
                "enabled": True, "on": TEAL, "on_enabled": True, "status": TEAL,
                "status_enabled": True, "off": OFF, "off_enabled": True, "warn": AMBER,
                "warn_enabled": True, "alarm": AMBER, "alarm_enabled": True, "trip": RED,
                "trip_enabled": True, "unavailable": "#111a1a", "unavailable_enabled": True,
                "on_text": TEAL_TXT, "on_text_enabled": True, "off_text": OFF_TXT,
                "off_text_enabled": True, "unavailable_text": "#294040",
                "unavailable_text_enabled": True, "panel": "#050d0e", "panel_enabled": True,
                "frame": "#0f2426", "frame_enabled": True,
            },
            "lamp_brightness": {"profile": "normal"},
            "entities": entities,
            "grid_options": {"columns": "full"},
        }

    def dials(self, page: dict) -> list[dict]:
        cards = []
        for d in sorted(page.get("dial", []), key=lambda d: d["at"]):
            keys = DIALS.get(d["dial"], [])
            for key in keys:
                e = self.n.key(key)
                if e:
                    self.used.add(e)
                    cards.append({"type": "tile", "entity": e, "grid_options": {"columns": 3}})
        return cards

    def page_sections(self, name: str, page: dict, visibility=None) -> list[dict]:
        label = page.get("label", name.upper())
        cards = [{"type": "heading", "heading": f"{label} · {name}", "heading_style": "title"},
                 self.grid(page, f"stardeck_{slug(name)}")]
        dials = self.dials(page)
        if dials:
            cards += [{"type": "heading", "heading": "Dials", "heading_style": "subtitle"}, *dials]
        sec = {"type": "grid", "column_span": 4, "cards": cards}
        if visibility:
            sec["visibility"] = visibility
        return [sec]

    def auto_rules(self) -> dict[str, list]:
        n = self.n
        loco, role, mode = n.key("locomotion"), n.key("crew_role"), n.key("operator_mode")
        in_game = {"condition": "state", "entity": n.key("game_state"), "state": "in_game"}
        modes = {"Mining": "mining", "Salvage": "salvage", "Scanning": "scanning"}
        not_mode = {"condition": "state", "entity": mode, "state_not": list(modes.values())}
        seated = {"condition": "state", "entity": loco, "state": "seated"}
        rules: dict[str, list] = {}
        for page, value in modes.items():
            if page in self.pages:
                rules[page] = [in_game, seated,
                               {"condition": "state", "entity": mode, "state": value}]
        crew_page = "Ship" if "Ship" in self.pages else "Flight"
        gunner_page = "Ship Weapons" if "Ship Weapons" in self.pages else crew_page
        rules.setdefault("Flight", [in_game, seated, not_mode,
                                    {"condition": "state", "entity": role, "state": "pilot"}])
        extra = {crew_page: "crew", gunner_page: "gunner"}
        for page, value in extra.items():
            cond = {"condition": "state", "entity": role, "state": value}
            if page in rules:
                rules[page] = [in_game, seated, not_mode,
                               {"condition": "or", "conditions": [rules[page][-1], cond]}]
            else:
                rules[page] = [in_game, seated, not_mode, cond]
        if "On Foot" in self.pages:
            rules["On Foot"] = [in_game, {"condition": "state", "entity": loco,
                                          "state": ["on_foot", "eva"]}]
        return rules

    def build(self) -> dict:
        views = []
        auto_sections = []
        for page, vis in self.auto_rules().items():
            auto_sections += self.page_sections(page, self.pages[page], vis)
        auto_sections.append({"type": "grid", "column_span": 4, "visibility": [
            {"condition": "state", "entity": self.n.key("game_state"), "state_not": "in_game"}],
            "cards": [{"type": "markdown", "content":
                       "### Waiting for the game\nThe deck appears when you are in the "
                       "universe, and follows your seat and mode like StarDeck does."}]})
        views.append({"title": "Auto", "path": "auto", "icon": "mdi:auto-mode",
                      "type": "sections", "max_columns": 4, "sections": auto_sections})
        for name, page in list(self.pages.items()) + list(self.folders.items()):
            views.append({"title": page.get("label", name.upper()), "path": slug(name),
                          "type": "sections", "max_columns": 4,
                          "subview": name in self.folders,
                          "sections": self.page_sections(name, page)})
        return {"title": self.profile.get("name", "StarDeck"), "views": views}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stardeck", required=True, type=Path, help="sc-stardeck-plugin checkout")
    ap.add_argument("--deck", default="plus-xl", help="profile id, e.g. plus-xl, xl, plus, mk2")
    ap.add_argument("--prefix", default="star_citizen", help="entity ID prefix (device name)")
    ap.add_argument("--path", default="sc-stardeck",
                    help="dashboard URL path (must contain a hyphen), used by page keys")
    ap.add_argument("--json", action="store_true", help="write JSON instead of YAML")
    ap.add_argument("--list-entities", action="store_true",
                    help="print the entity IDs the dashboard uses (enable them in Home Assistant)")
    args = ap.parse_args()
    b = Builder(args.stardeck, args.deck, args.prefix, args.path)
    cfg = b.build()
    if args.list_entities:
        print("\n".join(sorted(b.used | {b.n.stale, b.n.dead, b.n.key("locomotion"),
                                          b.n.key("crew_role"), b.n.key("operator_mode")})))
        return
    for m in sorted(b.missing):
        print(f"note: no cockpit2mqtt entity for {m}; the key is a dark placeholder",
              file=sys.stderr)
    if args.json:
        json.dump(cfg, sys.stdout, indent=1, ensure_ascii=False)
        return
    import yaml  # PyYAML, only needed for YAML output

    print(f"# Generated by tools/stardeck_dashboard.py from StarDeck profile "
          f"'{args.deck}'. Needs annunciator-grid-card (HACS).")
    print(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True, width=100))


if __name__ == "__main__":
    main()
