"""Walking and strictly comparing automation configs."""

from __future__ import annotations

import copy
import datetime as dt
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import jinja2

PathT = tuple[Any, ...]
GROUPS = ("and", "or", "not")
_PLURAL = {"trigger": "triggers", "condition": "conditions", "action": "actions"}


def _items(value: Any, path: PathT) -> Iterator[tuple[PathT, Any]]:
    if isinstance(value, list):
        for i, item in enumerate(value):
            yield (*path, i), item
    elif value is not None:
        yield path, value


def _triggers(value: Any, path: PathT) -> Iterator[tuple[str, PathT, dict]]:
    for p, node in _items(value, path):
        if isinstance(node, dict):
            yield "trigger", p, node
            if "triggers" in node:
                yield from _triggers(node["triggers"], (*p, "triggers"))


def _conditions(value: Any, path: PathT) -> Iterator[tuple[str, PathT, dict]]:
    for p, node in _items(value, path):
        if isinstance(node, dict):
            yield "condition", p, node
            for key in ("conditions", *GROUPS):
                if key in node:
                    yield from _conditions(node[key], (*p, key))


def _actions(value: Any, path: PathT) -> Iterator[tuple[str, PathT, dict]]:
    for p, node in _items(value, path):
        if isinstance(node, list):
            yield from _actions(node, p)
        if not isinstance(node, dict):
            continue
        if "condition" in node or any(g in node for g in GROUPS):
            yield from _conditions(node, p)
            continue
        yield "action", p, node
        if "wait_for_trigger" in node:
            yield from _triggers(node["wait_for_trigger"], (*p, "wait_for_trigger"))
        if "if" in node:
            yield from _conditions(node["if"], (*p, "if"))
        for key in ("then", "else", "default", "parallel", "sequence"):
            if key in node:
                yield from _actions(node[key], (*p, key))
        for cp, case in _items(node.get("choose"), (*p, "choose")):
            yield from _conditions(case.get("conditions"), (*cp, "conditions"))
            yield from _actions(case.get("sequence"), (*cp, "sequence"))
        if isinstance(repeat := node.get("repeat"), dict):
            rp = (*p, "repeat")
            for key in ("while", "until"):
                yield from _conditions(repeat.get(key), (*rp, key))
            yield from _actions(repeat.get("sequence"), (*rp, "sequence"))


def walk(config: dict[str, Any]) -> Iterator[tuple[str, PathT, dict]]:
    """Every trigger, condition and action in an automation, as (kind, path, node)."""
    for old, new in _PLURAL.items():
        key = new if new in config else old
        visit = {"trigger": _triggers, "condition": _conditions, "action": _actions}[old]
        yield from visit(config.get(key), (key,))


def normalize(config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Apply the key renames Home Assistant itself applies on load, and count them.

    These are pure spelling: `platform:` -> `trigger:`, `service:` -> `action:`,
    and singular top-level keys to plural. No value is ever touched.
    """
    out = copy.deepcopy(config)
    renamed: dict[str, int] = {}

    def rename(node: dict, old: str, new: str) -> None:
        if old in node and new not in node:
            items = [(new if k == old else k, v) for k, v in node.items()]
            node.clear()
            node.update(items)
            renamed[f"{old} -> {new}"] = renamed.get(f"{old} -> {new}", 0) + 1

    for old, new in _PLURAL.items():
        rename(out, old, new)
    for kind, _, node in list(walk(out)):
        if kind == "trigger":
            rename(node, "platform", "trigger")
        elif kind == "action":
            rename(node, "service", "action")
    return out, renamed


_JINJA = jinja2.Environment(extensions=["jinja2.ext.loopcontrols", "jinja2.ext.do"])  # noqa: S701 - parse only


def is_template(value: Any) -> bool:
    return isinstance(value, str) and any(mark in value for mark in ("{{", "{%", "{#"))


def parse(template: str) -> jinja2.nodes.Template:
    """Parsed as Home Assistant does, which leaves out only spacing, comments and redundant parentheses."""
    return _JINJA.parse(template)


def same_template(a: Any, b: Any) -> bool:
    """Whether two templates differ only in how they are spelled inside the braces."""
    if type(a) is not str or type(b) is not str or not (is_template(a) and is_template(b)):
        return False
    try:
        return repr(parse(a)) == repr(parse(b))  # repr, because Jinja's own == takes 1, 1.0 and true for the same
    except jinja2.TemplateSyntaxError:
        return False


SPANS = frozenset({"for", "delay", "timeout", "offset", "after_offset", "before_offset"})
CLOCKS = frozenset({"at", "after", "before"})
_SPAN = re.compile(r"([+-]?)(\d+):(\d\d):(\d\d(?:\.\d{1,6})?)")
_UNITS = {"days", "hours", "minutes", "seconds", "milliseconds"}


def span(value: Any) -> dt.timedelta | None:
    """How long "00:03:00" or {"minutes": 3} is; None for anything else."""
    if type(value) is str and (m := _SPAN.fullmatch(value)):
        length = dt.timedelta(hours=int(m[2]), minutes=int(m[3]), microseconds=round(float(m[4]) * 1_000_000))
        return -length if m[1] == "-" else length
    if isinstance(value, dict) and value and value.keys() <= _UNITS and all(type(v) in (int, float) for v in value.values()):
        return dt.timedelta(**value)
    return None


def _same_span(a: Any, b: Any, path: PathT) -> bool:
    # In the data of an action these could be anyone's words, so only where Home Assistant itself reads a span.
    if not path or path[-1] not in SPANS or {"data", "event_data", "variables"} & set(path):
        return False
    return span(a) is not None and span(a) == span(b)


def respelled(expected: Any, actual: Any) -> int:
    """How many templates are spelled differently in two values that `compare` finds equal."""
    if isinstance(expected, dict) and isinstance(actual, dict) and expected.keys() == actual.keys():
        return sum(respelled(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return sum(map(respelled, expected, actual))
    return int(expected != actual)


def compare(expected: Any, actual: Any, path: PathT = ()) -> Iterator[str]:
    """Differences between two values. Types count (1, 1.0 and True differ), and so does
    list order. Mapping order is ignored except under `variables`, which HA evaluates in order.
    Templates are equal if they parse to the same expression, whatever their spacing, and spans
    if they are equally long: "00:03:00" and {"minutes": 3}."""
    where = ".".join(map(str, path)) or "(top)"
    if _same_span(expected, actual, path):
        return
    if type(expected) is not type(actual):
        yield f"{where}: expected {expected!r}, got {actual!r}"
    elif isinstance(expected, dict):
        for key in expected.keys() - actual.keys():
            yield f"{where}: missing {key}: {expected[key]!r}"
        for key in actual.keys() - expected.keys():
            yield f"{where}: unexpected {key}: {actual[key]!r}"
        if path and path[-1] == "variables" and expected.keys() == actual.keys() and list(expected) != list(actual):
            yield f"{where}: evaluation order changed from {list(expected)} to {list(actual)}"
        for key in expected:
            if key in actual:
                yield from compare(expected[key], actual[key], (*path, key))
    elif isinstance(expected, list):
        if len(expected) != len(actual):
            yield f"{where}: expected {len(expected)} items, got {len(actual)}"
        for i, (a, b) in enumerate(zip(expected, actual, strict=False)):  # lengths are reported above
            yield from compare(a, b, (*path, i))
    elif (expected != actual and not same_template(expected, actual)) or \
            getattr(expected, "tag", None) != getattr(actual, "tag", None):
        yield f"{where}: expected {expected!r}, got {actual!r}"


@dataclass
class Report:
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    changed: dict[str, list[str]] = field(default_factory=dict)
    reordered: bool = False
    renamed: dict[str, int] = field(default_factory=dict)
    total: int = 0

    @property
    def identical(self) -> bool:
        return not (self.missing or self.extra or self.changed or self.reordered)


def compare_files(expected: list[dict], actual: list[dict], *, ordered: bool = True) -> Report:
    """Compare automations by id. `ordered` also requires the same sequence."""
    report = Report(total=len(expected))

    def index(items: list[dict]) -> dict[str, dict]:
        out = {}
        for n, item in enumerate(items):
            normal, renamed = normalize(item)
            for key, count in renamed.items():
                report.renamed[key] = report.renamed.get(key, 0) + count
            name = str(item.get("id", f"(no id, #{n})"))
            if name in out:
                raise ValueError(f"duplicate automation id {name!r}")
            out[name] = normal
        return out

    left, right = index(expected), index(actual)
    report.missing = [i for i in left if i not in right]
    report.extra = [i for i in right if i not in left]
    for id in left.keys() & right.keys():
        if changes := list(compare(left[id], right[id])):
            report.changed[id] = changes
        elif count := respelled(left[id], right[id]):
            report.renamed["template or span"] = report.renamed.get("template or span", 0) + count
    report.reordered = ordered and [i for i in left if i in right] != [i for i in right if i in left]
    return report
