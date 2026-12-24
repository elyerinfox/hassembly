# Hassembly

Write Home Assistant automations in Python, synthesize one YAML file per automation, and check them against your live
instance before they ship. Modelled on aws-cdk.

**Writing automations? Start with the [guide](docs/writing-automations.md).** The rules in short: one automation per Python
file, as a subclass of `Automation` that names its own output `filepath`.

| aws-cdk | hassembly |
|---|---|
| App | the same |
| L1 `CfnBucket` | `RawAutomation`, `on.raw`, `when.raw`, `do.raw`, template strings |
| L2 `Bucket` | `Automation`, `Light`, `Climate`, `ZhaRemote`, ... |
| L3 patterns | an `Automation` subclass with fields of its own, reused by several automations |
| `cdk synth`, `diff`, `ls` | `hassembly synth`, `diff`, `ls` |
| `cdk migrate` | `hassembly import` |
| `cdk.context.json` | `hass.context.json` (`hassembly context`) |
| Aspects, cdk-nag suppressions | `app.add_aspect`, `suppress = {code: reason}` |

There is no `deploy`: copying the files to Home Assistant and reloading automations is left to you.

## Start

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```
app.py
home/__init__.py             empty
home/entities.py             the lights, sensors and remotes you have
home/hall_motion_light.py    one automation
```

```python
# app.py
from hassembly import App

App().discover("home")
```

```python
# home/hall_motion_light.py
from hassembly import Automation, actions as do, conditions as when, triggers as on

from home.entities import LAMP, MOTION


class HallMotionLight(Automation):
    id = "hall_motion_light"
    filepath = "automations/hall_motion_light.yaml"
    alias = "Hall motion light"
    triggers = [
        on.state(MOTION, to="on", id="motion"),
        on.state(MOTION, to="off", for_="00:03:00", id="quiet"),
    ]
    actions = [
        do.choose(
            do.case(when.triggered_by("motion") & when.sun(after="sunset"), [LAMP.turn_on(brightness_pct=60)]),
            do.case(when.triggered_by("quiet"), [LAMP.turn_off(transition=1)]),
        ),
    ]
    mode = "restart"
```

`hassembly synth` writes `hass.out/automations/hall_motion_light.yaml`.

## Commands

| Command | What it does |
|---|---|
| `hassembly synth [-o DIR]` | write the YAML; `-o` is the directory the filepaths are relative to (default `hass.out`) |
| `hassembly diff FILE_OR_DIR` | compare with existing YAML; exits 1 on any difference |
| `hassembly validate` | check against your Home Assistant |
| `hassembly context` | save a snapshot of Home Assistant, for `validate --offline` |
| `hassembly ls` | list each automation's filepath, id and alias |
| `hassembly import FILE_OR_DIR -o DIR` | generate Python from existing YAML |

All but `import` take `--app path/to/app.py` (default `app.py`). `hassembly COMMAND --help` lists every option.

## Output

Load the directory your filepaths are in from `configuration.yaml`:

```yaml
automation: !include_dir_list automations/
```

This replaces `automation: !include automations.yaml`. To keep making other automations in the Home Assistant UI, which
only edits `automations.yaml`, load both under different labels, and take the ported ones out of `automations.yaml` so
that none is loaded twice:

```yaml
automation: !include automations.yaml
automation python: !include_dir_list automations/
```

When an automation is renamed or removed, the next `synth` deletes its old file from the directories it still writes to.
It only deletes or overwrites files that carry its own header. If nothing is written to a directory any more, what is
left there is listed rather than deleted, because it could belong to someone else's app: delete it yourself.

`synth --single-file automations.yaml` writes one file with all automations instead.

## Reverse-engineer existing YAML

```bash
hassembly import automations.yaml -o my-home
```

This writes `app.py` and a `home` package: `entities.py`, plus one Python file per automation. `--groups` sorts them into
folders by room, `--device-names` names devices (both take small JSON files), and `--directory automations/me` sets where
the generated filepaths point.

Before writing anything, the importer runs the generated code and compares the result with your YAML. Anything the typed
API cannot express exactly (blueprints, unusual triggers) is kept as `raw(...)` and listed. Templates become
[Python expressions](docs/writing-automations.md#expressions-instead-of-templates); those with statements such as
`{% set %}` stay strings.

`hassembly diff automations.yaml` makes the same comparison at any time, against a file or a directory, and exits 1 on any
difference. The order of the automations themselves does not count. It is strict about
values, types, list order and the order of `variables`. It ignores mapping order elsewhere, and three renames that Home
Assistant itself makes on load: `platform` to `trigger`, `service` to `action`, and singular top-level keys to plural.
Templates count as equal if they parse to the same expression, so only spacing
and redundant parentheses inside the braces may differ; `diff` says how many do. YAML comments and anchors are not preserved.

## Validate against Home Assistant

Create a long-lived access token on your Home Assistant profile page, then:

```bash
export HASS_URL=http://homeassistant.local:8123 HASS_TOKEN=...
hassembly validate
```

It only reads; it never performs an action. `--yaml automations.yaml` checks a plain YAML file instead of the app.
Findings point at the Python line:

```
home/pantry_light.py:14: error [unsupported-field] light.pantry does not support rgb_color (color modes: brightness)
```

What it checks, all from what your instance reports about itself:

- entities, devices, areas, floors and labels exist and are enabled, including those named inside templates
- actions exist, with their required fields, and the target is of the right domain
- each targeted entity supports the action and every field: color modes, transitions, effects, HVAC modes, min/max values
- device triggers and actions are ones the device offers
- a `state` trigger or condition names a state the entity can have; `numeric_state` watches a number
- `condition: trigger` ids exist
- everything passes Home Assistant's own trigger, condition and action schemas

The last one alone is not enough: Home Assistant accepts a trigger on an entity that does not exist.

What it cannot check: values computed by templates, states a sensor may take but does not declare, and whether an action
will succeed at the moment it runs. Fields an integration accepts without documenting are warnings, not errors.

Use `--warn CODE` to demote a code, `--strict` to fail on warnings, and `suppress = {code: reason}` on the class for one exception.
For CI, save a snapshot with `hassembly context` and run `hassembly validate --offline`; that skips Home Assistant's own
schema check. The snapshot describes your home, so it is git-ignored by default.

## Secrets

`Secret("name")` renders `!secret name`, wherever a value is accepted: `on.webhook(Secret("door_webhook"))`.

## Tests

```bash
.venv/bin/pytest
```

```bash
.venv/bin/pytest -m hass
```

The second boots a disposable Home Assistant in Docker. Tests against a real house's 72 automations are skipped unless
that house's files are in `examples/`; they are private and not in this repository.
