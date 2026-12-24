"""Conditions. Conventionally imported as `when`: `when.state(LAMP, "on") & when.time(after=time(22))`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .core import UNSET, Condition, checked, given
from .entities import Clock, Device, Entity, target_of
from .expressions import Expr, Span, Template, _logical


def _c(kind: str, body: Mapping[str, Any], **common: Any) -> Condition:
    return Condition({**given(alias=common.pop("alias", UNSET)), "condition": kind, **body, **given(**common)})


@checked
def state(entity: Entity | list[Entity], state: Any, *, attribute: str = UNSET, for_: Span = UNSET,
          match: str = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    return _c("state", {"entity_id": entity, **given(attribute=attribute), "state": state,
                        **given(for_=for_, match=match)}, enabled=enabled, alias=alias)


@checked
def numeric_state(entity: Entity | list[Entity], *, above: Any = UNSET, below: Any = UNSET, attribute: str = UNSET,
                  value_template: Template = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    if above is UNSET and below is UNSET:
        raise ValueError("numeric_state needs above= or below=")
    return _c("numeric_state", {"entity_id": entity, **given(
        attribute=attribute, above=above, below=below, value_template=value_template)}, enabled=enabled, alias=alias)


@checked
def time(*, after: Clock = UNSET, before: Clock = UNSET, weekday: Any = UNSET, enabled: bool | Template = UNSET,
         alias: str = UNSET) -> Condition:
    return _c("time", given(after=after, before=before, weekday=weekday), enabled=enabled, alias=alias)


@checked
def sun(*, after: str = UNSET, before: str = UNSET, after_offset: Span = UNSET, before_offset: Span = UNSET,
        enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    return _c("sun", given(after=after, before=before, after_offset=after_offset, before_offset=before_offset),
              enabled=enabled, alias=alias)


@checked
def template(value_template: Template, *, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    """A template string or an expression. An expression needs this only to add `enabled` or `alias`."""
    if isinstance(value_template, Expr):
        _logical(value_template)
    return _c("template", {"value_template": value_template}, enabled=enabled, alias=alias)


@checked
def triggered_by(id: str | list[str], *, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    """True when the trigger with this `id` fired."""
    return _c("trigger", {"id": id}, enabled=enabled, alias=alias)


@checked
def zone(entity: Entity, zone: Entity, *, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    return _c("zone", {"entity_id": entity, "zone": zone}, enabled=enabled, alias=alias)


@checked
def device(device: Device, *, domain: str, type: str, enabled: bool | Template = UNSET, alias: str = UNSET,
           **extra: Any) -> Condition:
    return _c("device", {"device_id": device, "domain": domain, "type": type, **extra}, enabled=enabled, alias=alias)


@checked
def purpose(kind: str, target: Any, *, enabled: bool | Template = UNSET, alias: str = UNSET, **options: Any) -> Condition:
    """Home Assistant's purpose-specific conditions: `when.purpose("media_player.is_playing", TV)`."""
    body: dict[str, Any] = {"target": target_of(target)}
    if options:
        body["options"] = given(**options)
    return _c(kind, body, enabled=enabled, alias=alias)


def _group(kind: str, conditions: tuple[Condition, ...], common: dict[str, Any]) -> Condition:
    return _c(kind, {"conditions": list(conditions)}, **common)


@checked
def all_of(*conditions: Condition, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    return _group("and", conditions, {"enabled": enabled, "alias": alias})


@checked
def any_of(*conditions: Condition, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    return _group("or", conditions, {"enabled": enabled, "alias": alias})


@checked
def none_of(*conditions: Condition, enabled: bool | Template = UNSET, alias: str = UNSET) -> Condition:
    """Home Assistant's `not`: true when every listed condition is false."""
    return _group("not", conditions, {"enabled": enabled, "alias": alias})


@checked
def raw(config: Mapping[str, Any]) -> Condition:
    return Condition(config)
