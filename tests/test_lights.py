"""The lights tools against a fake Tuya cloud shaped like the user's real devices
(2026-11): a Calex A60 bulb on the _v2 codes with custom scenes, and a Calex
LED strip on the old code names but the 0-1000 scale, with no scene data."""

import json

import pytest

from amadeus_amth.tools import lights_tool as lt

HSV_1000 = '{"h":{"min":0,"max":360},"s":{"min":0,"max":1000},"v":{"min":0,"max":1000}}'
BULB_FUNCTIONS = [
    {"code": "switch_led", "values": "{}"},
    {"code": "work_mode", "values": '{"range":["white","colour","scene","music"]}'},
    {"code": "bright_value_v2", "values": '{"min":10,"max":1000}'},
    {"code": "temp_value_v2", "values": '{"min":0,"max":1000}'},
    {"code": "colour_data_v2", "values": HSV_1000},
    {"code": "scene_data_v2", "values": '{"scene_num":{"min":1,"max":8},"scene_units":{"s":{"max":1000},"v":{"max":1000}}}'},
    {"code": "countdown_1", "values": '{"min":0,"max":86400}'},
]
STRIP_FUNCTIONS = [
    {"code": "switch_led", "values": "{}"},
    {"code": "work_mode", "values": '{"range":["white","colour","scene","music"]}'},
    {"code": "bright_value", "values": '{"min":10,"max":1000}'},
    {"code": "temp_value", "values": '{"min":0,"max":1000}'},
    {"code": "colour_data", "values": HSV_1000},
    {"code": "countdown", "values": '{"min":0,"max":86400}'},
]


class FakeCloud:
    token = "t"

    def __init__(self):
        self.status = {
            "bulb": {"switch_led": True, "work_mode": "white", "bright_value_v2": 505, "temp_value_v2": 0, "countdown_1": 0},
            "strip": {"switch_led": True, "work_mode": "colour", "colour_data": '{"h":30,"s":1000,"v":500}', "countdown": 1200},
            "desk": {"switch_led": False},
        }
        self.batches = {}   # id -> [[command, ...], ...] in the order sent
        self.issued = {}    # id -> [properties, ...] written through the shadow

    def getdevices(self, verbose=False):
        def dev(id, name, category, online=True):
            return {"id": id, "name": name, "online": online, "category": category,
                    "status": [{"code": k, "value": v} for k, v in self.status.get(id, {}).items()]}
        return {"success": True, "result": [
            dev("bulb", "Bedroom A", "dj"), dev("strip", "Calex Smart LED Strip 10M RGBIC+CCT\t", "dd"),
            dev("desk", "Desk", "dj"), dev("hall", "Hall", "dj", online=False),
            dev("plug", "Kettle plug", "cz"),
        ]}

    def getstatus(self, id):
        return {"success": True, "result": [{"code": k, "value": v} for k, v in self.status[id].items()]}

    def getfunctions(self, id):
        return {"success": True, "result": {"functions": STRIP_FUNCTIONS if id == "strip" else BULB_FUNCTIONS}}

    def sendcommand(self, id, commands):
        self.batches.setdefault(id, []).append(commands["commands"])
        return {"success": True, "result": True}

    def cloudrequest(self, uri, query=None, post=None):
        """The thing-model shadow: the strip's hidden RGBIC scene lives here."""
        id = uri.split("/")[4]
        if uri.endswith("/shadow/properties/issue"):
            props = json.loads(post["properties"])
            self.issued.setdefault(id, []).append(props)
            self.status[id].update(props)
            return {"success": True, "result": {}}
        hidden = {"dreamlight_scene_mode"} if id == "strip" else set()
        props = [{"code": k, "value": v} for k, v in self.status[id].items()
                 if k in hidden or not k.startswith("scene_data")]
        return {"success": True, "result": {"properties": props}}

    def sent(self, id):
        """Everything sent to a device, merged: {code: value}."""
        return {c["code"]: c["value"] for batch in self.batches.get(id, []) for c in batch}


@pytest.fixture
def cloud(monkeypatch, workspace):
    fake = FakeCloud()
    monkeypatch.setattr(lt, "_cloud", fake)
    monkeypatch.setattr(lt, "_devices", (0.0, []))
    monkeypatch.setattr(lt, "_functions", {})
    return fake


def test_unconfigured(monkeypatch):
    monkeypatch.setattr(lt, "_cloud", None)
    monkeypatch.delenv("TUYA_API_KEY", raising=False)
    assert "aren't set up" in lt.lights_list()


def test_expired_subscription_is_reported(cloud, monkeypatch):
    monkeypatch.setattr(cloud, "getdevices", lambda verbose=False: {
        "success": False, "code": 28841002, "msg": "IoT Core service subscription has expired.", "result": []})
    assert "IoT Core service subscription has expired" in lt.lights_list()


def test_list_uses_each_devices_real_ranges(cloud):
    text = lt.lights_list()
    assert "Kettle plug" not in text
    assert "Bedroom A (bulb): on, 50%, white, temperature 0 (0 warm, 100 cool)" in text
    # the strip's old-named codes run 0-1000, not 0-255; its name loses the stray tab
    assert "Calex Smart LED Strip 10M RGBIC+CCT (LED strip): on, 50%, colour orange #ff8000, switches off in 20 min" in text
    assert "Desk (bulb): off" in text and "Hall (bulb): offline" in text


def test_names_kinds_and_offline(cloud):
    assert lt.lights_set("bedroom", on=False) == "Done: Bedroom A."
    assert cloud.sent("bulb") == {"switch_led": False, "countdown_1": 0}
    assert lt.lights_set("the strip", on=True) == "Done: Calex Smart LED Strip 10M RGBIC+CCT."
    assert "Hall: offline" in lt.lights_set("all", on=True)
    assert "no light called 'garage'" in lt.lights_set("garage", on=True)
    assert "nothing to change" in lt.lights_set("desk")


def test_brightness_follows_the_mode(cloud):
    lt.lights_set("bulb", brightness=100)
    assert cloud.sent("bulb") == {"switch_led": True, "bright_value_v2": 1000}
    lt.lights_set("strip", brightness="20%")  # colour mode: v, hue kept, strip's own code
    assert json.loads(cloud.sent("strip")["colour_data"]) == {"h": 30, "s": 1000, "v": 200}
    lt.lights_set("desk", brightness=0)
    assert cloud.sent("desk") == {"switch_led": False, "countdown_1": 0}


def test_colours_whites_and_presets(cloud):
    lt.lights_set("bulb", colour="blue")  # keeps its 50% brightness
    sent = cloud.sent("bulb")
    assert sent["work_mode"] == "colour"
    assert json.loads(sent["colour_data_v2"]) == {"h": 240, "s": 1000, "v": 500}
    lt.lights_set("strip", color="warm white", brightness=60)
    assert cloud.sent("strip") == {"switch_led": True, "work_mode": "white", "temp_value": 0, "bright_value": 604}
    lt.lights_set("desk", preset="focus")
    assert cloud.sent("desk")["temp_value_v2"] == 1000 and cloud.sent("desk")["bright_value_v2"] == 1000
    assert "unknown colour" in lt.lights_set("desk", colour="chartreuse-ish")
    assert "unknown preset" in lt.lights_set("desk", preset="disco")


def test_timer_goes_in_its_own_request(cloud):
    assert lt.lights_set("strip", off_in_minutes=30).startswith("Done")
    # the strip zeroes its countdown if the switch command shares a batch
    assert cloud.batches["strip"] == [[{"code": "switch_led", "value": True}], [{"code": "countdown", "value": 1800}]]
    lt.lights_set("bulb", off_in_minutes=0)  # cancelling doesn't switch it on
    assert cloud.batches["bulb"] == [[{"code": "countdown_1", "value": 0}]]


def test_effects(cloud):
    assert lt.lights_effect("bulb", "fade", "red, blue", speed=100) == "Done: Bedroom A."
    batch = cloud.batches["bulb"][0]
    assert {"code": "work_mode", "value": "scene"} in batch
    scene = next(c["value"] for c in batch if c["code"] == "scene_data_v2")
    assert isinstance(scene, dict)  # a JSON string is refused as "type is incorrect"
    assert [(u["h"], u["unit_change_mode"], u["unit_switch_duration"]) for u in scene["scene_units"]] == [
        (0, "gradient", 1), (240, "gradient", 1)]
    assert "doesn't take custom effects" in lt.lights_effect("strip", "jump", "party")
    assert lt.lights_effect("strip", "resume").startswith("Done")
    assert cloud.sent("strip")["work_mode"] == "scene"
    assert "at least two colours" in lt.lights_effect("bulb", "fade", "red")


STRIP_SCENE = "ATcKWlpgAABkADNYABhkAQBFAONeAKww"
BULB_SCENE = '{"scene_num":8,"scene_units":[{"h":240}]}'


def test_animations_save_and_play(cloud):
    assert "No saved animations yet" in lt.lights_animation("list")
    assert "isn't playing an animation" in lt.lights_animation("save", "flow", "strip")

    # the user picks an effect in the app; the agent captures it
    cloud.status["strip"].update(work_mode="scene", dreamlight_scene_mode=STRIP_SCENE)
    assert lt.lights_animation("save", "Rainbow  Flow") == "Saved 'rainbow flow' from Calex Smart LED Strip 10M RGBIC+CCT."
    cloud.status["bulb"].update(work_mode="scene", scene_data_v2=BULB_SCENE)
    assert "several lights are playing" in lt.lights_animation("save", "x")
    assert lt.lights_animation("save", "ocean", "bulb").startswith("Saved 'ocean' from Bedroom A")
    assert "rainbow flow (from Calex" in lt.lights_animation("list")

    # later, back to plain colour, then played by part of its name
    cloud.status["strip"].update(work_mode="colour", dreamlight_scene_mode="other")
    assert lt.lights_animation("play", "rainbow") == "Playing 'rainbow flow' on Calex Smart LED Strip 10M RGBIC+CCT."
    assert cloud.issued["strip"][-1] == {"switch_led": True, "work_mode": "scene", "dreamlight_scene_mode": STRIP_SCENE}
    assert lt.lights_animation("play", "ocean").startswith("Playing 'ocean' on Bedroom A")
    scene = next(c["value"] for c in cloud.batches["bulb"][-1] if c["code"] == "scene_data_v2")
    assert scene == json.loads(BULB_SCENE)

    # a strip animation can't go on a bulb, nor the other way round
    assert "can't play a strip animation" in lt.lights_animation("play", "rainbow", "bulb")
    assert "can't play a bulb animation" in lt.lights_animation("play", "ocean", "strip")
    assert "no saved animation called 'disco'" in lt.lights_animation("play", "disco")
    assert lt.lights_animation("delete", "ocean") == "Deleted 'ocean'."
    assert "ocean" not in lt.lights_animation("list")


def test_one_lights_tool_dispatches_every_action(cloud):
    assert lt.lights("set", "bedroom", on=False) == "Done: Bedroom A."
    assert cloud.sent("bulb") == {"switch_led": False, "countdown_1": 0}
    assert "Desk (bulb): off" in lt.lights("status") and "animations" in lt.lights("status").lower()
    assert lt.lights("effect", "bulb", effect="fade", colours="red, blue") == "Done: Bedroom A."
    assert "say which light" in lt.lights("set")
    assert "action must be one of" in lt.lights("dance")
    assert [s["function"]["name"] for s in lt.SCHEMAS] == ["lights"]
