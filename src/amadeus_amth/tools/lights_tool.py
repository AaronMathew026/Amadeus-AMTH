"""Lights tools: the user's Tuya / Smart Life lights (Calex and friends) through
the Tuya Cloud API.

Optional: it needs a Tuya IoT cloud project with the user's Smart Life (or
Calex) app account linked to it. The project's Access ID and Secret live only
in .env (TUYA_API_KEY, TUYA_API_SECRET, plus TUYA_REGION for the data
centre), read at call time like ntfy's TOPIC_URL. Without them the tools say
the lights aren't set up and nothing else is affected. The IoT Core service
on platform.tuya.com is a free trial that expires; when it does, every call
reports "IoT Core service subscription has expired" until it is extended.

Three tools:
  lights_list    every light with its state (on/off, brightness, colour or white, timer)
  lights_set     on/off, brightness, colour, white temperature, a preset mood, an off-timer
  lights_effect  an animated colour effect (fade or jump through colours)
  lights_animation  save the animation a light is playing (picked in the Calex
                 app) under a name, and play saved ones back later

Lights speak Tuya's standard codes: switch_led, work_mode, bright_value(_v2),
temp_value(_v2), colour_data(_v2), scene_data_v2, countdown(_1). Ranges vary
by device — the user's Calex strip uses the old code names with the new
0-1000 scale — so every scaling reads the device's own function list and the
model only ever deals in percentages and colour names.

The user's lights (2026-11): a Calex A60 RGB+CCT bulb ("Bedroom A", category
dj, _v2 codes, custom scenes) and a Calex 10M RGBIC+CCT LED strip (category
dd, old code names; the cloud exposes only whole-strip colour, and no scene
data, so its built-in effects can only be resumed, not chosen).
"""

import colorsys
import functools
import json
import os
import threading
import time
from datetime import datetime

import requests

from .workspace_tool import WORKSPACE_ROOT

# Device categories Tuya files lights under: bulbs, strips, ceiling lights,
# ambient lights, string lights, dimmers. Anything with a switch_led code
# counts too, whatever its category.
LIGHT_CATEGORIES = {"dj", "dd", "xdd", "fwd", "dc", "tgq", "tyndj", "gyd", "sxd"}
# Words that pick lights by kind when no name matches ("the strip", "bulbs").
KIND_WORDS = {
    "bulb": {"dj"}, "bulbs": {"dj"}, "lamp": {"dj"}, "lamps": {"dj"},
    "strip": {"dd"}, "strips": {"dd"}, "led strip": {"dd"}, "light strip": {"dd"},
}

# How long the device list is trusted for resolving names in lights_set.
# lights_list always fetches fresh.
_DEVICE_TTL = 300

# Named colours the model may pass. Anything else must be #RRGGBB.
COLOURS = {
    "red": "#ff0000", "orange": "#ff7a00", "amber": "#ffb000", "yellow": "#ffe600",
    "lime": "#9dff00", "green": "#00ff00", "teal": "#00ffb0", "cyan": "#00ffff",
    "sky blue": "#00a0ff", "blue": "#0000ff", "indigo": "#4b00ff", "purple": "#8a00ff",
    "violet": "#c000ff", "magenta": "#ff00ff", "pink": "#ff4fa0", "hot pink": "#ff1a75",
}
# White "colours" switch the light to white mode at this temperature (0 warm .. 100 cool).
WHITES = {
    "warm white": 0, "warm": 0, "white": 50, "neutral white": 50, "neutral": 50,
    "cool white": 100, "cool": 100, "daylight": 100,
}
# Moods that work on any colour light: (brightness %, temperature or None, colour or None).
PRESETS = {
    "night": (5, 0, None),         # barely there, warmest white
    "relax": (40, 15, None),
    "cosy": (30, 0, None),
    "reading": (90, 55, None),
    "focus": (100, 100, None),     # bright cool daylight
    "bright": (100, 50, None),
    "movie": (12, None, "amber"),
    "sunset": (60, None, "#ff5a1f"),
    "romantic": (25, None, "#ff2a55"),
}
# Built-in colour sets for lights_effect.
PALETTES = {
    "rainbow": ["red", "orange", "yellow", "green", "cyan", "blue", "purple"],
    "party": ["magenta", "cyan", "yellow", "blue", "red", "lime"],
    "sunset": ["#ff2a00", "#ff6a00", "#ff9a30", "#d0306a"],
    "ocean": ["blue", "cyan", "teal", "sky blue"],
    "fire": ["red", "#ff4000", "orange", "amber"],
    "christmas": ["red", "green"],
}
MAX_TIMER_MINUTES = 24 * 60
MAX_EFFECT_COLOURS = 8


class LightsError(Exception):
    """Reported to the model as an ordinary "Error: ..." string."""


def _tool(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except LightsError as e:
            return f"Error: {e}"
        except requests.RequestException as e:
            return f"Error: {fn.__name__} could not reach the Tuya cloud: {e}"

    return wrapper


# ---- the cloud connection ----

_lock = threading.Lock()
_cloud = None
_devices: tuple[float, list] = (0.0, [])
_functions: dict[str, dict] = {}   # device id -> {code: values dict}


def _connect():
    """A tinytuya Cloud client, made once and reused (it renews its own token)."""
    global _cloud
    with _lock:
        if _cloud is not None:
            return _cloud
        key = os.environ.get("TUYA_API_KEY", "").strip()
        secret = os.environ.get("TUYA_API_SECRET", "").strip()
        region = os.environ.get("TUYA_REGION", "eu").strip() or "eu"
        if not key or not secret:
            raise LightsError(
                "the lights aren't set up: TUYA_API_KEY and TUYA_API_SECRET are not in .env."
            )
        import tinytuya  # imported here so the agent starts fine without it

        cloud = tinytuya.Cloud(apiRegion=region, apiKey=key, apiSecret=secret)
        if not cloud.token:
            raise LightsError(f"Tuya refused the credentials: {_error_text(cloud.error)}")
        _cloud = cloud
        return cloud


def _error_text(result) -> str:
    """tinytuya reports failures as {"Error", "Err", "Payload"} dicts."""
    if isinstance(result, dict):
        return str(result.get("Payload") or result.get("Error") or result.get("msg") or result)
    return str(result)


def _check(result):
    if not isinstance(result, dict) or "Error" in result or result.get("success") is False:
        raise LightsError(f"Tuya cloud: {_error_text(result)}")
    return result


def _is_light(device: dict) -> bool:
    codes = {s.get("code") for s in device.get("status") or ()}
    return device.get("category") in LIGHT_CATEGORIES or "switch_led" in codes


def _all_lights(fresh: bool = False) -> list[dict]:
    """The account's lights: [{id, name, online, category, status: {code: value}}]."""
    global _devices
    at, cached = _devices
    if not fresh and cached and time.monotonic() - at < _DEVICE_TTL:
        return cached
    raw = _connect().getdevices(verbose=True)
    if not isinstance(raw, dict) or "Error" in raw:
        raise LightsError(f"Tuya cloud: {_error_text(raw)}")
    if raw.get("success") is False:
        # e.g. "IoT Core service subscription has expired." (renew the free trial on
        # platform.tuya.com) or a data centre the project hasn't enabled
        raise LightsError(f"Tuya cloud refused the device list: {raw.get('msg') or raw.get('code')}")
    lights = []
    for d in raw.get("result") or ():
        if not d.get("id") or not _is_light(d):
            continue
        lights.append({
            "id": d["id"],
            # names can carry stray whitespace from the app (the strip's ends in a tab)
            "name": " ".join((d.get("name") or d["id"]).split()),
            "online": bool(d.get("online", d.get("isOnline", True))),
            "category": d.get("category", ""),
            "status": {s["code"]: s.get("value") for s in d.get("status") or () if "code" in s},
        })
    if not lights:
        raise LightsError(
            "the Tuya cloud returned no lights. Check that the Smart Life/Calex app "
            "account is linked to the cloud project (Devices > Link App Account) "
            "and that TUYA_REGION matches the project's data centre."
        )
    lights.sort(key=lambda l: l["name"].lower())
    _devices = (time.monotonic(), lights)
    return lights


def _status(device_id: str) -> dict:
    result = _check(_connect().getstatus(device_id))
    return {s["code"]: s.get("value") for s in result.get("result") or () if "code" in s}


def _device_functions(device_id: str) -> dict:
    """{code: values} for what the device accepts as commands, cached per process."""
    if device_id not in _functions:
        result = _check(_connect().getfunctions(device_id))
        functions = {}
        for f in (result.get("result") or {}).get("functions") or ():
            values = f.get("values") or "{}"
            try:
                values = json.loads(values) if isinstance(values, str) else values
            except ValueError:
                values = {}
            functions[f["code"]] = values or {}
        _functions[device_id] = functions
    return _functions[device_id]


def _resolve(light: str) -> list[dict]:
    """Lights matching `light`: 'all', an exact name or id, every name containing
    it, or a kind word ('strip', 'bulb')."""
    term = " ".join((light or "").lower().split())
    if not term:
        raise LightsError("say which light: a name, part of a name, 'strip', 'bulb' or 'all'.")
    lights = _all_lights()
    if term in ("all", "everything", "all lights", "lights", "every light"):
        return lights
    exact = [l for l in lights if term in (l["name"].lower(), l["id"].lower())]
    if exact:
        return exact
    partial = [l for l in lights if term in l["name"].lower()]
    if partial:
        return partial
    kind = KIND_WORDS.get(term.removeprefix("the "))
    if kind:
        by_kind = [l for l in lights if l["category"] in kind]
        if by_kind:
            return by_kind
    names = ", ".join(l["name"] for l in lights)
    raise LightsError(f"no light called '{light}'. The lights are: {names}.")


# ---- value scaling ----

def _first(codes, available) -> str | None:
    return next((c for c in codes if c in available), None)


SWITCH = ("switch_led", "switch_1", "switch")
BRIGHT = ("bright_value_v2", "bright_value")
TEMP = ("temp_value_v2", "temp_value")
COLOUR = ("colour_data_v2", "colour_data")
TIMER = ("countdown_1", "countdown")


def _range(values: dict, code: str) -> tuple[int, int]:
    """(min, max) of an integer code, falling back to Tuya's standard ranges."""
    if code.endswith("_v2"):
        default = (10, 1000) if code.startswith("bright") else (0, 1000)
    else:
        default = (25, 255) if code.startswith("bright") else (0, 255)
    return int(values.get("min", default[0])), int(values.get("max", default[1]))


def _to_raw(pct: float, lo: int, hi: int) -> int:
    return round(lo + (hi - lo) * max(0.0, min(100.0, pct)) / 100)


def _to_pct(raw, lo: int, hi: int) -> int:
    try:
        return max(0, min(100, round((float(raw) - lo) * 100 / (hi - lo)))) if hi > lo else 0
    except (TypeError, ValueError):
        return 0


def _colour_ranges(values: dict, code: str) -> tuple[int, int]:
    """Max of s and v for a colour code (h is always 0-360)."""
    default = 1000 if code.endswith("_v2") else 255
    s = (values.get("s") or {}).get("max", default)
    v = (values.get("v") or {}).get("max", default)
    return int(s), int(v)


def _parse_colour(value) -> dict | None:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


def _parse_requested_colour(colour: str):
    """('white', temperature) or ('colour', (hue 0-360, sat 0-1))."""
    name = " ".join(colour.lower().split())
    if name in WHITES:
        return "white", WHITES[name]
    hex_value = COLOURS.get(name, name)
    hex_digits = hex_value.lstrip("#")
    if len(hex_digits) != 6 or any(c not in "0123456789abcdef" for c in hex_digits):
        raise LightsError(
            f"unknown colour '{colour}'. Use #RRGGBB or one of: "
            f"{', '.join(list(COLOURS) + list(WHITES))}."
        )
    r, g, b = (int(hex_digits[i:i + 2], 16) / 255 for i in (0, 2, 4))
    h, s, _ = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.05:  # #ffffff and greys are white, not a colour
        return "white", 50
    return "colour", (round(h * 360), s)


def _hex(h, s_frac) -> str:
    r, g, b = colorsys.hsv_to_rgb((h or 0) / 360, max(0.0, min(1.0, s_frac)), 1.0)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def _nearest_name(h, s_frac) -> str:
    """A rough colour name for a hue, so the model needn't decode hex."""
    if s_frac < 0.25:
        return "pale"
    names = [(0, "red"), (25, "orange"), (45, "amber"), (58, "yellow"), (90, "lime"),
             (120, "green"), (160, "teal"), (180, "cyan"), (205, "sky blue"), (240, "blue"),
             (258, "indigo"), (272, "purple"), (286, "violet"), (300, "magenta"), (330, "pink"), (360, "red")]
    return min(names, key=lambda n: abs(n[0] - (h or 0)))[1]


def _describe(light: dict, status: dict, functions: dict) -> str:
    """One line: 'Bedroom A (bulb): on, 60%, colour orange #ff7a00'."""
    kind = {"dj": "bulb", "dd": "LED strip"}.get(light.get("category"), "light")
    name = f"{light['name']} ({kind})"
    if not light.get("online", True):
        return f"{name}: offline (no power or no Wi-Fi)"
    switch = _first(SWITCH, status)
    if switch is not None and not status[switch]:
        return f"{name}: off"
    parts = [f"{name}: on"]
    mode = status.get("work_mode", "white")
    colour_code = _first(COLOUR, status)
    if mode == "colour" and colour_code:
        hsv = _parse_colour(status[colour_code]) or {}
        smax, vmax = _colour_ranges(functions.get(colour_code, {}), colour_code)
        s_frac = hsv.get("s", 0) / smax
        parts.append(f"{_to_pct(hsv.get('v', vmax), 0, vmax)}%")
        parts.append(f"colour {_nearest_name(hsv.get('h'), s_frac)} {_hex(hsv.get('h'), s_frac)}")
    elif mode == "scene":
        parts.append("playing an effect")
    elif mode == "music":
        parts.append("in music mode")
    else:
        bright = _first(BRIGHT, status)
        if bright:
            parts.append(f"{_to_pct(status[bright], *_range(functions.get(bright, {}), bright))}%")
        temp = _first(TEMP, status)
        if temp:
            t = _to_pct(status[temp], *_range(functions.get(temp, {}), temp))
            parts.append(f"white, temperature {t} (0 warm, 100 cool)")
    timer = _first(TIMER, status)
    if timer and status.get(timer):
        parts.append(f"switches off in {max(1, round(int(status[timer]) / 60))} min")
    return ", ".join(parts)


def _as_bool(value):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.strip().lower() in ("true", "on", "yes", "1"):
            return True
        if value.strip().lower() in ("false", "off", "no", "0"):
            return False
    raise LightsError(f"on must be true or false (got {value!r}).")


def _as_number(name: str, value, top: float = 100):
    if value is None or value == "":
        return None
    try:
        number = float(str(value).strip().rstrip("%"))
    except ValueError:
        raise LightsError(f"{name} must be a number from 0 to {top:g} (got {value!r}).") from None
    if not 0 <= number <= top:
        raise LightsError(f"{name} must be from 0 to {top:g} (got {value!r}).")
    return number


def _commands(light: dict, on, brightness, colour, temperature, off_in_minutes) -> list[dict]:
    """The Tuya commands that bring one light to the requested state."""
    functions = _device_functions(light["id"])
    switch = _first(SWITCH, functions)
    bright = _first(BRIGHT, functions)
    temp = _first(TEMP, functions)
    colour_code = _first(COLOUR, functions)
    timer = _first(TIMER, functions)

    timer_cmd = []
    if off_in_minutes is not None:
        if not timer:
            raise LightsError(f"{light['name']} has no built-in timer.")
        # Tuya's countdown flips the switch when it runs out; 0 cancels it
        timer_cmd = [{"code": timer, "value": round(off_in_minutes * 60)}]

    if brightness == 0:  # dimming to nothing means off
        on, brightness = False, None
    if on is False:
        if not switch:
            raise LightsError(f"{light['name']} has no on/off switch.")
        return [{"code": switch, "value": False}] + ([{"code": timer, "value": 0}] if timer else [])

    commands = []
    if switch and (on or brightness is not None or colour or temperature is not None or off_in_minutes):
        commands.append({"code": switch, "value": True})

    wanted_hs = None
    if colour:
        kind, value = _parse_requested_colour(colour)
        if kind == "white":
            temperature = value if temperature is None else temperature
        else:
            if not colour_code:
                raise LightsError(f"{light['name']} is white-only; it can't show colours.")
            wanted_hs = value

    if wanted_hs is not None:
        smax, vmax = _colour_ranges(functions[colour_code], colour_code)
        if brightness is None:
            current = _status(light["id"])
            old = _parse_colour(current.get(colour_code)) or {}
            # keep the brightness it had, in whichever mode it was in
            if current.get("work_mode") == "colour" and "v" in old:
                brightness = _to_pct(old["v"], 0, vmax)
            elif bright and bright in current:
                brightness = _to_pct(current[bright], *_range(functions.get(bright, {}), bright))
            else:
                brightness = 100
        h, s = wanted_hs
        if "work_mode" in functions:
            commands.append({"code": "work_mode", "value": "colour"})
        commands.append({"code": colour_code, "value": json.dumps({
            "h": h, "s": round(s * smax), "v": max(1, _to_raw(brightness, 0, vmax)),
        })})
        return commands + timer_cmd

    if temperature is not None:
        if not temp:
            raise LightsError(f"{light['name']} has no white temperature control.")
        if "work_mode" in functions:
            commands.append({"code": "work_mode", "value": "white"})
        # Tuya's temp value runs warm (min) to cool (max); temperature here is 0 warm .. 100 cool
        commands.append({"code": temp, "value": _to_raw(temperature, *_range(functions[temp], temp))})

    if brightness is not None:
        current = {} if temperature is not None else _status(light["id"])
        if current.get("work_mode") == "colour" and colour_code:
            # in colour mode the brightness is the colour's v, not bright_value
            smax, vmax = _colour_ranges(functions[colour_code], colour_code)
            old = _parse_colour(current.get(colour_code)) or {}
            commands.append({"code": colour_code, "value": json.dumps({
                "h": old.get("h", 0), "s": old.get("s", smax), "v": max(1, _to_raw(brightness, 0, vmax)),
            })})
        elif bright:
            if current.get("work_mode") not in (None, "white") and "work_mode" in functions:
                commands.append({"code": "work_mode", "value": "white"})  # leave a scene for plain white
            commands.append({"code": bright, "value": _to_raw(brightness, *_range(functions[bright], bright))})
        else:
            raise LightsError(f"{light['name']} can't be dimmed.")

    return commands + timer_cmd


def _send(targets: list[dict], build) -> str:
    """Run build(light) -> commands for each target, send them, report per light."""
    done, failed = [], []
    for target in targets:
        if not target["online"]:
            failed.append(f"{target['name']}: offline (no power or no Wi-Fi?)")
            continue
        try:
            commands = build(target)
            # timers go in a second request: the strip zeroes its countdown when
            # a switch command arrives in the same batch
            timers = [c for c in commands if c["code"] in TIMER]
            for batch in ([c for c in commands if c["code"] not in TIMER], timers):
                if batch:
                    _check(_connect().sendcommand(target["id"], {"commands": batch}))
            done.append(target["name"])
        except LightsError as e:
            failed.append(f"{target['name']}: {e}")

    # what changed is now stale; let the next resolve re-read it
    global _devices
    _devices = (0.0, _devices[1])

    lines = []
    if done:
        lines.append(f"Done: {', '.join(done)}.")
    if failed:
        lines.append("Failed: " + "; ".join(failed))
    return "\n".join(lines)


# ---- the tools ----

@_tool
def lights_list() -> str:
    """Every light and its current state, one per line."""
    print("[lights] lights_list")
    lines = []
    for light in _all_lights(fresh=True):
        if not light["online"]:
            lines.append(_describe(light, {}, {}))
            continue
        # the device list's status lags (a fresh timer can be missing); ask each light
        lines.append(_describe(light, _status(light["id"]), _device_functions(light["id"])))
    return "\n".join(lines)


@_tool
def lights_set(
    light: str,
    on=None,
    brightness=None,
    colour: str = "",
    temperature=None,
    preset: str = "",
    off_in_minutes=None,
    color: str = "",
) -> str:
    """Switch, dim, colour, white-tune or set a mood on lights, optionally with an off-timer."""
    on = _as_bool(on)
    brightness = _as_number("brightness", brightness)
    temperature = _as_number("temperature", temperature)
    off_in_minutes = _as_number("off_in_minutes", off_in_minutes, MAX_TIMER_MINUTES)
    colour = (colour or color or "").strip()
    preset = (preset or "").strip().lower()
    if preset:
        if preset not in PRESETS:
            raise LightsError(f"unknown preset '{preset}'. Presets: {', '.join(PRESETS)}.")
        p_bright, p_temp, p_colour = PRESETS[preset]
        brightness = p_bright if brightness is None else brightness
        if not colour and temperature is None:
            colour, temperature = p_colour or "", p_temp
    print(
        f"[lights] lights_set {light!r}: on={on} brightness={brightness} colour={colour!r} "
        f"temperature={temperature} preset={preset!r} off_in={off_in_minutes}"
    )
    if on is None and brightness is None and not colour and temperature is None and off_in_minutes is None:
        raise LightsError("nothing to change: give on, brightness, colour, temperature, preset or off_in_minutes.")
    if colour:
        _parse_requested_colour(colour)  # a bad colour fails once, before any light is touched
    return _send(
        _resolve(light),
        lambda l: _commands(l, on, brightness, colour, temperature, off_in_minutes),
    )


def _effect_commands(light: dict, mode: str, colours: list, speed: float, brightness) -> list[dict]:
    functions = _device_functions(light["id"])
    commands = []
    switch = _first(SWITCH, functions)
    if switch:
        commands.append({"code": switch, "value": True})
    if mode == "resume":
        if "scene" not in (functions.get("work_mode") or {}).get("range", ()):
            raise LightsError(f"{light['name']} has no effects.")
        return commands + [{"code": "work_mode", "value": "scene"}]
    if "scene_data_v2" not in functions:
        raise LightsError(
            f"{light['name']} doesn't take custom effects through the Tuya cloud. "
            "Play a saved one with lights_animation, or effect 'resume' for the app's last one."
        )
    units_spec = functions["scene_data_v2"].get("scene_units") or {}
    smax = int((units_spec.get("s") or {}).get("max", 1000))
    vmax = int((units_spec.get("v") or {}).get("max", 1000))
    v = max(1, _to_raw(100 if brightness is None else brightness, 0, vmax))
    duration = max(1, min(100, round(101 - speed)))  # Tuya: bigger is slower
    units = []
    for colour in colours:
        kind, value = _parse_requested_colour(colour)
        unit = {"unit_change_mode": "gradient" if mode == "fade" else "jump",
                "unit_switch_duration": duration, "unit_gradient_duration": duration}
        if kind == "white":
            unit.update(h=0, s=0, v=0, bright=v, temperature=_to_raw(value, 0, 1000))
        else:
            h, s = value
            unit.update(h=h, s=round(s * smax), v=v, bright=0, temperature=0)
        units.append(unit)
    return commands + [
        {"code": "work_mode", "value": "scene"},
        # scenes go as a JSON object; the cloud answers "type is incorrect" to a string
        {"code": "scene_data_v2", "value": {"scene_num": 8, "scene_units": units}},
    ]


@_tool
def lights_effect(light: str, effect: str = "fade", colours="rainbow", speed=50, brightness=None) -> str:
    """Animate lights through colours (fade or jump), or resume the app's last effect."""
    mode = (effect or "fade").strip().lower()
    if mode not in ("fade", "jump", "resume"):
        raise LightsError("effect must be 'fade', 'jump' or 'resume'.")
    speed = _as_number("speed", speed if speed not in (None, "") else 50)
    brightness = _as_number("brightness", brightness)
    if isinstance(colours, str):
        palette = PALETTES.get(colours.strip().lower())
        colours = palette or [c for c in colours.replace(";", ",").split(",") if c.strip()]
    colours = [str(c).strip() for c in colours or () if str(c).strip()] or PALETTES["rainbow"]
    if mode != "resume":
        if len(colours) < 2:
            raise LightsError("an effect needs at least two colours.")
        if len(colours) > MAX_EFFECT_COLOURS:
            raise LightsError(f"at most {MAX_EFFECT_COLOURS} colours per effect.")
        for c in colours:
            _parse_requested_colour(c)
    print(f"[lights] lights_effect {light!r}: {mode} {colours} speed={speed} brightness={brightness}")
    return _send(_resolve(light), lambda l: _effect_commands(l, mode, colours, speed, brightness))


# ---- saved animations ----
#
# The Tuya cloud can't list the scenes kept inside the Calex app, so the agent
# keeps its own library: the user picks an animation in the app, the agent
# saves the raw value the light is playing, and plays it back by name later.
# Bulbs hold theirs in scene_data_v2 (standard command, a JSON object); the
# RGBIC strip in dreamlight_scene_mode (data point 51, base64 bytes), which the
# standard instruction set hides, so it's read and written through the thing
# model's shadow properties instead.

ANIMATIONS_PATH = WORKSPACE_ROOT / "state" / "light_animations.json"
ANIMATION_CODES = ("dreamlight_scene_mode", "scene_data_v2")
_anim_lock = threading.Lock()


def _load_animations() -> dict:
    try:
        data = json.loads(ANIMATIONS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_animations(animations: dict):
    ANIMATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = ANIMATIONS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(animations, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(ANIMATIONS_PATH)


def _shadow(device_id: str) -> dict:
    """{code: value} for every data point, including ones the standard set hides."""
    result = _check(_connect().cloudrequest(f"/v2.0/cloud/thing/{device_id}/shadow/properties"))
    return {p["code"]: p.get("value") for p in (result.get("result") or {}).get("properties") or () if "code" in p}


def _issue(device_id: str, properties: dict):
    """Write data points by code through the thing model (reaches hidden ones)."""
    _check(_connect().cloudrequest(
        f"/v2.0/cloud/thing/{device_id}/shadow/properties/issue",
        post={"properties": json.dumps(properties)},
    ))


def _find_animation(name: str, animations: dict) -> str:
    term = " ".join((name or "").lower().split())
    if not term:
        raise LightsError("say which animation.")
    if term in animations:
        return term
    partial = [n for n in animations if term in n]
    if len(partial) == 1:
        return partial[0]
    saved = ", ".join(sorted(animations)) or "none yet"
    if partial:
        raise LightsError(f"'{name}' matches several animations: {', '.join(partial)}.")
    raise LightsError(f"no saved animation called '{name}'. Saved: {saved}.")


def _describe_animations(animations: dict) -> str:
    if not animations:
        return (
            "No saved animations yet. Pick one in the Calex app, then save it "
            "with action 'save' and a name."
        )
    return "\n".join(
        f"{name} (from {a.get('light_name', '?')}, saved {a.get('saved', '?')[:10]})"
        for name, a in sorted(animations.items())
    )


def _save_current(name: str, light: str) -> str:
    name = " ".join((name or "").lower().split())
    if not name:
        raise LightsError("give the animation a name to save it under.")
    targets = _resolve(light or "all")
    with_anim = []
    for t in targets:
        if not t["online"]:
            continue
        # the strip's scene is only in the shadow; the bulb's scene_data_v2 only
        # in the standard status (its shadow names it differently)
        props = {**_shadow(t["id"]), **_status(t["id"])}
        code = _first(ANIMATION_CODES, props)
        if code and props.get("work_mode") == "scene" and props.get(code):
            with_anim.append((t, code, props[code]))
    if not with_anim:
        raise LightsError(
            f"{', '.join(t['name'] for t in targets) if light else 'No light'} isn't playing "
            "an animation right now. Pick one in the Calex app first, then save it."
        )
    if len(with_anim) > 1:
        names = ", ".join(t["name"] for t, _, _ in with_anim)
        raise LightsError(f"several lights are playing animations ({names}); say which one to save.")
    target, code, value = with_anim[0]
    with _anim_lock:
        animations = _load_animations()
        replaced = name in animations
        animations[name] = {
            "light_id": target["id"], "light_name": target["name"], "category": target["category"],
            "code": code, "value": value, "saved": datetime.now().isoformat(timespec="seconds"),
        }
        _save_animations(animations)
    return f"{'Replaced' if replaced else 'Saved'} '{name}' from {target['name']}."


def _play_commands(animation: dict):
    """build() for _send: plays a saved animation on one light."""
    def build(light: dict) -> list[dict]:
        code = animation["code"]
        if code == "scene_data_v2":
            if "scene_data_v2" not in _device_functions(light["id"]):
                raise LightsError("it can't play a bulb animation.")
            value = _parse_colour(animation["value"]) or animation["value"]
            return [{"code": "switch_led", "value": True}, {"code": "work_mode", "value": "scene"},
                    {"code": "scene_data_v2", "value": value}]
        if light["id"] != animation["light_id"] and code not in _shadow(light["id"]):
            raise LightsError("it can't play a strip animation.")
        _issue(light["id"], {"switch_led": True, "work_mode": "scene", code: animation["value"]})
        return []  # already sent through the thing model
    return build


@_tool
def lights_animation(action: str = "list", name: str = "", light: str = "") -> str:
    """Save the animation a light is playing, play a saved one, list or delete them."""
    action = (action or "list").strip().lower()
    print(f"[lights] lights_animation {action} {name!r} on {light!r}")
    if action == "list":
        return _describe_animations(_load_animations())
    if action == "save":
        return _save_current(name, light)
    if action == "delete":
        with _anim_lock:
            animations = _load_animations()
            key = _find_animation(name, animations)
            del animations[key]
            _save_animations(animations)
        return f"Deleted '{key}'."
    if action == "play":
        animations = _load_animations()
        key = _find_animation(name, animations)
        animation = animations[key]
        if light:
            targets = _resolve(light)
        else:  # the light it was saved from
            targets = [l for l in _all_lights() if l["id"] == animation["light_id"]]
            if not targets:
                raise LightsError(f"{animation.get('light_name')} is gone from the account; say which light.")
        result = _send(targets, _play_commands(animation))
        return result.replace("Done:", f"Playing '{key}' on", 1)
    raise LightsError("action must be 'list', 'play', 'save' or 'delete'.")


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "lights_list",
            "description": (
                "Lists the user's smart lights (a Calex bulb and a Calex LED strip, "
                "via Tuya) with their names and current state: on/off, brightness %, "
                "colour or white temperature, any running effect or off-timer, or offline."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lights_set",
            "description": (
                "Controls the user's smart lights: on/off, brightness, colour, white "
                "temperature, a preset mood, and an off-timer. Setting brightness, colour, "
                "temperature or a preset also turns the light on. Change the lights only "
                "when the user asks or a routine they set up calls for it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "light": {
                        "type": "string",
                        "description": (
                            "Which light: its name as lights_list shows it, part of a name "
                            "(e.g. 'bedroom'), 'bulb', 'strip', or 'all'."
                        ),
                    },
                    "on": {"type": "boolean", "description": "true to switch on, false to switch off."},
                    "brightness": {
                        "type": "integer",
                        "description": "Brightness 1-100 (%). 0 switches the light off.",
                    },
                    "colour": {
                        "type": "string",
                        "description": (
                            "A colour: #RRGGBB or a name (red, orange, amber, yellow, lime, green, "
                            "teal, cyan, sky blue, blue, indigo, purple, violet, magenta, pink). "
                            "'warm white', 'white', 'cool white' or 'daylight' switch back to white light."
                        ),
                    },
                    "temperature": {
                        "type": "integer",
                        "description": "White colour temperature 0-100: 0 warmest (cosy yellow), 100 coolest (bluish daylight).",
                    },
                    "preset": {
                        "type": "string",
                        "enum": list(PRESETS),
                        "description": (
                            "A ready-made mood: night (5% warmest), cosy, relax, reading, focus "
                            "(bright daylight), bright, movie (dim amber), sunset, romantic. "
                            "Explicit brightness/colour/temperature override its parts."
                        ),
                    },
                    "off_in_minutes": {
                        "type": "integer",
                        "description": (
                            f"Switch the light off after this many minutes (1-{MAX_TIMER_MINUTES}), "
                            "using the light's own timer; it also switches the light on now. 0 cancels a timer."
                        ),
                    },
                },
                "required": ["light"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lights_effect",
            "description": (
                "Plays an animated colour effect: 'fade' blends smoothly between colours, "
                "'jump' snaps between them. Only the bulb takes custom effects; the LED "
                "strip can only 'resume' the effect last chosen in the Calex app. Use "
                "lights_set to go back to a steady colour or white."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "light": {
                        "type": "string",
                        "description": "Which light: a name, part of a name, 'bulb', 'strip' or 'all'.",
                    },
                    "effect": {
                        "type": "string",
                        "enum": ["fade", "jump", "resume"],
                        "description": "fade (smooth), jump (snappy), or resume (the app's last effect). Defaults to fade.",
                    },
                    "colours": {
                        "type": "string",
                        "description": (
                            f"A palette ({', '.join(PALETTES)}) or 2-{MAX_EFFECT_COLOURS} comma-separated "
                            "colours, e.g. 'red, blue, purple'. Defaults to rainbow."
                        ),
                    },
                    "speed": {"type": "integer", "description": "1 (slow) to 100 (fast). Defaults to 50."},
                    "brightness": {"type": "integer", "description": "Brightness 1-100 (%). Defaults to 100."},
                },
                "required": ["light"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lights_animation",
            "description": (
                "The user's saved light animations (the Calex app's moving effects, "
                "including the LED strip's RGBIC ones). 'play' plays one by name; "
                "'list' shows what's saved; 'save' captures the animation a light is "
                "playing right now (the user picks it in the Calex app, then asks you "
                "to save it) under a name; 'delete' removes one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["play", "list", "save", "delete"],
                        "description": "What to do. Defaults to list.",
                    },
                    "name": {
                        "type": "string",
                        "description": "The animation's name (part of it is enough to play or delete).",
                    },
                    "light": {
                        "type": "string",
                        "description": (
                            "play: which light (defaults to the one it was saved from). "
                            "save: which light to capture from, if more than one is animating."
                        ),
                    },
                },
                "required": ["action"],
            },
        },
    },
]

FUNCTIONS = {
    "lights_list": lights_list, "lights_set": lights_set,
    "lights_effect": lights_effect, "lights_animation": lights_animation,
}
