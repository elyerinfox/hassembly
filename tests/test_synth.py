import datetime as dt

import pytest

from hassembly import (
    Action, App, Automation, InputBoolean, Light, RawAutomation, Secret, Switch, SynthError, actions as do,
    conditions as when, triggers as on, yamlio,
)

LAMP, DESK = Light("lamp"), Light("desk")


def build(**options):
    options = {"alias": "A", "triggers": [on.state(LAMP, to="on")], "actions": [LAMP.turn_off()], **options}
    return Automation(id="a", filepath="automations/a.yaml", **options).synth().config


def test_only_given_options_are_rendered():
    assert build() == {
        "id": "a", "alias": "A",
        "triggers": [{"trigger": "state", "entity_id": "light.lamp", "to": "on"}],
        "actions": [{"action": "light.turn_off", "target": {"entity_id": "light.lamp"}}],
    }


def test_none_is_a_value():
    assert build(triggers=[on.state(LAMP, to=None)])["triggers"][0]["to"] is None


def test_empty_data_is_kept_when_asked_for():
    assert build(actions=[LAMP.turn_off(data={})])["actions"][0]["data"] == {}


def test_condition_operators():
    a, b, c = (when.state(LAMP, s) for s in ("on", "off", "unknown"))
    config = build(conditions=[(a | b | c) & ~a])["conditions"][0]
    assert config["condition"] == "and"
    assert [len(x["conditions"]) for x in config["conditions"]] == [3, 1]
    assert config["conditions"][1]["condition"] == "not"


def test_durations_and_templates():
    config = build(
        triggers=[on.state(LAMP, to="on", for_=dt.timedelta(hours=26, seconds=5))],
        actions=[do.wait_template(f"{{{{ is_state('{DESK}', 'on') }}}}", timeout=dt.timedelta(minutes=1))])
    assert config["triggers"][0]["for"] == "26:00:05"
    assert config["actions"][0] == {"wait_template": "{{ is_state('light.desk', 'on') }}", "timeout": "00:01:00"}


@pytest.mark.parametrize("mistake", [
    lambda: LAMP.turn_on(brightness_pct=130),
    lambda: LAMP.turn_on(rgb_color=[1, 2, 3], color_temp_kelvin=3000),
    lambda: LAMP.turn_on(brightnes_pct=10),
    lambda: LAMP.turn_off(brightness_pct=10),
    lambda: LAMP.turn_on(brightness_pct=True),
    lambda: on.state("light.lamp"),
    lambda: on.state(LAMP, two="on"),
    lambda: build(max="3", mode="queued"),
    lambda: build(aliass="B"),
    lambda: Light("switch.fan"),
    lambda: Light("Bad Name"),
    lambda: Light.group(LAMP, Switch("fan")),
    lambda: do.repeat(LAMP.turn_on()),
    lambda: do.delay(second=5),
    lambda: build(mode="serial"),
    lambda: build(max=3),
    lambda: build(triggers=[when.state(LAMP, "on")]),
    lambda: build(actions=[on.state(LAMP, to="on")]),
])
def test_mistakes_fail_in_python(mistake):
    with pytest.raises((SynthError, ValueError, TypeError)):
        mistake()


class Hall(Automation):
    id = "hall"
    filepath = "automations/hall.yaml"
    alias = "Hall"
    triggers = [on.state(LAMP, to="on")]
    actions = [
        do.if_(when.state(LAMP, "on"), [
            DESK.turn_on(),
        ]),
    ]
    mode = "restart"


def line(source):
    assert source.file == __file__
    with open(__file__) as file:
        return file.read().splitlines()[source.line - 1]


def test_subclass_declares_fields_as_class_attributes():
    item = App().add(Hall).synth()[0]
    assert item.filepath == "automations/hall.yaml"
    assert list(item.config) == ["id", "alias", "triggers", "actions", "mode"]
    assert "DESK.turn_on()" in line(item.source_of(("actions", 0, "then", 0, "target", "entity_id")))
    assert "class Hall(" in line(item.source_of(("mode",)))


def test_subclass_of_a_subclass_and_annotated_overrides():
    class Louder(Hall):
        id = "louder"
        alias: str = "Louder"

    class Loudest(Louder):
        alias = "Loudest"

    assert Louder().synth().config["alias"] == "Louder" and Loudest().synth().config["alias"] == "Loudest"
    assert Loudest().synth().config["mode"] == "restart" and Hall().synth().config["alias"] == "Hall"


def test_reusable_automation_builds_from_its_own_fields():
    class Follow(Automation):
        leader: Light
        steps: list[Action]
        mode = "restart"

        def build(self):
            self.triggers = [on.state(self.leader, to="on")]
            self.actions = self.steps

    class DeskFollowsLamp(Follow):
        id = "follow"
        filepath = "automations/follow.yaml"
        alias = "Desk follows lamp"
        leader = LAMP
        steps = [DESK.turn_on()]

    config = DeskFollowsLamp().synth().config
    assert config["triggers"][0]["entity_id"] == "light.lamp" and config["actions"][0]["target"] == {"entity_id": "light.desk"}
    assert set(config) == {"id", "alias", "triggers", "actions", "mode"}  # its own fields stay out of the YAML


@pytest.mark.parametrize("change", [
    {"filepath": "../up.yaml"}, {"filepath": "/abs.yaml"}, {"filepath": "a/.hidden/b.yaml"}, {"filepath": "a//b.yaml"},
    {"filepath": "automations/a.yml"}, {"filepath": "automations/secrets.yaml"}, {"filepath": "a\\b.yaml"}, {"mode": "serial"},
    {"triggers": [LAMP.turn_on()]}, {"filepath": None},
])
def test_bad_declarations_name_the_class_and_line(change):
    bad = type("Bad", (Hall,), {"__module__": __name__, **change})
    with pytest.raises(SynthError, match=rf"test_synth.py:\d+: 1 validation error for Bad\n{next(iter(change))}"):
        App().add(bad)


def test_filepath_is_required():
    class Nowhere(Automation):
        id = "x"
        alias = "X"

    with pytest.raises(SynthError, match="filepath\n  Field required"):
        App().add(Nowhere)


def test_forgotten_triggers_are_reported():
    with pytest.raises(SynthError, match="has no triggers"):
        Automation(id="a", filepath="a.yaml", alias="A", actions=[]).synth()


def test_aspects_and_duplicates():
    def raw(id, filepath):
        return RawAutomation(id=id, filepath=filepath, config={"alias": id})

    class Prefix:
        def visit(self, automation):
            automation.config["alias"] = "House " + automation.config["alias"]

    app = App().add(raw("1", "a.yaml"), raw("2", "b.yaml"))
    app.add_aspect(Prefix())
    for _ in range(2):  # synthesizing twice must not apply aspects twice
        assert [i.config["alias"] for i in app.synth()] == ["House 1", "House 2"]
    with pytest.raises(SynthError, match="duplicate automation id '1'"):
        App().add(raw("1", "a.yaml"), raw("1", "b.yaml")).synth()
    with pytest.raises(SynthError, match="duplicate automation filepath 'A.yaml'"):
        App().add(raw("1", "a.yaml"), raw("2", "A.yaml")).synth()


def test_yaml_round_trip_keeps_yaml11_traps():
    config = [{"id": "1", "a": "on", "b": "10:30:00", "c": "0x1F", "d": 1.0, "e": True, "f": None, "g": "é 💧\n b ",
               "h": Secret("hook"), "i": "1_000", "j": "", "k": "null"}]
    text = yamlio.dump(config)
    assert "!secret 'hook'" in text
    back = yamlio.loads(text)
    assert back == config and type(back[0]["d"]) is float


def test_yaml_rejects_duplicate_keys():
    with pytest.raises(yamlio.yaml.YAMLError, match="duplicate key"):
        yamlio.loads("- id: a\n  id: b\n")


def test_purpose_specific():
    boolean = InputBoolean("pause")
    assert when.purpose("switch.is_off", boolean, behavior="any", for_="00:00:00").config == {
        "condition": "switch.is_off", "target": {"entity_id": "input_boolean.pause"},
        "options": {"behavior": "any", "for": "00:00:00"}}
