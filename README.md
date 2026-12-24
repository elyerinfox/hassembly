# Hassembly

Write [Home Assistant](https://www.home-assistant.io) automations in Python. Hassembly turns them into ordinary automation
YAML, one file each, and checks them against your Home Assistant before they get there.

```python
class DeskLamp(Automation):
    id = "office_desk_lamp"
    filepath = "automations/office/desk_lamp.yaml"
    alias = "Office desk lamp"
    triggers = [
        on.state(MOTION, to="on", id="arrived"),
        on.state(MOTION, to="off", for_=timedelta(minutes=3), id="left"),
    ]
    actions = [
        do.choose(
            do.case(when.triggered_by("arrived") & when.sun(after="sunset"), [DESK_LAMP.turn_on(brightness_pct=60)]),
            do.case(when.triggered_by("left"), [DESK_LAMP.turn_off(transition=2)]),
        ),
    ]
```

- **Typed.** A misspelt option or a wrong type is an error at your own file and line, not a surprise at night.
- **No template strings.** `POWER.state.as_float(0) > 50` becomes the Jinja that Home Assistant needs.
- **Checked against your home.** Does the entity exist? Does that lamp do colour? Is that a mode this heater has?
- **Tested.** [Tests](docs/testing.md) run in Home Assistant's own engine, where a night takes milliseconds, and an automation without one fails.
- **Works with what you have.** It [imports existing YAML](docs/importing.md) and proves that the result is equivalent.
- **Nothing to run.** Home Assistant only sees YAML; there is no add-on or integration to install.

## Install

Hassembly needs Python 3.11 or later. It is not on PyPI yet:

```bash
pip install git+https://github.com/elyerinfox/hassembly
```

## Get started

Already have automations? Turn them into Python:

```bash
hassembly import automations.yaml
```

Starting fresh? Copy [`examples/office`](examples/office), which looks like this:

```
app.py                   App().discover("office")
entities.py              the lights, sensors and remotes you have
office/__init__.py       empty
office/desk_lamp.py      one automation per file
office/heater_guard.py
tests/                   what they should do
```

Then write the YAML into your Home Assistant configuration directory:

```bash
hassembly synth -o /path/to/config
```

and have `configuration.yaml` load it, next to the automations you keep making in the UI:

```yaml
automation: !include automations.yaml
automation python: !include_dir_list automations/
```

## Commands

| Command | What it does |
|---|---|
| `hassembly synth` | write the YAML |
| `hassembly diff FILE_OR_DIR` | compare with existing YAML; exits 1 on any difference |
| `hassembly validate` | check against your Home Assistant; it only reads |
| `hassembly test` | run your tests, and fail if an automation has none |
| `hassembly context` | save a snapshot of Home Assistant, to validate without access to it |
| `hassembly ls` | list each automation's filepath, id and alias |
| `hassembly import FILE_OR_DIR` | generate Python from existing YAML |

All but `import` take `--app path/to/app.py` (default `app.py`). `hassembly COMMAND --help` lists every option.

## Documentation

- [Writing automations](docs/writing-automations.md): the rules, the building blocks, expressions, and settings for restarts
- [The YAML it writes](docs/output.md): loading it, cleaning up, and what happens when someone edits it
- [Checking automations](docs/checking.md): against your Home Assistant, or in a pull request
- [Testing automations](docs/testing.md): with a clock you control, and none left untested
- [Importing existing automations](docs/importing.md)
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE)
