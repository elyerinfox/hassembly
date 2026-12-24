import re

import pytest

from hassembly import cli, yamlio
from hassembly.importer import generate
from house import ORIGINAL, needs_house

AWKWARD = r'''
- id: legacy
  alias: "Quotes \" ' and \\ {braces} and {{ x }}"
  description: "line one\nline two   with   spaces \n\ttab 💧"
  trigger:
    - platform: state
      entity_id: light.a, light.b
  condition: "{{ true }}"
  action:
    service: light.turn_on
    entity_id: light.a
- id: clash
  alias: class
  triggers:
    - trigger: state
      entity_id: [light.kitchen, switch.kitchen, sensor.3d_printer]
      to: ~
    - trigger: calendar
      entity_id: calendar.home
      event: start
  actions:
    - or:
        - "{{ a }}"
        - condition: state
          entity_id: light.kitchen
          state: "on"
    - action: light.turn_on
      target: {entity_id: light.kitchen, area_id: den}
      data: {brightness_pct: 200, weird-key: 1}
    - action: light.turn_on
      target: {entity_id: light.kitchen}
      data: {brightness_pct: 200}
    - action: "{{ which }}"
    - repeat: {count: 3, sequence: [{delay: 5}, {stop: done}]}
    - event: my_event
      event_data: {class: 1}
    - set_conversation_response: hi
- id: blueprint
  alias: Blueprint
  use_blueprint: {path: a/b.yaml, input: {x: !secret y}}
- id: "scope"
  alias: walk
  triggers: []
  actions: []
  mode: queued
  max: 3
'''


@needs_house
def test_import_reproduces_the_example(tmp_path, capsys):
    assert cli.main(["import", str(ORIGINAL), "-o", str(tmp_path)]) == 0
    assert "kept as raw" not in capsys.readouterr().out
    assert cli.main(["diff", "--app", str(tmp_path / "app.py"), str(ORIGINAL)]) == 0


def test_awkward_input_survives(tmp_path, capsys):
    source = tmp_path / "in.yaml"
    source.write_text(AWKWARD)
    # `import` runs what it generated and compares before writing anything.
    assert cli.main(["import", str(source), "-o", str(tmp_path / "out"), "--package", "awkward"]) == 0
    assert "kept as raw config" in capsys.readouterr().out
    code = (tmp_path / "out/awkward/blueprint.py").read_text()
    assert 'Secret("y")' in code


def test_existing_files_are_not_overwritten(tmp_path):
    source = tmp_path / "in.yaml"
    source.write_text("- {id: a, alias: A, triggers: [], actions: []}\n")
    (tmp_path / "app.py").write_text("mine")
    assert cli.main(["import", str(source), "-o", str(tmp_path)]) == 2
    assert (tmp_path / "app.py").read_text() == "mine"
    assert not (tmp_path / "home").exists()


def test_yaml_cannot_inject_code(tmp_path):
    marker = tmp_path / "pwned"
    evil = f"__import__('pathlib').Path({str(marker)!r}).touch()"
    config = {"id": f'"); {evil} #', "alias": f'"""\n{evil}', "description": evil, "triggers": [
        {"trigger": "state", "entity_id": "light.a", evil: 1}, {"trigger": "device", "device_id": evil, "domain": "x", "type": evil}],
        "actions": [{"variables": {evil: 1}}, {"action": f"light.{evil}"}, {"action": "light.turn_on", "data": {evil: evil}}]}
    source = tmp_path / "in.yaml"
    source.write_text(yamlio.dump([config]))
    names = tmp_path / "names.json"
    names.write_text('{"x": "y"}')
    assert cli.main(["import", str(source), "-o", str(tmp_path / "out"), "--device-names", str(names)]) == 0
    assert not marker.exists()


def test_one_file_per_automation_named_after_its_alias():
    configs = [{"id": id, "alias": alias, "triggers": [], "actions": []} for id, alias in
               (("1", "TV: Off!"), ("2", "tv off"), ("3", "Secrets"), ("4", "💧"), ("5", "../../etc"), ("6", "Light"), ("7", "7am"),
                ("8", "Entities"))]
    files = generate(configs, groups={"den": ["1"]}, directory="automations/ely").files
    paths = {name: re.search(r'filepath = "(.*)"', text)[1] for name, text in files.items() if "filepath" in text}
    assert paths == {
        "home/den/tv_off.py": "automations/ely/den/tv_off.yaml", "home/tv_off.py": "automations/ely/tv_off.yaml",
        "home/secrets_2.py": "automations/ely/secrets_2.yaml", "home/_4.py": "automations/ely/4.yaml",
        "home/etc.py": "automations/ely/etc.yaml", "home/light.py": "automations/ely/light.yaml",
        "home/_7am.py": "automations/ely/7am.yaml", "home/entities_2.py": "automations/ely/entities_2.yaml"}
    assert "class LightAutomation(Automation)" in files["home/light.py"]  # must not hide the Light entity class


def test_missing_and_duplicate_ids():
    with pytest.raises(ValueError, match="has no id"):
        generate([{"alias": "A"}])
    with pytest.raises(ValueError, match="duplicate"):
        generate([{"id": "a"}, {"id": "a"}])
