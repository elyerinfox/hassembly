"""End to end against a real Home Assistant in Docker: `pytest -m hass`."""

import subprocess
from pathlib import Path

import pytest

import hass_server
from hassembly import (
    Automation, Climate, Entity, InputBoolean, InputNumber, Light, ZhaRemote, actions as do, cli,
    conditions as when, triggers as on, yamlio,
)
from hassembly.hass import Client, HassError, Snapshot
from hassembly.validate import validate
from house import EXAMPLE, needs_house

pytestmark = pytest.mark.hass
HERE = Path(__file__).parent

BED, CEILING, WHITE = Light("bed_light"), Light("ceiling_lights"), Light("white_only")
HVAC, HEATPUMP = Climate("hvac"), Climate("heatpump")
PARTY = InputBoolean("party_mode")


@pytest.fixture(scope="module")
def server():
    with hass_server.running() as (url, token, container):
        yield url, token, container


@pytest.fixture(scope="module")
def client(server):
    with Client(server[0], server[1]) as client:
        yield client


@pytest.fixture(scope="module")
def snapshot(client):
    return Snapshot.fetch(client)


def check(client, snapshot, *, triggers=(), conditions=(), actions=()):
    item = Automation(id="t", filepath="t.yaml", alias="T", triggers=list(triggers), conditions=list(conditions),
                      actions=list(actions))
    return validate(snapshot, [item.synth()], client)


def test_valid_automation_is_clean(client, snapshot):
    assert check(
        client, snapshot,
        triggers=[on.state(BED, to="on", for_="00:01:00"), on.purpose("light.turned_on", BED, behavior="each", for_="00:00:00"),
                  on.template("{{ state_attr('climate.hvac', 'temperature') > 20 }}")],
        conditions=[when.purpose("switch.is_off", PARTY, behavior="any", for_="00:00:00"), when.time(after="22:00:00")],
        actions=[BED.turn_on(rgb_color=[255, 0, 0], effect="rainbow"), HVAC.set_hvac_mode("cool"), HVAC.set_temperature(21),
                 WHITE.turn_on(brightness_pct=20), InputNumber("target").set_value(50)],
    ) == []


@pytest.mark.parametrize(("code", "parts"), [
    ("unknown-entity", {"triggers": [on.state(Light("bed_lihgt"), to="on")]}),
    ("unsupported-field", {"actions": [WHITE.turn_on(rgb_color=[255, 0, 0])]}),
    ("unsupported-field", {"actions": [CEILING.turn_on(effect="rainbow")]}),
    ("invalid-value", {"actions": [BED.turn_on(effect="disco")]}),
    ("invalid-value", {"actions": [HEATPUMP.set_hvac_mode("cool")]}),
    ("out-of-range", {"actions": [HVAC.set_temperature(68)]}),
    ("out-of-range", {"actions": [InputNumber("target").set_value(51)]}),
    ("unsupported-action", {"actions": [HEATPUMP.set_preset_mode("eco")]}),
    ("unknown-action", {"actions": [do.action("light.turn_onn", target=BED)]}),
    ("unknown-device", {"triggers": [ZhaRemote("0" * 32).short_press("turn_on")]}),
    ("impossible-state", {"triggers": [on.state(PARTY, to="yes")]}),
    ("hass-config", {"triggers": [on.purpose("light.exploded", BED)]}),
    ("hass-config", {"actions": [do.delay("soon")]}),
])
def test_mistakes_are_caught(client, snapshot, code, parts):
    findings = check(client, snapshot, **parts)
    assert [f.code for f in findings] == [code], findings
    assert findings[0].source.file == __file__


@needs_house
def test_home_assistant_itself_parses_the_example_identically(tmp_path):
    assert cli.main(["synth", "--app", str(EXAMPLE / "app.py"), "-o", str(tmp_path)]) == 0
    run = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "python3", "-v", f"{HERE / 'ha_parse.py'}:/x/ha_parse.py:ro",
         "-v", f"{EXAMPLE}:/example:ro", "-v", f"{tmp_path}:/out:ro", hass_server.IMAGE,
         "/x/ha_parse.py", "/example/automations.original.yaml", "/out/automations"], capture_output=True, text=True)
    assert "72 automations parse identically" in run.stdout, run.stderr


@needs_house
def test_home_assistant_starts_with_the_individual_files(tmp_path):
    assert cli.main(["synth", "--app", str(EXAMPLE / "app.py"), "-o", str(tmp_path)]) == 0
    ids = {a["id"] for a in yamlio.load(EXAMPLE / "automations.original.yaml")}
    with hass_server.running(tmp_path, "automation: !include_dir_list automations/\n") as (url, token, _), Client(url, token) as client:
        states = Snapshot.fetch(client).states
        assert {s["attributes"]["id"] for e, s in states.items() if e.startswith("automation.")} == ids


@needs_house
def test_one_persons_folder_loads_beside_the_shared_file(tmp_path):
    """One person's four come from their own folder, everyone else's stay in automations.yaml."""
    assert cli.main(["synth", "--app", str(EXAMPLE / "ely_app.py"), "-o", str(tmp_path)]) == 0
    ely = {a["id"] for a in yamlio.load(tmp_path / "automations/ely")}
    original = yamlio.load(EXAMPLE / "automations.original.yaml")
    assert len(ely) == len(yamlio.yaml_files(tmp_path / "automations")) == 4
    (tmp_path / "automations.yaml").write_text(yamlio.dump([a for a in original if a["id"] not in ely]))
    lines = "".join(f"{line}\n" for line in (EXAMPLE / "configuration.yaml").read_text().splitlines()
                    if line.startswith("automation"))
    with hass_server.running(tmp_path, lines) as (url, token, _), Client(url, token) as client:
        ids = [s["attributes"]["id"] for e, s in Snapshot.fetch(client).states.items() if e.startswith("automation.")]
    assert sorted(ids) == sorted(a["id"] for a in original)


@needs_house
def test_example_against_a_house_it_does_not_match(server, monkeypatch, capsys):
    """Nothing in the example exists here, which must be reported, and only that."""
    monkeypatch.setenv("HASS_URL", server[0])
    monkeypatch.setenv("HASS_TOKEN", server[1])
    assert cli.main(["validate", "--app", str(EXAMPLE / "app.py")]) == 1
    out = capsys.readouterr().out
    print(out)
    codes = {line.split("[")[1].split("]")[0] for line in out.splitlines() if "error [" in line}
    assert codes == {"unknown-entity", "unknown-device", "unknown-area", "unknown-action", "empty-target"}
    assert "72 automations against Home Assistant 2026.12.3" in out


def test_context_then_offline(server, client, snapshot, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HASS_URL", server[0])
    monkeypatch.setenv("HASS_TOKEN", server[1])
    (tmp_path / "app.py").write_text(
        "from hassembly import App, Automation, Light, triggers as on\n"
        "class A(Automation):\n"
        "    id = 'a'\n    filepath = 'automations/a.yaml'\n    alias = 'A'\n"
        "    triggers = [on.state(Light('nope'))]\n    actions = []\n"
        "App().add(A)\n")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["context"]) == 0
    assert server[1] not in (tmp_path / "hass.context.json").read_text()
    monkeypatch.delenv("HASS_TOKEN")
    assert cli.main(["validate", "--offline"]) == 1
    assert "app.py:6: error [unknown-entity] light.nope does not exist" in capsys.readouterr().out


def test_bad_token(server):
    with pytest.raises(HassError, match="rejected the token"):
        Client(server[0], "wrong")


def test_validation_changes_nothing(client, snapshot):
    before = {e: s["state"] for e, s in snapshot.states.items() if e.split(".")[0] in ("light", "climate", "input_number")}
    after = Snapshot.fetch(client).states
    assert before == {e: after[e]["state"] for e in before}
    assert Entity("light.bed_light").entity_id in after
