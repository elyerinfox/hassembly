"""The example must reproduce the automations.yaml it was ported from."""

import copy

import pytest

from hassembly import cli, yamlio
from hassembly.parity import compare, compare_files, normalize
from house import EXAMPLE, ORIGINAL, needs_house


@pytest.fixture
def synthesized(tmp_path):
    assert cli.main(["synth", "--app", str(EXAMPLE / "app.py"), "-o", str(tmp_path)]) == 0
    files = yamlio.yaml_files(tmp_path / "automations")
    assert len(files) == 72
    return yamlio.load(tmp_path / "automations")


@needs_house
def test_example_is_identical(synthesized):
    original = yamlio.load(ORIGINAL)
    report = compare_files(original, synthesized, ordered=False)
    assert report.identical, report
    assert report.total == len(synthesized) == 72
    assert set(report.renamed) == {"platform -> trigger"}  # the only liberty taken
    # Same thing without any of our own reporting in between.
    by_id = {a["id"]: a for a in synthesized}
    assert {a["id"]: normalize(a)[0] for a in original} == by_id


def _leaves(value, path=()):
    if isinstance(value, dict) and value:
        for k, v in value.items():
            yield from _leaves(v, (*path, k))
    elif isinstance(value, list) and value:
        for i, v in enumerate(value):
            yield from _leaves(v, (*path, i))
    else:
        yield path


@needs_house
def test_comparison_notices_every_single_value(synthesized):
    """Corrupt each value of the output in turn: a comparison with a blind spot proves nothing."""
    count = 0
    for config in synthesized:
        for path in _leaves(config):
            broken = copy.deepcopy(config)
            node = broken
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = "CORRUPTED"
            assert list(compare(config, broken)), path
            count += 1
    assert count > 2000


@pytest.mark.parametrize(("a", "b"), [
    ({"x": 1}, {"x": True}), ({"x": 1}, {"x": 1.0}), ({"x": "1"}, {"x": 1}), ({"x": [1, 2]}, {"x": [2, 1]}),
    ({"x": None}, {}), ({"x": ["a"]}, {"x": "a"}), ({"variables": {"a": 1, "b": 2}}, {"variables": {"b": 2, "a": 1}}),
])
def test_compare_is_strict(a, b):
    assert list(compare(a, b))


def test_normalize_only_renames_in_the_right_places():
    config = {"id": "1", "trigger": {"platform": "event", "event_data": {"platform": "x"}},
              "action": [{"service": "a.b", "data": {"service": "keep", "platform": "keep"}},
                         {"wait_for_trigger": [{"platform": "state"}]}]}
    normal, renamed = normalize(config)
    assert normal["triggers"] == {"trigger": "event", "event_data": {"platform": "x"}}
    assert normal["actions"][0] == {"action": "a.b", "data": {"service": "keep", "platform": "keep"}}
    assert normal["actions"][1]["wait_for_trigger"] == [{"trigger": "state"}]
    assert renamed["platform -> trigger"] == 2 and "trigger" in config  # input untouched
