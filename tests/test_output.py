"""One Python file and one YAML file per automation: discovery, writing, and cleaning up after renames."""

import pytest

from hassembly import cli, yamlio

MODULE = """from hassembly import RawAutomation


class {name}(RawAutomation):
    id = "{name}"
    filepath = "{filepath}"
    config = {{"alias": "{name}"}}
"""


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Call with name=filepath to (re)write a package holding those automations, one module each."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text('from hassembly import App\n\nApp().discover("flat")\n')

    def write(**automations):
        for old in (tmp_path / "flat").rglob("*.py"):
            old.unlink()
        for name, filepath in {"__init__": None, "rooms/__init__": None, **automations}.items():
            target = tmp_path / "flat" / f"{name}.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(MODULE.format(name=name, filepath=filepath) if filepath else "")
        return tmp_path / "hass.out"

    return write


def test_each_automation_goes_to_its_filepath(app, capsys):
    out = app(One="automations/hall/one.yaml", Two="automations/two.yaml")
    assert cli.main(["synth"]) == 0
    header, record, body = (out / "automations/hall/one.yaml").read_text().split("\n", 2)
    assert header + "\n" == yamlio.HEADER and record.startswith("# As written: ") and body == "id: One\nalias: One\n"
    assert cli.main(["diff", "hass.out/automations"]) == 0
    assert cli.main(["ls"]) == 0
    assert "automations/two.yaml\tTwo\tTwo" in capsys.readouterr().out
    app(One="automations/hall/one.yaml")
    assert cli.main(["diff", "hass.out/automations"]) == 1


def test_no_bytecode_is_left_in_the_users_folders(app, tmp_path, monkeypatch):
    monkeypatch.setattr("sys.dont_write_bytecode", False)
    app(One="automations/one.yaml")
    assert cli.main(["synth"]) == 0
    assert not list(tmp_path.rglob("__pycache__"))


def test_subpackages_are_discovered(app, tmp_path):
    out = app()
    (tmp_path / "flat/rooms/den.py").write_text(MODULE.format(name="Den", filepath="automations/den.yaml"))
    assert cli.main(["synth"]) == 0
    assert (out / "automations/den.yaml").exists()


def test_two_automations_in_one_python_file_are_refused(app, tmp_path, capsys):
    app(One="automations/one.yaml")
    with (tmp_path / "flat/One.py").open("a") as file:
        file.write(MODULE.format(name="Two", filepath="automations/two.yaml"))
    assert cli.main(["synth"]) == 2
    assert "each automation needs its own Python file, but flat.One defines One, Two" in capsys.readouterr().err
    assert not (tmp_path / "hass.out").exists()


def test_an_automation_without_an_id_is_not_skipped_silently(app, tmp_path, capsys):
    app(One="automations/one.yaml")
    (tmp_path / "flat/Two.py").write_text("from hassembly import Automation\n\nclass Two(Automation):\n    alias = 'Two'\n")
    assert cli.main(["synth"]) == 2
    assert "Two.py:3: Two has no id" in capsys.readouterr().err


def test_a_reusable_base_is_not_an_automation_itself(app, tmp_path):
    out = app()
    (tmp_path / "flat/base.py").write_text("from hassembly import RawAutomation\n\nclass Base(RawAutomation):\n    config = {'alias': 'b'}\n")
    (tmp_path / "flat/a.py").write_text("from flat.base import Base\n\nclass A(Base):\n    id = 'a'\n    filepath = 'automations/a.yaml'\n")
    assert cli.main(["synth"]) == 0
    assert [f.name for f in yamlio.yaml_files(out)] == ["a.yaml"]


def test_a_mistake_is_reported_at_the_users_line(app, tmp_path, capsys):
    app()
    (tmp_path / "flat/a.py").write_text("from hassembly import Light\n\nX = Light('a').turn_on(brightnes_pct=1)\n")
    assert cli.main(["synth"]) == 2
    error = capsys.readouterr().err
    assert "flat/a.py:3: 1 validation error" in error and "brightnes_pct" in error


def test_renames_clean_up_but_spare_other_files(app, capsys):
    out = app(One="automations/kim/one.yaml", Two="automations/kim/two.yaml")
    assert cli.main(["synth"]) == 0
    (out / "automations/kim/mine.yaml").write_text("alias: hand written\n")
    (out / "automations/kim/notes.txt").write_text("keep")
    for other in ("automations/top.yaml", "automations/sam/a.yaml", "automations/kim/below/b.yaml"):  # another app's output
        yamlio.write(out / other, yamlio.HEADER + "alias: x\n")
    app(One="automations/kim/uno.yaml")
    capsys.readouterr()
    assert cli.main(["synth"]) == 0
    assert sorted(str(f.relative_to(out / "automations")) for f in out.rglob("*") if f.is_file()) == [
        "kim/below/b.yaml", "kim/mine.yaml", "kim/notes.txt", "kim/uno.yaml", "sam/a.yaml", "top.yaml"]
    said = capsys.readouterr().out
    assert "removed automations/kim/one.yaml" in said and "removed automations/kim/two.yaml" in said
    assert "left alone: automations/kim/mine.yaml" in said and "left alone: automations/sam/a.yaml" in said


def test_never_overwrites_a_foreign_file(app):
    target = app(One="automations/one.yaml") / "automations/one.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("alias: hand written\n")
    assert cli.main(["synth"]) == 2
    assert target.read_text() == "alias: hand written\n"


def test_single_file(app):
    out = app(One="automations/one.yaml", Two="automations/two.yaml")
    assert cli.main(["synth", "--single-file", "automations.yaml"]) == 0
    assert [a["id"] for a in yamlio.load(out / "automations.yaml")] == ["One", "Two"]
    assert not (out / "automations").exists()
