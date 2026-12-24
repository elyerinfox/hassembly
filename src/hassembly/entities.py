"""Entities, devices and areas, with typed methods that build actions."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from typing import Any, ClassVar, Self, Unpack

from pydantic import BaseModel, ConfigDict
from typing_extensions import TypedDict  # pydantic needs this one before Python 3.12

from .core import UNSET, Action, Secret, checked, given
from .expressions import Expr, Template, state_attr, states

ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
Num = int | float | Template


class ActionOptions(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(strict=True, extra="forbid")  # pydantic would drop a misspelt option otherwise

    data: Mapping[str, Any]
    """Extra fields without a named argument. `data={}` renders an explicit empty mapping."""
    metadata: Mapping[str, Any]
    continue_on_error: bool
    enabled: bool | Template
    alias: str
    response_variable: str


class Device(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)

    device_id: str
    name: str = ""

    def __init__(self, device_id: str, name: str = ""):
        super().__init__(device_id=device_id, name=name)

    def __hass_value__(self) -> str:
        return self.device_id

    def __hass_target__(self) -> dict[str, Any]:
        return {"device_id": self.device_id}

    def __str__(self) -> str:
        return self.device_id

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.device_id!r}, {self.name!r})"


class ZhaRemote(Device):
    """A Zigbee button or knob; subtypes are the names ZHA gives each button."""

    def _press(self, kind: str, button: str, options: dict[str, Any]):
        from . import triggers

        return triggers.device(self, domain="zha", type=f"remote_button_{kind}_press", subtype=button, **options)

    def short_press(self, button: str, **options: Any):
        return self._press("short", button, options)

    def double_press(self, button: str, **options: Any):
        return self._press("double", button, options)

    def long_press(self, button: str, **options: Any):
        return self._press("long", button, options)


class Area(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)

    area_id: str

    def __init__(self, area_id: str):
        super().__init__(area_id=area_id)

    def __hass_value__(self) -> str:
        return self.area_id

    def __hass_target__(self) -> dict[str, Any]:
        return {"area_id": self.area_id}


class Entity(BaseModel):
    """One entity, or via `group`/`on_device`/`in_area` several that are targeted together.

    `LAMP.state` and `LAMP.attr("brightness")` are expressions that Home Assistant evaluates (see `expressions`).
    `str(entity)` is the entity id.
    """

    model_config = ConfigDict(strict=True, frozen=True)
    domain: ClassVar[str] = ""

    target: dict[str, str | list[str]]

    def __init__(self, entity_id: str = "", /, *, target: dict[str, str | list[str]] | None = None):
        if target is not None:
            super().__init__(target=target)
            return
        if self.domain and "." not in entity_id:
            entity_id = f"{self.domain}.{entity_id}"
        if not ENTITY_ID.match(entity_id):
            raise ValueError(f"not an entity id: {entity_id!r}")
        if self.domain and entity_id.split(".")[0] != self.domain:
            raise ValueError(f"{type(self).__name__} cannot be {entity_id!r}")
        super().__init__(target={"entity_id": entity_id})

    @classmethod
    def group(cls, *members: Entity) -> Self:
        """Several entities as one target (always a YAML list, even for one member)."""
        ids: list[str] = []
        for member in members:
            if cls.domain and not isinstance(member, cls):
                raise TypeError(f"{cls.__name__}.group cannot hold {member!r}")
            value = member.__hass_value__()
            ids.extend(value if isinstance(value, list) else [value])
        return cls(target={"entity_id": ids})

    @classmethod
    def on_device(cls, device: Device) -> Self:
        """Every entity of this domain on a device."""
        return cls(target={"device_id": device.device_id})

    @classmethod
    def in_area(cls, area: Area | str) -> Self:
        """Every entity of this domain in an area."""
        return cls(target={"area_id": area.area_id if isinstance(area, Area) else area})

    @classmethod
    def from_template(cls, template: Template) -> Self:
        """An entity only known at run time, e.g. `Light.from_template(ex.trigger.entity_id)`."""
        return cls(target={"entity_id": str(template)})

    @property
    def entity_id(self) -> str:
        value = self.target.get("entity_id")
        if not isinstance(value, str):
            raise ValueError(f"{self!r} is not a single entity")
        return value

    @property
    def state(self) -> Expr:
        """Its state when the automation runs. Always text: `POWER.state.as_float(0) > 50`."""
        return states(self.entity_id)

    def attr(self, name: str) -> Expr:
        """One of its attributes when the automation runs, or none if it has no such attribute."""
        return state_attr(self.entity_id, name)

    def __hass_value__(self) -> str | list[str]:
        if "entity_id" not in self.target:
            raise ValueError(f"{self!r} can only be used as an action target")
        return self.target["entity_id"]

    def __hass_target__(self) -> dict[str, Any]:
        return self.target

    def __str__(self) -> str:
        return self.entity_id

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(f'{k}={v!r}' for k, v in self.target.items())})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Entity) and self.target == other.target

    def __hash__(self) -> int:
        return hash(repr(self.target))

    def call(self, service: str, fields: Mapping[str, Any] | None = None, /, **options: Unpack[ActionOptions]) -> Action:
        """Perform `domain.service` (or a fully named one) on this target."""
        from . import actions

        extra = options.pop("data", UNSET)
        given_fields = given(**(fields or {}))
        if given_fields or extra is not UNSET:
            options["data"] = {**given_fields, **(extra or {})}
        name = service if "." in service else f"{self.domain or self.entity_id.split('.')[0]}.{service}"
        return actions.action(name, target=self, **options)


Clock = dt.time | Entity | Template | Mapping[str, Any] | Secret
"""A time of day: a `time`, or an entity that holds one."""


def target_of(value: Any) -> Any:
    if hasattr(value, "__hass_target__"):
        return value.__hass_target__()
    if isinstance(value, (list, tuple)):
        return Entity.group(*value).__hass_target__()
    return value


class _Toggle(Entity):
    @checked
    def turn_on(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_on", **o)

    @checked
    def turn_off(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_off", **o)

    @checked
    def toggle(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("toggle", **o)


class Switch(_Toggle):
    domain = "switch"


class InputBoolean(_Toggle):
    domain = "input_boolean"


class AutomationEntity(_Toggle):
    domain = "automation"

    @checked
    def trigger(self, *, skip_condition: bool = UNSET, **o: Unpack[ActionOptions]) -> Action:
        return self.call("trigger", {"skip_condition": skip_condition}, **o)


_COLORS = ("color_temp_kelvin", "hs_color", "rgb_color", "rgbw_color", "rgbww_color", "xy_color", "color_name", "white")
_BRIGHTNESS = ("brightness", "brightness_pct", "brightness_step", "brightness_step_pct")


def _light_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Fail in Python on what Home Assistant would only reject when the automation runs."""
    fields = given(**fields)
    for names in (_COLORS, _BRIGHTNESS):
        if len(used := [n for n in names if n in fields]) > 1:
            raise ValueError(f"pick one of {', '.join(used)}")
    limits = {"brightness": (0, 255), "brightness_pct": (0, 100), "brightness_step": (-255, 255),
              "brightness_step_pct": (-100, 100), "transition": (0, 6553)}
    for name, (low, high) in limits.items():
        value = fields.get(name)
        if isinstance(value, (int, float)) and not low <= value <= high:
            raise ValueError(f"{name}={value} is outside {low}..{high}")
    return fields


class Light(Entity):
    domain = "light"

    @checked
    def turn_on(self, *, brightness_pct: Num = UNSET, brightness: Num = UNSET, brightness_step_pct: Num = UNSET,
                brightness_step: Num = UNSET, color_temp_kelvin: Num = UNSET, hs_color: Any = UNSET,
                rgb_color: Any = UNSET, rgbw_color: Any = UNSET, rgbww_color: Any = UNSET, xy_color: Any = UNSET,
                color_name: Template = UNSET, white: Num = UNSET, effect: Template = UNSET, flash: Template = UNSET,
                transition: Num = UNSET, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_on", _light_fields({
            "brightness_pct": brightness_pct, "brightness": brightness, "brightness_step_pct": brightness_step_pct,
            "brightness_step": brightness_step, "color_temp_kelvin": color_temp_kelvin, "hs_color": hs_color,
            "rgb_color": rgb_color, "rgbw_color": rgbw_color, "rgbww_color": rgbww_color, "xy_color": xy_color,
            "color_name": color_name, "white": white, "effect": effect, "flash": flash, "transition": transition}), **o)

    @checked
    def turn_off(self, *, transition: Num = UNSET, flash: Template = UNSET, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_off", _light_fields({"transition": transition, "flash": flash}), **o)

    @checked
    def toggle(self, *, brightness_pct: Num = UNSET, color_temp_kelvin: Num = UNSET, hs_color: Any = UNSET,
               rgb_color: Any = UNSET, effect: Template = UNSET, transition: Num = UNSET,
               **o: Unpack[ActionOptions]) -> Action:
        return self.call("toggle", _light_fields({
            "brightness_pct": brightness_pct, "color_temp_kelvin": color_temp_kelvin, "hs_color": hs_color,
            "rgb_color": rgb_color, "effect": effect, "transition": transition}), **o)


class Climate(_Toggle):
    domain = "climate"

    @checked
    def set_hvac_mode(self, hvac_mode: Template, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_hvac_mode", {"hvac_mode": hvac_mode}, **o)

    @checked
    def set_temperature(self, temperature: Num = UNSET, *, target_temp_high: Num = UNSET, target_temp_low: Num = UNSET,
                        hvac_mode: Template = UNSET, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_temperature", {"temperature": temperature, "target_temp_high": target_temp_high,
                                             "target_temp_low": target_temp_low, "hvac_mode": hvac_mode}, **o)

    @checked
    def set_preset_mode(self, preset_mode: Template, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_preset_mode", {"preset_mode": preset_mode}, **o)

    @checked
    def set_fan_mode(self, fan_mode: Template, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_fan_mode", {"fan_mode": fan_mode}, **o)


class Lock(Entity):
    domain = "lock"

    @checked
    def lock(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("lock", **o)

    @checked
    def unlock(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("unlock", **o)


class Cover(Entity):
    domain = "cover"

    @checked
    def open(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("open_cover", **o)

    @checked
    def close(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("close_cover", **o)

    @checked
    def set_position(self, position: Num, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_cover_position", {"position": position}, **o)


class Fan(_Toggle):
    domain = "fan"

    @checked
    def set_percentage(self, percentage: Num, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_percentage", {"percentage": percentage}, **o)


class MediaPlayer(_Toggle):
    domain = "media_player"

    @checked
    def play(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("media_play", **o)

    @checked
    def pause(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("media_pause", **o)

    @checked
    def set_volume(self, volume_level: Num, **o: Unpack[ActionOptions]) -> Action:
        return self.call("volume_set", {"volume_level": volume_level}, **o)

    @checked
    def select_source(self, source: Template, **o: Unpack[ActionOptions]) -> Action:
        return self.call("select_source", {"source": source}, **o)


class InputNumber(Entity):
    domain = "input_number"

    @checked
    def set_value(self, value: Num, **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_value", {"value": value}, **o)


class InputSelect(Entity):
    domain = "input_select"

    @checked
    def select_option(self, option: Template, **o: Unpack[ActionOptions]) -> Action:
        return self.call("select_option", {"option": option}, **o)


class InputDatetime(Entity):
    domain = "input_datetime"

    @checked
    def set_datetime(self, datetime: Template = UNSET, *, date: Template = UNSET, time: Template = UNSET,
                     **o: Unpack[ActionOptions]) -> Action:
        return self.call("set_datetime", {"datetime": datetime, "date": date, "time": time}, **o)


class Button(Entity):
    domain = "button"

    @checked
    def press(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("press", **o)


class Scene(Entity):
    domain = "scene"

    @checked
    def turn_on(self, *, transition: Num = UNSET, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_on", {"transition": transition}, **o)

    @checked
    def delete(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("delete", **o)


class Script(Entity):
    domain = "script"

    @checked
    def turn_on(self, *, variables: Mapping[str, Any] = UNSET, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_on", {"variables": variables}, **o)

    @checked
    def turn_off(self, **o: Unpack[ActionOptions]) -> Action:
        return self.call("turn_off", **o)


class BinarySensor(Entity):
    domain = "binary_sensor"


class Sensor(Entity):
    domain = "sensor"


class Event(Entity):
    domain = "event"


class Person(Entity):
    domain = "person"


class Zone(Entity):
    domain = "zone"


class Weather(Entity):
    domain = "weather"


def _subclasses(cls: type[Entity]) -> list[type[Entity]]:
    return [s for c in cls.__subclasses__() for s in (c, *_subclasses(c))]


DOMAIN_CLASSES: dict[str, type[Entity]] = {c.domain: c for c in _subclasses(Entity) if c.domain}
