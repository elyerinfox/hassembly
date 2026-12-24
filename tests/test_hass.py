"""End to end against a real Home Assistant in Docker: `pytest -m hass`."""

import datetime as dt
import subprocess
import time
from pathlib import Path

import pytest

from hassembly import (
    Automation, Climate, Entity, InputBoolean, InputNumber, Light, Startup, ZhaRemote, actions as do, cli, container,
    conditions as when, expressions as ex, triggers as on, yamlio,
)
from hassembly.core import resolve
from hassembly.hass import Client, HassError, Snapshot
from hassembly.validate import validate
from house import EXAMPLE, needs_house

pytestmark = pytest.mark.hass
EXTRA = """input_boolean:
  party_mode:
input_number:
  target:
    min: 0
    max: 50
input_select:
  scene_mode:
    options: [day, night]
template:
  - light:
      - name: White Only
        unique_id: white_only
        turn_on: []
        turn_off: []
        set_level: []
"""
HERE = Path(__file__).parent

BED, CEILING, WHITE = Light("bed_light"), Light("ceiling_lights"), Light("white_only")
HVAC, HEATPUMP = Climate("hvac"), Climate("heatpump")
PARTY = InputBoolean("party_mode")


@pytest.fixture(scope="module")
def server():
    with container.running(lines=EXTRA) as (url, token, id):
        yield url, token, id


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
         "-v", f"{EXAMPLE}:/example:ro", "-v", f"{tmp_path}:/out:ro", f"{container.IMAGE}:{container.VERSION}",
         "/x/ha_parse.py", "/example/automations.original.yaml", "/out/automations"], capture_output=True, text=True)
    assert "72 automations parse identically" in run.stdout, run.stderr


@needs_house
def test_home_assistant_starts_with_the_individual_files(tmp_path):
    assert cli.main(["synth", "--app", str(EXAMPLE / "app.py"), "-o", str(tmp_path)]) == 0
    ids = {a["id"] for a in yamlio.load(EXAMPLE / "automations.original.yaml")}
    with container.running(tmp_path, "automation: !include_dir_list automations/\n") as (url, token, _), Client(url, token) as client:
        states = Snapshot.fetch(client).states
        assert {s["attributes"]["id"] for e, s in states.items() if e.startswith("automation.")} == ids


@needs_house
def test_one_persons_folder_loads_beside_the_shared_file(tmp_path):
    """One person's four come from their own folder, everyone else's stay in automations.yaml."""
    assert cli.main(["synth", "--app", str(EXAMPLE / "ely_app.py"), "-o", str(tmp_path)]) == 0
    [folder] = (tmp_path / "automations").iterdir()
    kim = {a["id"] for a in yamlio.load(folder)}
    original = yamlio.load(EXAMPLE / "automations.original.yaml")
    assert len(kim) == len(yamlio.yaml_files(tmp_path / "automations")) == 4
    (tmp_path / "automations.yaml").write_text(yamlio.dump([a for a in original if a["id"] not in kim]))
    lines = "".join(f"{line}\n" for line in (EXAMPLE / "configuration.yaml").read_text().splitlines()
                    if line.startswith("automation"))
    with container.running(tmp_path, lines) as (url, token, _), Client(url, token) as client:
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
    assert "72 automations checked against Home Assistant 2026.12.3" in out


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


def test_home_assistant_evaluates_expressions(server):
    """Last in this file, because it changes states."""
    glow, target = BED.attr("brightness").as_int(0), InputNumber("target")
    level = ex.min(round(glow / 255 * 100) + 10, 100)
    checks = {
        "text": (BED.state, "on"), "number": (level, 81), "round is whole": (round(glow / 255 * 100), 71),
        "digits": (round(glow / 255 * 100, 1), 70.6), "default": (Entity("sensor.nope").state.as_float(7.5), 7.5),
        "missing": (Entity("sensor.nope").attr("x").is_("none"), True), "in": (BED.state.in_("on", "off"), True),
        "and not": ((BED.state == "on") & ~ex.is_state(PARTY, "on"), True), "or": ((BED.state == "off") | (glow > 200), False),
        "if": (ex.if_(BED.state == "on", "yes", "no"), "yes"), "look up": (ex.literal({"on": 1, "off": 0})[BED.state], 1),
        "time": ((ex.now() + dt.timedelta(days=1) > ex.now()) & (ex.today_at("00:00") <= ex.now()), True),
        "clock": (ex.now().strftime("%Y") == ex.utcnow().year.filter("string"), True),
        "sentence": (f"Bed is {BED.state} at {level}%", "Bed is on at 81%"),
    }
    with Client(server[0], server[1]) as client:
        def run(*steps):
            return client.command("execute_script", sequence=resolve([do.sequence(*steps)]))["response"]

        run(BED.turn_on(brightness=180), PARTY.turn_off())
        results = run(do.variables(result={k: v for k, (v, _) in checks.items()}), do.stop("", response_variable="result"))
        assert {k: (v, type(v)) for k, v in results.items()} == {k: (v, type(v)) for k, (_, v) in checks.items()}

        # As conditions and as an action's value: only the first may act.
        run(BED.state == "on", target.set_value(ex.min(level, 50)))
        run(BED.state == "off", target.set_value(1))
        run(do.if_((BED.state == "off") | (target.state.as_float(0) >= 50), [PARTY.turn_on()]))
        states = Snapshot.fetch(client).states
        assert (states["input_number.target"]["state"], states["input_boolean.party_mode"]["state"]) == ("50.0", "on")


def test_startup_policy_across_a_restart(tmp_path):
    wanted = {"last_off": Startup.LAST_STATE, "last_on": Startup.LAST_STATE, "always_on": Startup.ENABLED,
              "always_off": Startup.DISABLED}
    yamlio.write_tree(tmp_path, [Automation(
        id=id, filepath=f"automations/{id}.yaml", alias=id, triggers=[on.homeassistant("start")], actions=[], startup=startup,
    ).synth() for id, startup in wanted.items()])
    with container.running(tmp_path, "automation: !include_dir_list automations/\n") as (url, token, _):
        def on_now():
            with Client(url, token) as client:
                assert client.command("get_config")["state"] == "RUNNING"
                states = Snapshot.fetch(client).states
            return {id for id in wanted if states[f"automation.{id}"]["state"] == "on"}

        assert on_now() == {"last_off", "last_on", "always_on"}
        with Client(url, token) as client:
            for id, service in (("last_off", "turn_off"), ("always_on", "turn_off"), ("always_off", "turn_on")):
                client.command("call_service", domain="automation", service=service, target={"entity_id": f"automation.{id}"})
        assert on_now() == {"last_on", "always_off"}
        with Client(url, token) as client:
            with pytest.raises(HassError):  # the connection goes down with it, maybe before it answers
                client.command("call_service", domain="homeassistant", service="restart")
                while True:
                    client.command("get_config")
                    time.sleep(0.5)
        deadline = time.monotonic() + 90
        while True:
            try:
                after = on_now()
                break
            except (HassError, AssertionError, KeyError):
                assert time.monotonic() < deadline
                time.sleep(1)
        assert after == {"last_on", "always_on"}


def test_container_applies_home_assistants_rules(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text(
        "from hassembly import App, Automation, Light, ZhaRemote, actions as do, triggers as on\n"
        "class A(Automation):\n    id = 'a'\n    filepath = 'a.yaml'\n    alias = 'A'\n"
        "    triggers = [ZhaRemote('0' * 32).short_press('on'), on.purpose('light.turned_on', Light('mine'))]\n"
        "    actions = [Light('mine').turn_on(), do.delay('soon')]\nApp().add(A)\n")
    assert cli.main(["validate", "--static", "--container"]) == 1
    out = capsys.readouterr().out
    assert "app.py:7: error [hass-config]" in out and out.count("error [") == 1  # devices of the real house are not held against it
