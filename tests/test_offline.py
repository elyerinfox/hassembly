"""Checking without the real Home Assistant: statically, and with a snapshot of only what is used."""

import json

import pytest

from hassembly import Automation, BinarySensor, Light, actions as do, cli, conditions as when, triggers as on
from hassembly.core import Synthesized
from hassembly.hass import Snapshot
from hassembly.validate import check_ids, validate
from test_validate import SNAPSHOT

LAMP = Light("color")


def codes(snapshot=None, **parts):
    parts = {"triggers": [], "actions": [], **parts}
    return [f.code for f in validate(snapshot, [Automation(id="a", filepath="a.yaml", alias="A", **parts).synth()])]


@pytest.mark.parametrize(("parts", "expected"), [
    ({"triggers": [on.state(LAMP, to="on", id="x")], "conditions": [when.triggered_by("x")], "actions": [LAMP.turn_on()]}, []),
    ({"conditions": [when.triggered_by("x")]}, ["unknown-trigger-id"]),
    ({"conditions": [when.template("{{ broken")]}, ["template-syntax"]),
    ({"triggers": [on.state(BinarySensor("door"), to="open")]}, ["impossible-state"]),
    ({"triggers": [on.state(BinarySensor("door"), to=["on", "unavailable"])]}, []),
    ({"triggers": [on.state(LAMP, attribute="effect", to="rainbow")]}, []),
    ({"actions": [do.action("no.such", target=LAMP)]}, []),  # cannot be known without Home Assistant
])
def test_static(parts, expected):
    assert codes(**parts) == expected


def test_a_partial_snapshot_gives_the_same_verdicts_and_nothing_else(tmp_path):
    config = Automation(id="a", filepath="a.yaml", alias="A", triggers=[on.state(LAMP, to="on")],
                        conditions=[Light("gone").state == "on"], actions=[LAMP.turn_on(brightness_pct=5), Light.in_area("den").turn_on(brightness_pct=1)]).synth()
    partial = SNAPSHOT.only([config.config])
    assert set(partial.states) == {"light.color", "light.gone", "light.white"} and set(partial.entities) == {"light.color", "light.white"}
    assert set(partial.devices) == {"d1"} and partial.areas == {"den": "Den"} and set(partial.services) == {"light"}
    partial.save(tmp_path / "s.json")
    loaded = Snapshot.load(tmp_path / "s.json")
    assert loaded.partial and "climate" not in (tmp_path / "s.json").read_text()
    [missing] = [f for f in validate(loaded, [Synthesized({"id": "b", "conditions": [
        {"condition": "template", "value_template": "{{ is_state('switch.fan', 'on') }}"}]}, {})])]
    assert missing.code == "unknown-entity" and "take a new one" in missing.message
    assert [f.code for f in validate(loaded, [config])] == [f.code for f in validate(SNAPSHOT, [config])]


def test_no_id_twice():
    mine = [Synthesized({"id": "1", "alias": "Mine"}, {}), Synthesized({"id": "2", "alias": "Fine"}, {})]
    [finding] = check_ids(mine, [{"id": "1", "alias": "Theirs"}, {"alias": "no id"}])
    assert finding.code == "duplicate-id" and "Theirs" in finding.message and finding.automation == "Mine"


def test_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text("from hassembly import App, RawAutomation\n"
                                     "App().add(RawAutomation(id='1', filepath='a.yaml', config={'alias': 'A'}))\n")
    (tmp_path / "shared.yaml").write_text("- id: '1'\n  alias: Shared\n")
    assert cli.main(["validate", "--static"]) == 0
    assert "1 automations checked without knowing your entities: 0 errors" in capsys.readouterr().out
    assert cli.main(["validate", "--static", "--beside", "shared.yaml"]) == 1
    assert "duplicate-id" in capsys.readouterr().out
    assert cli.main(["validate", "--container"]) == 2
    (tmp_path / "hass.context.json").write_text(json.dumps({"schema": 1, **SNAPSHOT.model_dump()}))
    assert cli.main(["validate", "--offline"]) == 0
    assert "checked against a snapshot of Home Assistant test" in capsys.readouterr().out
