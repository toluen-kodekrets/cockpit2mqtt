from cockpit2mqtt.config import GameConfig, resolve_passphrase


def _game_dir(tmp_path, user_cfg_text=None, profile_pass=None):
    live = tmp_path / "LIVE"
    live.mkdir()
    (live / "user.cfg").write_text(user_cfg_text or "g_language = english\n", encoding="utf-8")
    if profile_pass is not None:
        prof = live / "user" / "client" / "0" / "Profiles" / "default"
        prof.mkdir(parents=True)
        (prof / "attributes.xml").write_text(
            '<Attributes Version="35">\n'
            ' <Attr name="GameTelemetryEnabled" value="1"/>\n'
            f' <Attr name="GameTelemetryPassphrase" value="{profile_pass}"/>\n'
            "</Attributes>\n",
            encoding="utf-8",
        )
    return GameConfig(user_cfg=str(live / "user.cfg"))


def test_config_wins(tmp_path):
    g = _game_dir(tmp_path, "server.game.telemetry.passphrase = fromcfg\n", "fromprofile")
    g.passphrase = "explicit"
    assert resolve_passphrase(g) == "explicit"


def test_user_cfg_before_profile(tmp_path):
    g = _game_dir(tmp_path, "server.game.telemetry.passphrase = fromcfg\r\n", "fromprofile")
    assert resolve_passphrase(g) == "fromcfg"


def test_profile(tmp_path):
    g = _game_dir(tmp_path, None, "fromprofile")
    assert resolve_passphrase(g) == "fromprofile"


def test_nothing(tmp_path):
    assert resolve_passphrase(_game_dir(tmp_path)) == ""
