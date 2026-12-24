"""Tests for automations: run them in Home Assistant's own engine, with a clock, states and events the test controls.

    def test_heats_on_a_cold_morning(home):
        home.set(FORECAST, "cloudy", temperature=49)
        home.load(OfficeWarmUp)
        home.at(time(5))
        assert home.calls == [HEATER.set_hvac_mode("heat"), HEATER.set_temperature(73)]

`hassembly test` runs them, and fails if an automation has none.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from .core import Action, BaseAutomation, Synthesized, Trigger, checked, resolve
from .entities import ENTITY_ID, Entity
from .hass import HassError
from .validate import Finding


class AutomationError(AssertionError):
    """An automation failed while it ran, or the test asked for something impossible."""


class Call:
    """An action an automation carried out, with its templates filled in. Equal to the action you would write for it."""

    def __init__(self, action: str, data: Mapping[str, Any]):
        self.action = action
        self.data = dict(data)
        if isinstance(ids := self.data.get("entity_id"), str):
            self.data["entity_id"] = [i.strip() for i in ids.split(",")]

    @classmethod
    def expected(cls, action: Action) -> Call:
        config = resolve(action)
        if "device_id" in config:
            return cls("device", {k: v for k, v in config.items() if k not in ("alias", "enabled")})
        if "action" not in config:
            raise TypeError(f"only actions that call something can be compared, not {action!r}")
        return cls(config["action"], {**(config.get("data") or {}), **(config.get("target") or {})})

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Action):
            other = Call.expected(other)
        return isinstance(other, Call) and (self.action, self.data) == (other.action, other.data)

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return f"{self.action}({', '.join(f'{k}={v!r}' for k, v in self.data.items())})"


class Engine:
    """The process that has Home Assistant in it. One serves all tests, each with a Home Assistant of its own."""

    def __init__(self, command: list[str]):
        source = (Path(__file__).parent / "engine.py").read_text(encoding="utf-8")
        try:
            self.process = subprocess.Popen([*command, "-c", source], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                            encoding="utf-8")
        except OSError as error:
            raise HassError(f"cannot run {command[0]}: {error}") from error

    def ask(self, command: str, **values: Any) -> dict[str, Any]:
        try:
            self.process.stdin.write(json.dumps({"do": command, **values}, default=lambda v: getattr(v, "name", str(v))) + "\n")
            self.process.stdin.flush()
            reply = self.process.stdout.readline()
        except OSError:
            reply = ""
        if not reply:
            raise HassError("Home Assistant's engine stopped or did not start; is Docker running?")
        return json.loads(reply)

    def close(self) -> None:
        self.process.stdin.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process.stdout.close()


class Home:
    """A Home Assistant with nothing in it but what the test puts there. Time stands still until the test moves it."""

    start = dt.datetime(2026, 1, 5, 12)
    """When it is at first: noon on a Monday in winter. This and the settings below can be changed before anything else."""
    time_zone = "Europe/Amsterdam"
    latitude = 52.37
    longitude = 4.89
    unit_system = "metric"
    """Or "us_customary"."""

    def __init__(self, engine: Engine):
        self._engine = engine
        self._now: dt.datetime | None = None
        self.calls: list[Call] = []
        """Everything the automations did so far. Clear it (`home.calls.clear()`) to look only at what comes next."""

    def _do(self, command: str, **values: Any) -> Any:
        if self._now is None and command != "begin":
            self._do("begin", now=self.start.isoformat(), time_zone=self.time_zone, latitude=self.latitude,
                     longitude=self.longitude, unit_system=self.unit_system)
        reply = self._engine.ask(command, **values)
        self._now = dt.datetime.fromisoformat(reply["now"])
        self.calls += [Call(**c) for c in reply["calls"]]
        if problems := [*filter(None, [reply.get("failure")]), *reply["errors"]]:
            raise AutomationError("\n".join(problems))
        return reply.get("result")

    @property
    def now(self) -> dt.datetime:
        return self._now or self.start

    @checked
    def set(self, entity: Entity, state: str | int | float | None = None, /, **attributes: Any) -> None:
        """Change an entity's state, its attributes, or both. What you leave out stays as it is."""
        self._do("set", entity=entity.entity_id, state=None if state is None else str(state), attributes=resolve(attributes))

    @checked
    def state(self, entity: Entity, /) -> str | None:
        """An entity's state. Turning something on or off, or setting its mode, changes it as the real one would."""
        found = self._do("state", entity=entity.entity_id)
        return found and found["state"]

    @checked
    def attr(self, entity: Entity, name: str, /) -> Any:
        found = self._do("state", entity=entity.entity_id)
        return found and found["attributes"].get(name)

    def load(self, *automations: type[BaseAutomation] | BaseAutomation, starting: bool = False) -> None:
        """Add the automations to test, enabled. With `starting`, as when Home Assistant starts.

        Entities they mention that were not `set` before are "unknown".
        """
        configs = [(a() if isinstance(a, type) else a).synth().config for a in automations]
        words = set(re.findall(r"[a-z0-9_]+(?:\.[a-z0-9_]+)?", json.dumps(configs, default=str)))
        self._do("load", configs=[{**c, "initial_state": True} for c in configs], domains=sorted({w.split(".")[0] for w in words}),
                 entities=sorted(set(_entities(configs))), starting=starting)

    @checked
    def advance(self, duration: dt.timedelta, /) -> None:
        """Let time pass. Everything due in it happens in order."""
        if duration < dt.timedelta(0):
            raise ValueError("time only goes forward")
        self._do("advance", seconds=duration.total_seconds())

    @checked
    def at(self, moment: dt.datetime | dt.time, /) -> None:
        """Let time pass until then: the next time it is that late, or a local date and time."""
        if isinstance(moment, dt.time):
            day = self.now.date() + dt.timedelta(days=moment <= self.now.time())
            moment = dt.datetime.combine(day, moment)
        self._do("until", moment=moment.isoformat())

    @checked
    def fire(self, trigger: Trigger, /, **variables: Any) -> None:
        """Press a button, call a webhook, ...: set off a trigger only the outside world can.

        Pass the trigger as in the automation, e.g. `home.fire(REMOTE.short_press("on"))`. `variables` are what the
        automation sees in `trigger`, such as `json={"open": True}` of a webhook.
        """
        self._do("fire", trigger=resolve(trigger), data=resolve(variables))

    @checked
    def event(self, event_type: str, /, **data: Any) -> None:
        self._do("event", type=event_type, data=resolve(data))

    @checked
    def answer(self, action: str, response: dict[str, Any], /) -> None:
        """What an action such as `weather.get_forecasts` returns to the automation."""
        self._do("answer", action=action, response=resolve(response))


def _entities(value: Any, key: str = "") -> Iterator[str]:
    """Ids of the entities a config refers to; not its actions, which look the same."""
    if isinstance(value, Mapping):
        for name, item in value.items():
            if name not in ("action", "service", "trigger", "condition", "platform", "alias", "description"):
                yield from _entities(item, name)
            elif isinstance(item, (list, Mapping)):
                yield from _entities(item)
    elif isinstance(value, list):
        for item in value:
            yield from _entities(item, key)
    elif isinstance(value, str):
        if key in ("entity_id", "zone"):
            yield from (i.strip() for i in value.split(",") if ENTITY_ID.match(i.strip()))
        elif "{" in value:
            # states('x.y'), is_state('x.y', ...), ...; a quoted string that is not an entity does no harm as one
            yield from (i for i in re.findall(r"""['"]([a-z_]+\.[a-z0-9_]+)['"]""", value))


class Plugin:
    """Gives tests their `home`, and remembers what the passing ones made the automations do."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.reached: dict[str, set[str]] = {}

    @pytest.fixture
    def home(self, request: pytest.FixtureRequest) -> Iterator[Home]:
        home = Home(self.engine)
        yield home
        if home._now is not None:
            reached = self.engine.ask("end")["result"] or {}
            if getattr(request.node, "_hassembly_passed", False):
                for id, steps in reached.items():
                    self.reached.setdefault(id, set()).update(steps)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo) -> Any:
        report = yield
        if report.when == "call":
            item._hassembly_passed = report.passed
        return report


Step = tuple[str, tuple[Any, ...], str]


def _choices(sequence: Any, trace: str, path: tuple[Any, ...]) -> Iterator[tuple[Step, list[Any]]]:
    """The ways through a sequence, as (name in Home Assistant's trace, place in the config, description), and those inside each."""
    for i, step in enumerate(sequence if isinstance(sequence, list) else [sequence] if sequence else []):
        if not isinstance(step, Mapping) or step.get("enabled") is False:
            continue
        here, at = f"{trace}/{i}", (*path, i) if isinstance(sequence, list) else path

        def branch(choice: Any, inner: str, key: tuple[Any, ...], body: Any, what: str, here=here, at=at) -> Iterator[Any]:
            yield (f"{here}={choice}", (*at, *key), what), list(_choices(body, f"{here}/{inner}", (*at, *key)))

        if "choose" in step:
            options = step["choose"]
            for n, option in enumerate(options if isinstance(options, list) else [options]):
                key = ("choose", n) if isinstance(options, list) else ("choose",)
                for (name, place, what), inner in branch(n, f"choose/{n}/sequence", (*key, "sequence"), option.get("sequence"),
                                                         f"option {n + 1}{_named(option)} of this choose"):
                    yield (name, place[:-1], what), inner
            if "default" in step:
                yield from branch("default", "default", ("default",), step["default"], "the default of this choose")
        elif "if" in step:
            for key in ("then", "else"):
                if key in step:
                    yield from branch(key, key, (key,), step[key], f"the {key} of this if")
        elif "repeat" in step:
            yield from _choices(step["repeat"].get("sequence"), f"{here}/repeat/sequence", (*at, "repeat", "sequence"))
        elif "sequence" in step:
            yield from _choices(step["sequence"], f"{here}/sequence", (*at, "sequence"))
        elif isinstance(step.get("parallel"), list):
            for n, part in enumerate(step["parallel"]):
                nested = "sequence" in part
                body = part["sequence"] if nested else [part]
                yield from _choices(body, f"{here}/parallel/{n}/sequence", (*at, "parallel", n, *(("sequence",) if nested else ())))


def _acts(sequence: Any, trace: str) -> Iterator[str]:
    """The steps that do something, by their name in the trace: not those that only decide or wait."""
    for i, step in enumerate(sequence if isinstance(sequence, list) else [sequence] if sequence else []):
        if not isinstance(step, Mapping):
            continue
        here = f"{trace}/{i}"
        if "choose" in step:
            for n, option in enumerate(step["choose"] if isinstance(step["choose"], list) else [step["choose"]]):
                yield from _acts(option.get("sequence"), f"{here}/choose/{n}/sequence")
            yield from _acts(step.get("default"), f"{here}/default")
        elif "if" in step:
            for key in ("then", "else"):
                yield from _acts(step.get(key), f"{here}/{key}")
        elif "repeat" in step:
            yield from _acts(step["repeat"].get("sequence"), f"{here}/repeat/sequence")
        elif "sequence" in step:
            yield from _acts(step["sequence"], f"{here}/sequence")
        elif isinstance(step.get("parallel"), list):
            for n, part in enumerate(step["parallel"]):
                yield from _acts(part["sequence"] if "sequence" in part else [part], f"{here}/parallel/{n}/sequence")
        elif not {"condition", "conditions", "and", "or", "not", "delay", "wait_template", "wait_for_trigger", "variables", "stop"} & step.keys():
            yield here


def _named(option: Mapping[str, Any]) -> str:
    return f" ({option['alias']})" if option.get("alias") else ""


def untested(automations: list[Synthesized], reached: Mapping[str, set[str]]) -> list[Finding]:
    """Automations that no passing test made act, and what the tests of the others never touch."""
    findings: list[Finding] = []
    for item in automations:
        config, steps = item.config, reached.get(item.config["id"], set())
        name = str(config.get("alias") or config["id"])

        def report(level: Any, code: str, message: str, path: tuple[Any, ...], item=item, name=name) -> None:
            if code not in (item.suppressed or {}):
                findings.append(Finding(level, code, message, name, path, item.source_of(path)))

        def walk(choices: Any, report=report, steps=steps) -> None:
            for (trace, path, what), inner in choices:
                if trace in steps:
                    walk(inner)
                else:
                    report("warning", "untested-branch", f"no test reaches {what}", path)

        actions = "actions" if "actions" in config else "action"
        if steps.isdisjoint(_acts(config.get(actions), "action")):
            report("error", "untested", "no passing test makes it act", ())
            continue
        key = "triggers" if "triggers" in config else "trigger"
        triggers = config.get(key)
        for i, trigger in enumerate(triggers if isinstance(triggers, list) else [triggers]):
            if f"trigger/{i}" not in steps and trigger.get("enabled") is not False:
                named = f" {trigger['id']!r}" if trigger.get("id") else ""
                report("warning", "untested-trigger", f"no test sets off trigger{named or f' {i + 1}'}",
                       (key, i) if isinstance(triggers, list) else (key,))
        walk(_choices(config.get(actions), "action", (actions,)))
    return findings


def run(automations: list[Synthesized], folder: Path, *, app_folder: Path, command: list[str], only: str | None = None,
        ) -> tuple[bool, list[Finding]]:
    """Whether the tests pass, and what they leave untested (unknown if `only` some were run)."""
    if not list(folder.rglob("test_*.py")):
        return True, untested(automations, {})
    engine = Engine(command)
    sys.path.insert(0, str(app_folder))
    try:
        plugin = Plugin(engine)
        arguments = [str(folder), "-q", "--import-mode=importlib", "-p", "no:cacheprovider"]
        code = pytest.main([*arguments, *(["-k", only] if only else [])], plugins=[plugin])
    finally:
        sys.path.remove(str(app_folder))
        engine.close()
    failed = (pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.INTERRUPTED)  # interrupted: a test file does not even import
    if code not in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED, *failed):
        raise HassError("pytest could not run the tests")
    if only and code == pytest.ExitCode.NO_TESTS_COLLECTED:
        raise HassError(f"no test matches {only!r}")
    return code not in failed, [] if only else untested(automations, plugin.reached)


__all__ = ["AutomationError", "Call", "Home"]
