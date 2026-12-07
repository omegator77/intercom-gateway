from datetime import time

import pytest

from gateway.config import ConfigError, UpdatesCfg, in_window, parse_config

BASE = {
    "server": {"url": "https://example.test/"},
    "audio": {"backend": "synthetic"},
    "line": [{"name": "Regie", "production_id": 2, "line_id": 1, "username": "gw", "password_env": "PW"}],
}


def cfg(**over):
    d = {**BASE, **over}
    return parse_config(d, env={"PW": "secret"})


def test_minimal_config_and_defaults():
    c = cfg()
    assert c.server.url == "https://example.test"  # trailing slash stripped
    line = c.lines[0]
    assert (line.production_id, line.line_id, line.password) == ("2", "1", "secret")
    assert line.input_channels == (0,) and line.output_channels == (0, 1)
    assert c.audio.playout_ms == 60


def test_missing_env_password_is_an_error():
    with pytest.raises(ConfigError, match="PW"):
        parse_config(BASE, env={})


def test_password_fallback_and_requirement():
    line = {"name": "A", "production_id": 1, "line_id": 1, "username": "u"}
    with pytest.raises(ConfigError, match="password"):
        parse_config({**BASE, "line": [line]}, env={})
    c = parse_config({**BASE, "line": [{**line, "password": "plain"}]}, env={})
    assert c.lines[0].password == "plain"


@pytest.mark.parametrize("bad", [
    {"server": {"url": "ftp://x"}},
    {"audio": {"backend": "asio"}},
    {"audio": {"backend": "synthetic", "playout_ms": 5}},
    {"line": []},
])
def test_invalid_sections_rejected(bad):
    with pytest.raises(ConfigError):
        cfg(**bad)


def test_line_validation():
    base = BASE["line"][0]
    with pytest.raises(ConfigError, match="duplicate"):
        cfg(line=[base, base])
    with pytest.raises(ConfigError, match="relay_type"):
        cfg(line=[{**base, "relay_type": "something-else"}])
    assert cfg(line=[base]).lines[0].relay_type == "ssrc-rewrite"  # browser mode is the default
    assert cfg(line=[{**base, "relay_type": "mixed"}]).lines[0].relay_type == "mixed"
    with pytest.raises(ConfigError, match="in_gain_db"):
        cfg(line=[{**base, "in_gain_db": 99}])
    with pytest.raises(ConfigError, match="input_channels"):
        cfg(line=[{**base, "input_channels": []}])
    with pytest.raises(ConfigError, match="production_id"):
        cfg(line=[{**base, "production_id": ""}])


def test_disabled_line_is_skipped_and_portaudio_needs_a_device():
    other = {**BASE["line"][0], "name": "B", "enabled": False}
    assert len(cfg(line=[BASE["line"][0], other]).lines) == 1
    with pytest.raises(ConfigError, match="input_device"):
        parse_config({**BASE, "audio": {"backend": "portaudio"}}, env={"PW": "x"})


def test_password_falls_back_to_credential_store():
    base = {"server": {"url": "https://x.test"}, "audio": {"backend": "synthetic"},
            "line": [{"name": "A", "production_id": 1, "line_id": 1, "username": "gw"}]}
    cfg = parse_config(base, {}, lambda url, user: "stored-pw" if (url, user) == ("https://x.test", "gw") else None)
    assert cfg.lines[0].password == "stored-pw"
    with pytest.raises(ConfigError, match="no password"):
        parse_config(base, {}, lambda url, user: None)


def test_env_password_wins_over_credential_store():
    data = {"server": {"url": "https://x.test"}, "audio": {"backend": "synthetic"},
            "line": [{"name": "A", "production_id": 1, "line_id": 1, "username": "gw", "password_env": "PW"}]}
    assert parse_config(data, {"PW": "from-env"}, lambda *_: "stored").lines[0].password == "from-env"


# ---------------------------------------------------------------- [updates]

def test_updates_default_to_searching_but_never_installing_by_themselves():
    assert cfg().updates == UpdatesCfg(check=True, auto_install=False, window_start="03:00", window_end="05:00")


def test_updates_values_are_read():
    c = cfg(updates={"check": False, "auto_install": True, "window_start": "22:00", "window_end": "02:30"})
    assert c.updates == UpdatesCfg(False, True, "22:00", "02:30")


@pytest.mark.parametrize("key,value", [("window_start", "25:99"), ("window_start", "3:00"), ("window_end", "0500"),
                                       ("window_end", 5), ("check", "yes"), ("auto_install", 1)])
def test_bad_updates_values_name_the_field(key, value):
    with pytest.raises(ConfigError, match=key):
        cfg(updates={key: value})


def test_the_install_window_may_cross_midnight_and_an_empty_window_never_opens():
    assert in_window(time(3, 0), "03:00", "05:00") and not in_window(time(5, 0), "03:00", "05:00")
    assert not in_window(time(2, 59), "03:00", "05:00")
    assert in_window(time(23, 30), "22:00", "02:00") and in_window(time(1, 59), "22:00", "02:00")
    assert not in_window(time(3, 0), "22:00", "02:00") and not in_window(time(12, 0), "22:00", "02:00")
    assert not any(in_window(time(h, 0), "04:00", "04:00") for h in range(24))
