"""Script steps. Conventionally imported as `do`; entities also build their own (`LAMP.turn_on()`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .core import UNSET, Action, Condition, Trigger, checked, given
from .entities import Device, target_of
from .expressions import Template

Step = Action | Condition
Steps = list[Step]


@checked
def action(name: str, *, target: Any = UNSET, data: Mapping[str, Any] | Template = UNSET, metadata: Mapping[str, Any] = UNSET,
           continue_on_error: bool = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET,
           response_variable: str = UNSET) -> Action:
    """Perform any action (service) by name, for those without a typed method."""
    if name.count(".") != 1:
        raise ValueError(f"action name must look like domain.service, not {name!r}")
    return Action({
        **given(alias=alias), "action": name, **given(metadata=metadata),
        **({} if target is UNSET else {"target": target_of(target)}),
        **given(data=data, response_variable=response_variable, continue_on_error=continue_on_error, enabled=enabled),
    })


@checked
def notify(service: str, message: Template, *, title: Template = UNSET, data: Mapping[str, Any] = UNSET, **options: Any) -> Action:
    """`do.notify("mobile_app_my_phone", "Hello")` performs notify.mobile_app_my_phone."""
    return action(f"notify.{service}", data={**given(title=title), "message": message, **given(data=data)}, **options)


@checked
def case(conditions: Condition | list[Condition], sequence: Steps, *, alias: str = UNSET) -> dict[str, Any]:
    """One branch of `choose`."""
    return {**given(alias=alias), "conditions": _list(conditions), "sequence": sequence}


@checked
def choose(*cases: Mapping[str, Any], default: Steps = UNSET, alias: str = UNSET, enabled: bool | Template = UNSET) -> Action:
    return Action({**given(alias=alias), "choose": list(cases), **given(default=default, enabled=enabled)})


@checked
def if_(conditions: Condition | list[Condition], then: Steps, else_: Steps = UNSET, *, alias: str = UNSET,
        enabled: bool | Template = UNSET) -> Action:
    return Action({**given(alias=alias), "if": _list(conditions), "then": then, **given(else_=else_, enabled=enabled)})


@checked
def parallel(*steps: Step, alias: str = UNSET, enabled: bool | Template = UNSET) -> Action:
    return Action({**given(alias=alias), "parallel": list(steps), **given(enabled=enabled)})


@checked
def sequence(*steps: Step, alias: str = UNSET, enabled: bool | Template = UNSET) -> Action:
    return Action({**given(alias=alias), "sequence": list(steps), **given(enabled=enabled)})


@checked
def repeat(*steps: Step, while_: Condition | list[Condition] = UNSET, until: Condition | list[Condition] = UNSET,
           count: int | Template = UNSET, for_each: Any = UNSET, alias: str = UNSET, enabled: bool | Template = UNSET) -> Action:
    how = given(while_=while_, until=until, count=count, for_each=for_each)
    if len(how) != 1:
        raise ValueError("repeat needs exactly one of while_=, until=, count=, for_each=")
    if "while" in how or "until" in how:
        how = {k: _list(v) for k, v in how.items()}
    return Action({**given(alias=alias), "repeat": {**how, "sequence": list(steps)}, **given(enabled=enabled)})


@checked
def delay(duration: Any = UNSET, *, alias: str = UNSET, enabled: bool | Template = UNSET, **parts: Any) -> Action:
    """`do.delay("00:00:05")`, `do.delay(seconds=5)`, or a timedelta."""
    if (duration is UNSET) == (not parts):
        raise ValueError("delay takes either one duration or hours=/minutes=/seconds=/milliseconds=")
    if unknown := set(parts) - {"days", "hours", "minutes", "seconds", "milliseconds"}:
        raise TypeError(f"unknown delay unit: {', '.join(sorted(unknown))}")
    return Action({**given(alias=alias), "delay": parts or duration, **given(enabled=enabled)})


@checked
def wait_for_trigger(*triggers: Trigger, timeout: Any = UNSET, continue_on_timeout: bool = UNSET, alias: str = UNSET,
                     enabled: bool | Template = UNSET) -> Action:
    return Action({**given(alias=alias), "wait_for_trigger": list(triggers),
                   **given(timeout=timeout, continue_on_timeout=continue_on_timeout, enabled=enabled)})


@checked
def wait_template(template: Template, *, timeout: Any = UNSET, continue_on_timeout: bool = UNSET, alias: str = UNSET,
                  enabled: bool | Template = UNSET) -> Action:
    return Action({**given(alias=alias), "wait_template": template,
                   **given(timeout=timeout, continue_on_timeout=continue_on_timeout, enabled=enabled)})


@checked
def variables(values: Mapping[str, Any] | None = None, /, **more: Any) -> Action:
    """Evaluated in order: a later variable can use an earlier one."""
    return Action({"variables": {**(values or {}), **more}})


@checked
def stop(message: Template, *, error: bool = UNSET, response_variable: str = UNSET, enabled: bool | Template = UNSET) -> Action:
    return Action({"stop": message, **given(error=error, response_variable=response_variable, enabled=enabled)})


@checked
def event(name: str, *, event_data: Mapping[str, Any] = UNSET) -> Action:
    return Action({"event": name, **given(event_data=event_data)})


@checked
def device(device: Device, *, domain: str, type: str, entity_id: str = UNSET, **extra: Any) -> Action:
    """A device action. `entity_id` here is usually an entity *registry* id (32 hex digits)."""
    return Action({"type": type, "device_id": device, **given(entity_id=entity_id), "domain": domain, **extra})


@checked
def raw(config: Mapping[str, Any]) -> Action:
    return Action(config)


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else [value]
