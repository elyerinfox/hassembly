"""The code in the README and the writing guide has to work as printed."""

import re
from pathlib import Path

import pytest

from hassembly import Climate, Light, Sensor, actions as do, cli, yamlio
from hassembly.core import Condition, resolve

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize(("document", "package", "entities", "expected"), [
    ("README.md", "home", "LAMP, MOTION = Light('hall'), BinarySensor('hall')", 1),
    ("docs/writing-automations.md", "office",
     "DESK_LAMP, SHELF, OFFICE_MOTION = Light('desk'), Light('shelf'), BinarySensor('office')", 2),
])
def test_examples_work(document, package, entities, expected, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / package).mkdir()
    (tmp_path / package / "__init__.py").write_text("")
    (tmp_path / "app.py").write_text(f"from hassembly import App\nApp().discover('{package}')\n")
    text = f"from hassembly import BinarySensor, Light\n{entities}\n"
    (tmp_path / ("home/entities.py" if package == "home" else "entities.py")).write_text(text)
    for name, code in re.findall(r"```python\n# (\S+)\n(.*?)```", (ROOT / document).read_text(), flags=re.S):
        (tmp_path / name).write_text(code)
    assert cli.main(["synth"]) == 0
    assert len(yamlio.yaml_files(tmp_path / "hass.out")) == expected


def test_guide_expressions():
    guide = (ROOT / "docs/writing-automations.md").read_text()
    section = guide.split("## Expressions instead of templates")[1].split("\n## ")[0]
    scope = {"HEATER": Climate("heater"), "POWER": Sensor("power"), "LAMP": Light("lamp"), "do": do}
    exec(re.search(r"```python\n(.*?)```", section, flags=re.S)[1], scope)
    assert resolve(Condition({"conditions": scope["conditions"]})) and resolve(scope["actions"])
    scope |= {n: scope["ex"].var(n) for n in "abx"}
    rows = [row.split(" | ")[1] for row in section.splitlines() if row.startswith("| ") and "`" in row]
    snippets = [s for row in rows for s in re.findall(r"`([^`]+)`", row)]
    checked = 0
    for snippet in snippets:
        if snippet.startswith(".") or "..." in snippet or "." not in snippet and "=" not in snippet or snippet.startswith("datetime"):
            continue
        assert "{{" in str(eval(snippet, scope)), snippet
        checked += 1
    assert checked >= 18
