"""The code in the README and the writing guide has to work as printed."""

import re
from pathlib import Path

import pytest

from hassembly import Climate, Light, Sensor, actions as do, cli, yamlio
from hassembly.core import Condition, resolve

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize(("document", "package", "entities", "expected"), [
    ("docs/writing-automations.md", "office",
     "DESK_LAMP, SHELF, OFFICE_MOTION = Light('desk'), Light('shelf'), BinarySensor('office')", 3),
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


def test_office_example(tmp_path, capsys):
    app = str(ROOT / "examples/office/app.py")
    assert cli.main(["synth", "--app", app, "-o", str(tmp_path)]) == 0
    assert len(yamlio.load(tmp_path / "automations")) == 2
    assert cli.main(["validate", "--static", "--strict", "--app", app]) == 0
    readme = (ROOT / "README.md").read_text()
    shown = re.search(r"```python\n(.*?)```", readme, flags=re.S)[1]
    source = (ROOT / "examples/office/office/desk_lamp.py").read_text()
    assert all(line in source for line in shown.splitlines())


@pytest.mark.parametrize("document", ["README.md", "CONTRIBUTING.md", *(f"docs/{f.name}" for f in (ROOT / "docs").glob("*.md"))])
def test_links_lead_somewhere(document):
    text = (ROOT / document).read_text()
    for target, anchor in re.findall(r"\]\((?!https?:)([^)#]*)(?:#([^)]*))?\)", text):
        file = (ROOT / document).parent / target if target else ROOT / document
        assert file.exists(), target
        if anchor:
            headings = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#+ (.*)$", file.read_text(), re.M)}
            assert anchor in headings


def test_documented_options_exist(capsys):
    text = "".join((ROOT / f).read_text() for f in ("README.md", "docs/checking.md", "docs/testing.md", "docs/output.md", "docs/importing.md", "docs/writing-automations.md"))
    helps = ""
    for command in ("synth", "diff", "validate", "test", "context", "ls", "import"):
        with pytest.raises(SystemExit):
            cli.main([command, "--help"])
        helps += capsys.readouterr().out
    for option in set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text)) - {"--cached", "--exit-code"}:
        assert option in helps, option


def test_testing_guide_shows_the_real_example():
    shown = re.search(r"```python\n(.*?)```", (ROOT / "docs/testing.md").read_text(), flags=re.S)[1]
    source = (ROOT / "examples/office/tests/test_desk_lamp.py").read_text()
    assert all(line in source for line in shown.splitlines())
