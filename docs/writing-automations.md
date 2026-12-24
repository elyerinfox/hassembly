# Writing automations

## The rules

1. **One automation, one Python file.** `App().discover(...)` refuses a file that defines two.
2. **Subclass `Automation`** and fill in its fields as class attributes.
3. **Every automation names its own output file** in `filepath`.
4. **Keep `id` stable.** Home Assistant ties history and UI customisations to it. Rename the class, the file or the alias
   freely, but not the id.

```python
# office/desk_lamp.py
from hassembly import Automation, conditions as when, triggers as on

from entities import DESK_LAMP, OFFICE_MOTION


class DeskLamp(Automation):
    id = "office_desk_lamp"
    filepath = "automations/office/desk_lamp.yaml"
    alias = "Office desk lamp"
    triggers = [on.state(OFFICE_MOTION, to="on")]
    conditions = [when.sun(after="sunset"), DESK_LAMP.state != "on"]
    actions = [DESK_LAMP.turn_on(brightness_pct=60)]
    mode = "restart"
```

Name the Python file, the class and the YAML file after the alias, so that each is easy to find from the others.

## Fields

| Field | Required | Notes |
|---|---|---|
| `id` | yes | a string, unique in the app |
| `filepath` | yes | relative to the Home Assistant configuration directory, ends in `.yaml`, unique in the app |
| `alias` | yes | the name shown in Home Assistant |
| `triggers`, `actions` | yes | `[]` if there really are none |
| `conditions`, `description`, `mode`, `max`, `max_exceeded`, `variables`, `trigger_variables`, `trace` | no | left out of the YAML when not given |
| `startup`, `on_drift` | no | see [Lifecycle](#lifecycle) |
| `suppress` | no | `{"entity-disabled": "off on purpose"}` silences a validation code; never written to the YAML |

`filepath` must be in a directory that `configuration.yaml` loads, e.g. `automation: !include_dir_list automations/`.

The models are [pydantic](https://docs.pydantic.dev) and strict: a misspelt field, a wrong type, or an action among the
triggers stops `synth` with the file and line. Nothing is converted silently.

## Building blocks

- `triggers as on`: `on.state(MOTION, to="on", for_=timedelta(minutes=1))`, `on.time(time(7))`, `on.sun("sunset")`, ...
- `conditions as when`: `when.state(LAMP, "off")`, `when.triggered_by("motion")`; combine with `&`, `|` and `~`
- `expressions as ex`: values and tests that Home Assistant works out, see below
- `actions as do`: `do.choose`, `do.if_`, `do.delay`, `do.notify`, and `do.action("domain.service", ...)` for the rest
- entities: `LAMP.turn_on(...)`, `HEATER.set_hvac_mode("off")`; `Light.group(A, B)`, `Light.in_area("office")`
- `Secret("name")` for `!secret name`

Write how long as a `timedelta` and a time of day as a `time`, both from Python's `datetime`: `for_=timedelta(minutes=3)`,
`when.time(after=time(22, 30), before=time(5))`, `on.sun("sunset", offset=timedelta(minutes=-30))`. Mixing the two up stops
`synth`. An expression, or an entity that holds a time, works too.

Python keywords get an underscore: `for_`, `from_`, `if_`. For anything missing, use `on.raw({...})`, `when.raw({...})`,
`do.raw({...})`, or subclass `RawAutomation` and give the whole `config`.

Keep entities and devices in one shared `entities.py`, so that an entity id is written once.

## Expressions instead of templates

Write Python, not `"{{ ... }}"` strings. An expression is not worked out when you run `synth`; it is turned into the
template that Home Assistant evaluates when the automation runs.

```python
from hassembly import expressions as ex

conditions = [
    HEATER.state.not_in("off", "unavailable") | (POWER.state.as_float(0) > 50),
]
actions = [
    LAMP.turn_on(brightness_pct=ex.min(round(LAMP.attr("brightness").as_int(0) / 255 * 100) + 10, 100)),
    do.notify("my_phone", f"Heater was {HEATER.state} at {ex.now().strftime('%H:%M')}, woken by {ex.trigger.id}"),
]
```

An expression works as a condition, as a value in an action, and inside an f-string.

| To get | Write |
|---|---|
| a state, always text | `LAMP.state == "on"` |
| a state as a number, `0` while it is unavailable | `POWER.state.as_float(0)`, `.as_int(0)` |
| an attribute | `LAMP.attr("brightness")` |
| and, or, not | `(a == 1) & (b == 2)`, <code>(a == 1) &#124; (b == 2)</code>, `~(a == 1)` |
| in, not in | `HEATER.state.in_("heat", "cool")`, `.not_in(...)`, `LAMP.attr("effect_list").contains("rainbow")` |
| a choice | `ex.if_(LAMP.state == "on", 100, 20)`, `ex.literal({"day": 100, "night": 15})[ex.var("level")]` |
| the smallest, the largest | `ex.min(a, b)`, `ex.max(a, b)` |
| what woke the automation | `ex.trigger.id`, `ex.trigger.to_state.state` |
| your own variables | `ex.var("level")`; also `ex.repeat`, `ex.this`, `ex.wait` |
| the time | `ex.now()`, `ex.today_at("22:00")`, and `datetime.timedelta` to add or subtract |
| any other Jinja filter, test or function | `x.filter("length")`, `x.is_("defined")`, `ex.call("range", 1, 5)` |

Comparisons need parentheses around them next to `&` and `|`. Python does not let a library change what `and`, `or`, `not`,
`in`, `if` and `a < x < b` do, so those stop `synth` and name what to write instead. So does comparing a state, which is
text, with a number.

A template with statements in it (`{% set %}`, `{% for %}`) has no expression form. Prefer `do.variables` and `ex.if_`; if that
does not do, a template string still works anywhere: `when.template("{% set ... %}")`.

## Lifecycle

`startup` says whether an automation is on after a restart, `on_drift` what to do when someone changed its YAML file:

```python
# office/heater_guard.py
from hassembly import Automation, Drift, Startup, triggers as on

from entities import DESK_LAMP


class HeaterGuard(Automation):
    id = "office_heater_guard"
    filepath = "automations/office/heater_guard.yaml"
    alias = "Office heater guard"
    startup = Startup.ENABLED
    on_drift = Drift.OVERWRITE
    triggers = [on.homeassistant("start")]
    actions = [DESK_LAMP.turn_off()]
```

| `startup` | After Home Assistant starts, or loads the automation anew |
|---|---|
| `Startup.LAST_STATE` (default) | on or off as it was before; on if it is new |
| `Startup.ENABLED` | on, even if someone turned it off |
| `Startup.DISABLED` | off, even if someone turned it on |

It can still be turned on and off in between. To switch off one trigger, condition or action, give that `enabled=False`.

| `on_drift` | When the file is not as `synth` last wrote it, the next `synth` |
|---|---|
| `Drift.STOP` (default) | writes nothing at all, and shows the difference |
| `Drift.OVERWRITE` | replaces the change with what Python says |
| `Drift.KEEP` | leaves the file as it is, so changes in Python do not reach it either, and says so |

`synth` notes a checksum in each file to notice this. Comments and layout do not count as a change, and neither does an edit
that matches the Python. The policy also applies when the automation was removed or moved, so an edited file is not silently
deleted. `synth --on-drift overwrite` (or `keep`, `stop`) decides for all of them, for that run.

This is about the files. Whether someone turned the automation off in Home Assistant is not drift: that is what `startup` is for.

What to do when an automation is triggered again while it still runs is `mode`, `max` and `max_exceeded`.

## Sharing behaviour

When several automations work alike, put the common part in a subclass with fields of its own and work out the triggers
and actions in `build`:

```python
# office/patterns.py
from hassembly import Automation, BinarySensor, Light, triggers as on


class MotionLight(Automation):
    motion: BinarySensor
    light: Light
    mode = "restart"

    def build(self) -> None:
        self.triggers = [on.state(self.motion, to="on")]
        self.actions = [self.light.turn_on()]
```

Each use is still its own file:

```python
# office/shelf_light.py
from entities import OFFICE_MOTION, SHELF
from office.patterns import MotionLight


class ShelfLight(MotionLight):
    id = "office_shelf_light"
    filepath = "automations/office/shelf_light.yaml"
    alias = "Office shelf light"
    motion = OFFICE_MOTION
    light = SHELF
```

New fields need a type (`light: Light`); filling in existing ones does not. Put helper values above the class rather than
in it, or annotate them with `ClassVar`.

## Before you commit

```bash
hassembly synth
```

```bash
hassembly validate
```
