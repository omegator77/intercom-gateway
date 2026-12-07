"""Configuration: TOML file -> validated, immutable dataclasses."""
from __future__ import annotations

import datetime
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from . import credentials


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ServerCfg:
    url: str
    ice_servers: tuple[str, ...] = ()


@dataclass(frozen=True)
class AudioCfg:
    backend: str = "portaudio"  # "portaudio" or "synthetic" (test tones, no sound card)
    playout_ms: int = 60  # target jitter-buffer fill before playback starts


@dataclass(frozen=True)
class LineCfg:
    name: str
    production_id: str
    line_id: str
    username: str
    password: str = ""
    input_device: str | None = None  # capture, e.g. "DVS Receive 1-2" (audio coming FROM the Dante network)
    input_channels: tuple[int, ...] = (0,)
    in_gain_db: float = 0.0
    output_device: str | None = None  # playback, e.g. "DVS Transmit 1-2" (audio going TO the Dante network)
    output_channels: tuple[int, ...] = (0, 1)
    out_gain_db: float = 0.0
    tone_hz: float | None = None  # synthetic backend only: tone to send
    relay_type: str = "ssrc-rewrite"  # what the browser frontend uses; "mixed" = server-side mix (has a known defect, see docs)
    # What is sent into the line. The defaults are what the gateway always did: mono, 96 kbit/s, tuned for speech.
    stereo: bool = False  # send exactly two input channels as a stereo pair instead of mixing them to mono
    stereo_output: bool = False  # play the line back in stereo on exactly two output channels (L/R kept)
    limiter: bool = True  # soft limiter instead of hard clipping, on what is sent and what is played
    playout_ms: int | None = None  # jitter buffer for this line; None = the [audio] default
    opus_mode: str = "voip"  # "voip" = optimised for speech, "audio" = for music / programme sound
    opus_bitrate_kbps: int = 96


@dataclass(frozen=True)
class DebugCfg:
    record_dir: str | None = None  # diagnostic recording of packets/audio per line (see debugrec.py)
    record_seconds: float = 90.0


@dataclass(frozen=True)
class UpdatesCfg:
    check: bool = True  # look for a newer version on GitHub (every few hours)
    auto_install: bool = False  # install by itself, but only inside the window below
    window_start: str = "03:00"  # local time, HH:MM
    window_end: str = "05:00"


@dataclass(frozen=True)
class Config:
    server: ServerCfg
    audio: AudioCfg
    lines: tuple[LineCfg, ...]
    debug: DebugCfg = DebugCfg()
    updates: UpdatesCfg = UpdatesCfg()


_CLOCK = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def _minutes(clock: str) -> int:
    m = _CLOCK.fullmatch(clock)
    return int(m.group(1)) * 60 + int(m.group(2))


def in_window(now: datetime.time, start: str, end: str) -> bool:
    """Is `now` in [start, end)? The window may cross midnight; start == end is an empty window (never)."""
    a, b, n = _minutes(start), _minutes(end), now.hour * 60 + now.minute
    if a == b:
        return False
    return a <= n < b if a < b else n >= a or n < b


def _updates(raw: Mapping) -> UpdatesCfg:
    out: dict = {}
    for key in ("check", "auto_install"):
        value = raw.get(key, getattr(UpdatesCfg, key))
        if not isinstance(value, bool):
            raise ConfigError(f"[updates] {key} must be true or false")
        out[key] = value
    for key in ("window_start", "window_end"):
        value = raw.get(key, getattr(UpdatesCfg, key))
        if not isinstance(value, str) or not _CLOCK.fullmatch(value):
            raise ConfigError(f"[updates] {key} must be a time like \"03:00\" (HH:MM, 24 hours)")
        out[key] = value
    return UpdatesCfg(**out)


def _channels(value, field: str, line: str) -> tuple[int, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(c, int) and c >= 0 for c in value):
        raise ConfigError(f"line {line!r}: {field} must be a non-empty list of channel indexes >= 0")
    return tuple(value)


def _gain(value, field: str, line: str) -> float:
    try:
        g = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"line {line!r}: {field} must be a number (dB)") from None
    if not -40.0 <= g <= 40.0:
        raise ConfigError(f"line {line!r}: {field} must be between -40 and +40 dB")
    return g


OPUS_MODES = ("voip", "audio")
OPUS_BITRATE_RANGE = (16, 256)


def _opus_bitrate(value, line: str) -> int:
    try:
        kbps = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"line {line!r}: opus_bitrate_kbps must be a whole number") from None
    lo, hi = OPUS_BITRATE_RANGE
    if not lo <= kbps <= hi:
        raise ConfigError(f"line {line!r}: opus_bitrate_kbps must be between {lo} and {hi}")
    return kbps


def parse_config(data: Mapping, env: Mapping[str, str] | None = None,
                 lookup_password: Callable[[str, str], str | None] | None = None,
                 require_lines: bool = True) -> Config:
    env = os.environ if env is None else env

    server = data.get("server") or {}
    url = str(server.get("url", "")).strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ConfigError("[server] url must start with http:// or https://")
    ice = server.get("ice_servers", [])
    if not isinstance(ice, list) or not all(isinstance(s, str) for s in ice):
        raise ConfigError("[server] ice_servers must be a list of strings")

    audio_raw = data.get("audio") or {}
    backend = str(audio_raw.get("backend", "portaudio"))
    if backend not in ("portaudio", "synthetic"):
        raise ConfigError("[audio] backend must be 'portaudio' or 'synthetic'")
    playout = int(audio_raw.get("playout_ms", 60))
    if not 20 <= playout <= 500:
        raise ConfigError("[audio] playout_ms must be between 20 and 500")

    lines: list[LineCfg] = []
    seen: set[str] = set()
    for raw in data.get("line", []):
        name = str(raw.get("name", "")).strip()
        if not name:
            raise ConfigError("every [[line]] needs a name")
        if name in seen:
            raise ConfigError(f"duplicate line name {name!r}")
        seen.add(name)
        if not raw.get("enabled", True):
            continue
        for key in ("production_id", "line_id", "username"):
            if raw.get(key) in (None, ""):
                raise ConfigError(f"line {name!r}: {key} is required")

        password = ""
        if raw.get("password_env"):
            var = str(raw["password_env"])
            if var not in env or not env[var]:
                raise ConfigError(f"line {name!r}: environment variable {var} is not set")
            password = env[var]
        elif raw.get("password"):
            password = str(raw["password"])
        else:
            password = (lookup_password or credentials.get_password)(url, str(raw["username"])) or ""
            if not password:
                raise ConfigError(f"line {name!r}: no password - enter it in the UI (stored in the Windows "
                                  "Credential Manager) or set password_env")

        relay = str(raw.get("relay_type", "ssrc-rewrite"))
        if relay not in ("ssrc-rewrite", "mixed"):
            raise ConfigError(f"line {name!r}: relay_type must be 'ssrc-rewrite' (default) or 'mixed'")

        opus_mode = str(raw.get("opus_mode", "voip"))
        if opus_mode not in OPUS_MODES:
            raise ConfigError(f"line {name!r}: opus_mode must be 'voip' (speech, default) or 'audio' (music)")
        stereo = raw.get("stereo", False)
        if not isinstance(stereo, bool):
            raise ConfigError(f"line {name!r}: stereo must be true or false")
        input_channels = _channels(raw.get("input_channels", [0, 1] if stereo else [0]), "input_channels", name)
        if stereo and len(input_channels) != 2:
            raise ConfigError(f"line {name!r}: stereo needs exactly two input_channels (e.g. [0, 1])")

        stereo_out = raw.get("stereo_output", False)
        limiter = raw.get("limiter", True)
        for key, value in (("stereo_output", stereo_out), ("limiter", limiter)):
            if not isinstance(value, bool):
                raise ConfigError(f"line {name!r}: {key} must be true or false")
        output_channels = _channels(raw.get("output_channels", [0, 1]), "output_channels", name)
        if stereo_out and len(output_channels) != 2:
            raise ConfigError(f"line {name!r}: stereo_output needs exactly two output_channels (e.g. [0, 1])")
        line_playout = raw.get("playout_ms")
        if line_playout is not None:
            try:
                line_playout = int(line_playout)
            except (TypeError, ValueError):
                raise ConfigError(f"line {name!r}: playout_ms must be a whole number") from None
            if not 20 <= line_playout <= 500:
                raise ConfigError(f"line {name!r}: playout_ms must be between 20 and 500")

        in_dev = raw.get("input_device") or None
        out_dev = raw.get("output_device") or None
        if backend == "portaudio" and not (in_dev or out_dev):
            raise ConfigError(f"line {name!r}: set input_device and/or output_device")

        lines.append(
            LineCfg(
                name=name,
                production_id=str(raw["production_id"]),
                line_id=str(raw["line_id"]),
                username=str(raw["username"]),
                password=password,
                input_device=in_dev,
                input_channels=input_channels,
                in_gain_db=_gain(raw.get("in_gain_db", 0.0), "in_gain_db", name),
                output_device=out_dev,
                output_channels=output_channels,
                out_gain_db=_gain(raw.get("out_gain_db", 0.0), "out_gain_db", name),
                tone_hz=float(raw["tone_hz"]) if raw.get("tone_hz") else None,
                relay_type=relay,
                stereo=stereo,
                stereo_output=stereo_out,
                limiter=limiter,
                playout_ms=line_playout,
                opus_mode=opus_mode,
                opus_bitrate_kbps=_opus_bitrate(raw.get("opus_bitrate_kbps", 96), name),
            )
        )
    if not lines and require_lines:
        raise ConfigError("no enabled [[line]] configured")

    dbg = data.get("debug") or {}
    debug = DebugCfg(str(dbg["record_dir"]) if dbg.get("record_dir") else None,
                     float(dbg.get("record_seconds", 90.0)))
    return Config(ServerCfg(url, tuple(ice)), AudioCfg(backend, playout), tuple(lines), debug, _updates(data.get("updates") or {}))


def load_config(path: str | Path, env: Mapping[str, str] | None = None,
                lookup_password: Callable[[str, str], str | None] | None = None) -> Config:
    p = Path(path)
    try:
        with p.open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {p}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"invalid TOML in {p}: {e}") from None
    return parse_config(data, env, lookup_password)
