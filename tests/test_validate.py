"""Validation rules against a small hand-written snapshot. test_hass.py repeats the essentials on a real one."""

import pytest

from hassembly.core import Synthesized
from hassembly.hass import Snapshot
from hassembly.validate import validate


def state(value, **attributes):
    return {"state": value, "attributes": attributes}


def entry(id, device=None, area=None, disabled=None):
    return {"id": id * 32, "device_id": device, "area_id": area, "disabled_by": disabled, "labels": []}


COLOR = {"attribute": {"supported_color_modes": ["hs", "rgb"]}}
SNAPSHOT = Snapshot(
    version="test", taken_at=0,
    states={
        "light.color": state("on", supported_color_modes=["hs", "color_temp"], supported_features=32,
                             min_color_temp_kelvin=2000, max_color_temp_kelvin=6500, brightness=10),
        "light.white": state("on", supported_color_modes=["brightness"], supported_features=0),
        "light.gone": state("unavailable", supported_color_modes=["brightness"], supported_features=0),
        "climate.den": state("heat", hvac_modes=["heat", "off"], min_temp=7, max_temp=30, supported_features=1),
        "sensor.word": state("cloudy"), "sensor.power": state("12.5"),
        "input_boolean.party": state("off"), "input_number.n": state("1", min=0, max=5),
        "switch.fan": state("off"),
    },
    entities={
        "light.color": entry("a", device="d1"), "light.white": entry("b", area="den"),
        "switch.rack": entry("c", disabled="user"),
    },
    devices={"d1": {"name": "Lamp", "name_by_user": None, "area_id": None, "disabled_by": None, "labels": []},
             "remote": {"name": "Remote", "name_by_user": None, "area_id": None, "disabled_by": None, "labels": []}},
    areas={"den": "Den"}, floors={}, labels={},
    services={
        "light": {"turn_on": {"target": {"entity": [{"domain": ["light"]}]}, "fields": {
            "brightness_pct": {"selector": {"number": {"min": 0, "max": 100}}},
            "rgb_color": {"filter": COLOR, "selector": {"color_rgb": {}}},
            "color_temp_kelvin": {"selector": {"color_temp": {}}},
            "more": {"fields": {"flash": {"selector": {"select": {"options": ["short", "long"]}}},
                                "transition": {"filter": {"supported_features": [32]}, "selector": {"number": {"min": 0, "max": 300}}}}}}}},
        "climate": {
            "set_hvac_mode": {"target": {"entity": [{"domain": ["climate"]}]}, "fields": {"hvac_mode": {"required": True}}},
            "set_temperature": {"target": {"entity": [{"domain": ["climate"], "supported_features": [1]}]}, "fields": {"temperature": {}}},
            "set_preset_mode": {"target": {"entity": [{"domain": ["climate"], "supported_features": [16]}]}, "fields": {"preset_mode": {}}}},
        "input_number": {"set_value": {"target": {"entity": [{"domain": ["input_number"]}]}, "fields": {
            "value": {"required": True, "selector": {"number": {"min": 0, "max": 9e18}}}}}},
        "scene": {"create": {"fields": {"scene_id": {"required": True}, "snapshot_entities": {"selector": {"entity": {}}}}},
                  "turn_on": {"target": {"entity": [{"domain": ["scene"]}]}, "fields": {}}},
    },
    device_triggers={"remote": [{"domain": "zha", "type": "press", "subtype": "button_1"}]},
)


def check(suppressed=None, **config):
    item = Synthesized({"id": "a", "alias": "A", **config}, {}, suppressed=suppressed)
    return [(f.level, f.code) for f in validate(SNAPSHOT, [item])]


def act(action, target=None, **data):
    return {"actions": [{"action": action, **({"target": target} if target else {}), "data": data}]}


def light(entity, **data):
    return act("light.turn_on", {"entity_id": entity}, **data)


def trigger(**node):
    return {"triggers": [node]}


ERROR = "error"
CASES = {
    "fine": (light("light.color", rgb_color=[1, 2, 3], transition=1, brightness_pct=50), []),
    "missing entity": (light("light.colr"), [(ERROR, "unknown-entity")]),
    "disabled entity": (trigger(trigger="state", entity_id="switch.rack"), [(ERROR, "entity-disabled")]),
    "unavailable": (light("light.gone"), [("warning", "entity-unavailable")]),
    "color on white bulb": (light("light.white", rgb_color=[1, 2, 3]), [(ERROR, "unsupported-field")]),
    "one of a list": (light(["light.color", "light.white"], transition=1), [(ERROR, "unsupported-field")]),
    "wrong domain": (light("switch.fan"), [(ERROR, "wrong-domain")]),
    "typo in field": (light("light.color", brightnes_pct=1), [(ERROR, "unknown-field")]),
    "undocumented field": (light("light.color", zzz=1), [("warning", "unknown-field")]),
    "field in a section": (light("light.color", flash="medium"), [(ERROR, "invalid-value")]),
    "out of range": (light("light.color", brightness_pct=101), [(ERROR, "out-of-range")]),
    "kelvin is clamped": (light("light.color", color_temp_kelvin=9000), [("warning", "out-of-range")]),
    "template is not judged": (light("light.color", brightness_pct="{{ x }}"), []),
    "unknown action": (act("light.turn_onn"), [(ERROR, "unknown-action")]),
    "missing field": (act("climate.set_hvac_mode", {"entity_id": "climate.den"}), [(ERROR, "missing-field")]),
    "impossible mode": (act("climate.set_hvac_mode", {"entity_id": "climate.den"}, hvac_mode="cool"), [(ERROR, "invalid-value")]),
    "too hot": (act("climate.set_temperature", {"entity_id": "climate.den"}, temperature=68), [(ERROR, "out-of-range")]),
    "unsupported action": (act("climate.set_preset_mode", {"entity_id": "climate.den"}, preset_mode="eco"), [(ERROR, "unsupported-action")]),
    "helper limits": (act("input_number.set_value", {"entity_id": "input_number.n"}, value=6), [(ERROR, "out-of-range")]),
    "device": (act("light.turn_on", {"device_id": "d1"}, rgb_color=[1, 2, 3]), []),
    "device without lights": (act("light.turn_on", {"device_id": "remote"}), [(ERROR, "empty-target")]),
    "missing device": (act("light.turn_on", {"device_id": "nope"}), [(ERROR, "unknown-device"), (ERROR, "empty-target")]),
    "area of white bulbs": (act("light.turn_on", {"area_id": "den"}, rgb_color=[1, 2, 3]), [(ERROR, "unsupported-field")]),
    "missing area": (act("light.turn_on", {"area_id": "dem"}), [(ERROR, "unknown-area"), (ERROR, "empty-target")]),
    "impossible state": (trigger(trigger="state", entity_id="input_boolean.party", to="On"), [(ERROR, "impossible-state")]),
    "climate state": (trigger(trigger="state", entity_id="climate.den", to="cool"), [(ERROR, "impossible-state")]),
    "not numeric": (trigger(trigger="numeric_state", entity_id="sensor.word", above=1), [(ERROR, "not-numeric")]),
    "numeric": (trigger(trigger="numeric_state", entity_id="sensor.power", above=1), []),
    "attribute": (trigger(trigger="state", entity_id="light.color", attribute="brightnes"), [("warning", "unknown-attribute")]),
    "button exists": (trigger(trigger="device", device_id="remote", domain="zha", type="press", subtype="button_1"), []),
    "button missing": (trigger(trigger="device", device_id="remote", domain="zha", type="press", subtype="button_9"),
                       [(ERROR, "unsupported-device-trigger")]),
    "template entity": (trigger(trigger="template", value_template="{{ is_state('light.nope', 'on') }}"), [(ERROR, "unknown-entity")]),
    "states.x.y": (trigger(trigger="template", value_template="{{ states.light.nope.state }}"), [(ERROR, "unknown-entity")]),
    "states.domain only": (trigger(trigger="template", value_template="{{ states.sensor | count > 1 }}"), []),
    "not an entity": (trigger(trigger="template", value_template="{{ 'readme.txt' == x }}"), []),
    "broken template": (trigger(trigger="template", value_template="{{ x "), [(ERROR, "template-syntax")]),
    "trigger id": ({"triggers": [{"trigger": "time", "at": "01:00", "id": "go"}],
                    "conditions": [{"condition": "trigger", "id": "og"}]}, [(ERROR, "unknown-trigger-id")]),
    "registry id": ({"conditions": [{"condition": "state", "entity_id": "a" * 32, "state": "on"}]}, []),
    "scene made on the fly": ({"actions": [
        {"action": "scene.create", "data": {"scene_id": "before", "snapshot_entities": ["light.color"]}},
        {"action": "scene.turn_on", "target": {"entity_id": "scene.before"}}]}, []),
    "disabled step": ({"actions": [{"action": "light.turn_on", "enabled": False, "target": {"entity_id": "light.nope"}}]}, []),
    "legacy spelling, nested": ({"action": [{"if": [{"condition": "state", "entity_id": "light.nope", "state": "on"}],
                                             "then": [{"service": "light.turn_onn"}]}]},
                                [(ERROR, "unknown-entity"), (ERROR, "unknown-action")]),
}


@pytest.mark.parametrize("name", CASES)
def test_rule(name):
    config, expected = CASES[name]
    assert check(**config) == expected


def test_suppression():
    assert check({"unknown-entity": "why not"}, **light("light.nope")) == []


def test_snapshot_round_trip(tmp_path):
    SNAPSHOT.save(tmp_path / "c.json")
    assert Snapshot.load(tmp_path / "c.json") == SNAPSHOT
