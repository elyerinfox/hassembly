"""The code in the README and the writing guide has to work as printed."""

import re
from pathlib import Path

import pytest

from hassembly import cli, yamlio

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
