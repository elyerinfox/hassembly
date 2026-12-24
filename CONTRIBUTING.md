# Contributing

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
.venv/bin/ruff check .
```

```bash
.venv/bin/pytest
```

The tests that need Docker boot a disposable Home Assistant:

```bash
.venv/bin/pytest -m hass
```

A few tests run against a real house's automations. Those are private and not in this repository, so the tests are skipped.

## Where things are

| Module | |
|---|---|
| `core` | `App`, `Automation`, and turning them into plain data |
| `entities`, `triggers`, `conditions`, `actions` | the building blocks |
| `expressions` | Python expressions to Jinja |
| `pythonize`, `importer` | the way back: Jinja and YAML to Python |
| `parity` | whether two automations are the same |
| `yamlio` | reading and writing the files, and noticing changes by others |
| `testing`, `engine` | tests for automations: your side of it, and the side that runs inside Home Assistant |
| `hass`, `validate`, `container` | talking to Home Assistant, the checks, and a disposable one in Docker |
| `cli` | the commands |

The code in the README, the docs and `examples/` is run by the tests, so change them together.
