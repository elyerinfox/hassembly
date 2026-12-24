"""Triggers. Conventionally imported as `on`: `on.state(MOTION, to="on", for_=timedelta(minutes=3))`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .core import UNSET, Trigger, checked, given
from .entities import Clock, Device, Entity, target_of
from .expressions import Span, Template


def _t(kind: str, body: Mapping[str, Any], **common: Any) -> Trigger:
    return Trigger({"trigger": kind, **body, **given(**common)})


@checked
def state(entity: Entity | list[Entity], *, to: Any = UNSET, from_: Any = UNSET, not_to: Any = UNSET,
          not_from: Any = UNSET, attribute: str = UNSET, for_: Span = UNSET, id: str = UNSET,
          enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    return _t("state", {"entity_id": entity, **given(
        attribute=attribute, from_=from_, not_from=not_from, to=to, not_to=not_to, for_=for_)},
        id=id, enabled=enabled, alias=alias)


@checked
def numeric_state(entity: Entity | list[Entity], *, above: Any = UNSET, below: Any = UNSET, attribute: str = UNSET,
                  value_template: Template = UNSET, for_: Span = UNSET, id: str = UNSET, enabled: bool | Template = UNSET,
                  alias: str = UNSET) -> Trigger:
    if above is UNSET and below is UNSET:
        raise ValueError("numeric_state needs above= or below=")
    return _t("numeric_state", {"entity_id": entity, **given(
        attribute=attribute, above=above, below=below, value_template=value_template, for_=for_)},
        id=id, enabled=enabled, alias=alias)


@checked
def time(at: Clock | list[Clock], *, weekday: Any = UNSET, id: str = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    return _t("time", {"at": at, **given(weekday=weekday)}, id=id, enabled=enabled, alias=alias)


@checked
def time_pattern(*, hours: Any = UNSET, minutes: Any = UNSET, seconds: Any = UNSET, id: str = UNSET,
                 enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    return _t("time_pattern", given(hours=hours, minutes=minutes, seconds=seconds), id=id, enabled=enabled, alias=alias)


@checked
def sun(event: str, *, offset: Span = UNSET, id: str = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    return _t("sun", {"event": event, **given(offset=offset)}, id=id, enabled=enabled, alias=alias)


@checked
def template(value_template: Template, *, for_: Span = UNSET, id: str = UNSET, enabled: bool | Template = UNSET,
             alias: str = UNSET) -> Trigger:
    return _t("template", {"value_template": value_template, **given(for_=for_)}, id=id, enabled=enabled, alias=alias)


@checked
def webhook(webhook_id: Any, *, allowed_methods: list[str] = UNSET, local_only: bool = UNSET, id: str = UNSET,
            enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    return _t("webhook", {"webhook_id": webhook_id, **given(allowed_methods=allowed_methods, local_only=local_only)},
              id=id, enabled=enabled, alias=alias)


@checked
def homeassistant(event: str, *, id: str = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    """`event` is "start" or "shutdown"."""
    return _t("homeassistant", {"event": event}, id=id, enabled=enabled, alias=alias)


@checked
def event(event_type: Any, *, event_data: Mapping[str, Any] = UNSET, context: Mapping[str, Any] = UNSET,
          id: str = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET) -> Trigger:
    return _t("event", {"event_type": event_type, **given(event_data=event_data, context=context)},
              id=id, enabled=enabled, alias=alias)


@checked
def mqtt(topic: str, *, payload: str = UNSET, value_template: Template = UNSET, id: str = UNSET, enabled: bool | Template = UNSET,
         alias: str = UNSET) -> Trigger:
    return _t("mqtt", {"topic": topic, **given(payload=payload, value_template=value_template)},
              id=id, enabled=enabled, alias=alias)


@checked
def zone(entity: Entity, zone: Entity, event: str, *, id: str = UNSET, enabled: bool | Template = UNSET,
         alias: str = UNSET) -> Trigger:
    return _t("zone", {"entity_id": entity, "zone": zone, "event": event}, id=id, enabled=enabled, alias=alias)


@checked
def device(device: Device, *, domain: str, type: str, subtype: str = UNSET, id: str = UNSET, enabled: bool | Template = UNSET,
           alias: str = UNSET, **extra: Any) -> Trigger:
    return _t("device", {"device_id": device, "domain": domain, "type": type, **given(subtype=subtype), **extra},
              id=id, enabled=enabled, alias=alias)


@checked
def purpose(kind: str, target: Any, *, id: str = UNSET, enabled: bool | Template = UNSET, alias: str = UNSET,
            **options: Any) -> Trigger:
    """Home Assistant's purpose-specific triggers: `on.purpose("light.turned_on", LAMP, behavior="each")`."""
    body: dict[str, Any] = {"target": target_of(target)}
    if options:
        body["options"] = given(**options)
    return _t(kind, body, id=id, enabled=enabled, alias=alias)


@checked
def raw(config: Mapping[str, Any]) -> Trigger:
    return Trigger(config)
