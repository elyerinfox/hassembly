"""Whether an automation is on after a restart, and what happens to files that were changed by something else."""

import pytest
from pydantic import ValidationError

from hassembly import Automation, Startup, cli, yamlio
from hassembly.importer import generate

MODULE = """from hassembly import Automation, Drift


class {name}(Automation):
    id = "{name}"
    filepath = "automations/{file}.yaml"
    alias = "{alias}"
    on_drift = Drift.{policy}
    triggers = []
    actions = []
"""


@pytest.mark.parametrize(("startup", "expected"), [
    (Startup.LAST_STATE, {}), (Startup.ENABLED, {"initial_state": True}), (Startup.DISABLED, {"initial_state": False})])
def test_startup(startup, expected):
    values = {"id": "a", "filepath": "a.yaml", "alias": "A", "triggers": [], "actions": []}
    config = Automation(**values, startup=startup).synth().config
    assert {k: v for k, v in config.items() if k not in ("id", "alias", "triggers", "actions")} == expected
    with pytest.raises(ValidationError):
        Automation(**values, startup=False)
    code = generate([config]).files["home/a.py"]
    assert (f"startup = {startup}" in code) == bool(expected) == ("import Automation, Startup" in code)


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "hass.out/automations"


@pytest.fixture
def synth(tmp_path, monkeypatch, capsys, folder):
    """Call with name=(file, policy, alias) for the app's automations: exit code, output, and files by name."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "app.py").write_text('from hassembly import App\n\nApp().discover("flat")\n')
    (tmp_path / "flat").mkdir()

    def run(*options, **automations):
        for old in (tmp_path / "flat").glob("*.py"):
            old.unlink()
        (tmp_path / "flat/__init__.py").write_text("")
        for name, (file, policy, alias) in {"Other": ("other", "STOP", "Other"), **automations}.items():
            (tmp_path / f"flat/{name}.py").write_text(MODULE.format(name=name, file=file, policy=policy, alias=alias))
        code = cli.main(["synth", *options])
        said = capsys.readouterr()
        return code, said.out + said.err, {f.stem: f.read_text() for f in folder.glob("*.yaml")}

    return run


def edit(folder, old="alias: Old", new="alias: Edited", name="one"):
    file = folder / f"{name}.yaml"
    assert old in file.read_text()
    file.write_text(file.read_text().replace(old, new))
    return file.read_text()


@pytest.mark.parametrize("policy", ["STOP", "OVERWRITE", "KEEP"])
def test_changes_in_python_are_not_drift(synth, policy):
    synth(One=("one", policy, "Old"))
    code, said, files = synth(One=("one", policy, "New"))
    assert code == 0 and "alias: New" in files["one"] and "changed" not in said


def test_stop_writes_nothing_and_shows_the_change(synth, folder):
    synth(One=("one", "STOP", "Old"))
    edited = edit(folder)
    code, said, files = synth(One=("one", "STOP", "Old"), New=("new", "STOP", "New"))
    assert code == 2 and "alias: expected 'Old', got 'Edited'" in said and "one.yaml" in said and "--on-drift" in said
    assert files["one"] == edited and "new" not in files


def test_overwrite(synth, folder):
    before = synth(One=("one", "OVERWRITE", "Old"))[2]
    edit(folder)
    code, said, files = synth(One=("one", "OVERWRITE", "Old"))
    assert code == 0 and "overwritten: automations/one.yaml" in said and files == before
    assert "overwritten" not in synth(One=("one", "OVERWRITE", "Old"))[1]


def test_keep_goes_on_until_the_change_is_gone(synth, folder):
    synth(One=("one", "KEEP", "Old"))
    edited = edit(folder)
    for _ in range(2):
        code, said, files = synth(One=("one", "KEEP", "New"))
        assert code == 0 and "kept" in said and "automations/one.yaml" in said and files["one"] == edited
    edit(folder, "alias: Edited", "alias: Old")
    assert "alias: New" in synth(One=("one", "KEEP", "New"))[2]["one"]


def test_the_policy_in_python_counts_not_the_one_in_the_file(synth, folder):
    synth(One=("one", "STOP", "Old"))
    edit(folder)
    assert "alias: Old" in synth(One=("one", "OVERWRITE", "Old"))[2]["one"]


@pytest.mark.parametrize(("option", "alias"), [("overwrite", "Old"), ("keep", "Edited")])
def test_the_command_line_decides_for_one_run(synth, folder, option, alias):
    synth(One=("one", "STOP", "Old"))
    edit(folder)
    code, _, files = synth("--on-drift", option, One=("one", "STOP", "Old"))
    assert code == 0 and f"alias: {alias}" in files["one"]


def test_the_command_line_can_be_stricter(synth, folder):
    synth(One=("one", "OVERWRITE", "Old"))
    edit(folder)
    assert synth("--on-drift", "stop", One=("one", "OVERWRITE", "Old"))[0] == 2


def test_taking_the_change_over_into_python_settles_it(synth, folder):
    synth(One=("one", "STOP", "Old"))
    edit(folder)
    assert synth(One=("one", "STOP", "Edited"))[0] == 0
    assert synth(One=("one", "STOP", "New"))[0] == 0  # and the file counts as ours again


def test_comments_and_layout_are_not_drift(synth, folder):
    synth(One=("one", "STOP", "Old"))
    edit(folder, "alias: Old", "\n# a note\nalias:   'Old'")
    assert synth(One=("one", "STOP", "New"))[0] == 0


@pytest.mark.parametrize(("policy", "old", "new"), [
    ("STOP", "alias: Old", "alias: [oops"), ("OVERWRITE", "# As written: ", "# "), ("OVERWRITE", "on drift: overwrite", "on drift: x")])
def test_a_damaged_file_stops(synth, folder, policy, old, new):
    synth(One=("one", policy, "Old"))
    edit(folder, old, new)
    if "drift" in old:
        edit(folder)
    code, _, files = synth()  # removed from the app, so only the file knows the policy
    assert code == 2 and "one" in files


@pytest.mark.parametrize(("policy", "code", "exists"), [("STOP", 2, True), ("KEEP", 0, True), ("OVERWRITE", 0, False)])
def test_an_edited_file_of_a_removed_automation(synth, folder, policy, code, exists):
    synth(One=("one", policy, "Old"))
    edit(folder)
    result, _, files = synth()
    assert result == code and ("one" in files) is exists


@pytest.mark.parametrize("policy", ["STOP", "KEEP"])
def test_an_edited_file_never_leads_to_the_same_id_twice(synth, folder, policy):
    synth(One=("one", policy, "Old"))
    edit(folder)
    code, _, files = synth(One=("uno", policy, "Old"))
    assert code == 2 and "uno" not in files


@pytest.mark.parametrize("policy", ["STOP", "KEEP"])
def test_another_automation_does_not_replace_an_edited_file(synth, folder, policy):
    synth(One=("one", policy, "Old"))
    edited = edit(folder)
    code, _, files = synth(Two=("one", "OVERWRITE", "Two"))
    assert code == 2 and files["one"] == edited


def test_files_from_before_checksums_are_taken_over(synth, folder):
    folder.mkdir(parents=True)
    old = "# Generated by hassembly from Python. Edits here, or in the Home Assistant UI, are lost on the next synth.\n"
    for name in ("one", "gone"):
        (folder / f"{name}.yaml").write_text(old + "id: One\nalias: Old\n")
    code, said, files = synth(One=("one", "STOP", "New"))
    assert code == 0 and "removed automations/gone.yaml" in said and "As written" in files["one"]


def test_single_file(synth, tmp_path):
    options, file = ("--single-file", "all.yaml"), tmp_path / "hass.out/all.yaml"
    app = {"One": ("one", "STOP", "Old")}
    synth(*options, **app)
    file.write_text(file.read_text().replace("Old", "Edited"))
    edited = file.read_text()
    assert synth(*options, **app)[0] == 2 and file.read_text() == edited
    assert "kept" in synth(*options, "--on-drift", "keep", **app)[1] and file.read_text() == edited
    assert synth(*options, "--on-drift", "overwrite", **app)[0] == 0 and "Edited" not in file.read_text()


@pytest.mark.parametrize(("a", "b"), [("x: 1", 'x: "1"'), ("x: 1", "x: 1.0"), ("x: true", "x: 1"), ("x: !secret a", "x: a"),
                                      ("x: !input a", "x: a"), ("x: [1, 2]", "x: [2, 1]"), ("x: {a: 1, b: 2}", "x: {b: 2, a: 1}")])
def test_every_kind_of_change_is_noticed(a, b):
    assert yamlio._checksum(yamlio.loads(a)) != yamlio._checksum(yamlio.loads(b))
