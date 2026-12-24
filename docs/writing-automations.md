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
    conditions = [when.sun(after="sunset")]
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
| `conditions`, `description`, `mode`, `max`, `max_exceeded`, `variables`, `trigger_variables`, `initial_state`, `trace` | no | left out of the YAML when not given |
| `suppress` | no | `{"entity-disabled": "off on purpose"}` silences a validation code; never written to the YAML |

`filepath` must be in a directory that `configuration.yaml` loads, e.g. `automation: !include_dir_list automations/`.

The models are [pydantic](https://docs.pydantic.dev) and strict: a misspelt field, a wrong type, or an action among the
triggers stops `synth` with the file and line. Nothing is converted silently.

## Building blocks

- `triggers as on`: `on.state(MOTION, to="on", for_="00:01:00")`, `on.time("07:00:00")`, `on.sun("sunset")`, ...
- `conditions as when`: `when.state(LAMP, "off")`, `when.triggered_by("motion")`; combine with `&`, `|` and `~`
- `actions as do`: `do.choose`, `do.if_`, `do.delay`, `do.notify`, and `do.action("domain.service", ...)` for the rest
- entities: `LAMP.turn_on(...)`, `HEATER.set_hvac_mode("off")`; `Light.group(A, B)`, `Light.in_area("office")`
- `Secret("name")` for `!secret name`

Python keywords get an underscore: `for_`, `from_`, `if_`. For anything missing, use `on.raw({...})`, `when.raw({...})`,
`do.raw({...})`, or subclass `RawAutomation` and give the whole `config`.

Keep entities and devices in one shared `entities.py`, so that an entity id is written once.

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
