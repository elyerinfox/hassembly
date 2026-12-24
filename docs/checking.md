# Checking automations

This is about whether Home Assistant can run them. Whether they do what you want is what [tests](testing.md) are for.

## Against your Home Assistant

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

Use `--warn CODE` to demote a code, `--strict` to fail on warnings, and `suppress = {code: reason}` on the class for one
exception. `--beside automations.yaml` also checks that no id is used in that file too, as Home Assistant would load only one.

## Without access to it

A CI job usually cannot reach your Home Assistant, and should not have its token. Three ways to check without:

| Command | Checks |
|---|---|
| `hassembly validate --offline` | everything but Home Assistant's own schemas, against a snapshot you took earlier |
| `hassembly validate --static` | only what the automations say themselves: template syntax, trigger ids, impossible states |
| either with `--container` | also Home Assistant's own schemas, using an empty one started in Docker |

Take the snapshot where you can reach Home Assistant, and again when an automation starts using something new:

```bash
hassembly context --used-only
```

`--used-only` leaves out whatever your automations do not refer to. Without it, `hass.context.json` describes your whole home.
Access tokens and coordinates are never saved, but states are, so think before you commit one to a public repository.

## In a pull request

This GitHub workflow fails if the committed YAML is not what the Python says, or if the automations have mistakes:

```yaml
on:
  pull_request:
    paths: [automations/**]
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with: {python-version: "3.13"}
      - run: pip install git+https://github.com/elyerinfox/hassembly
      - run: hassembly synth --app automations/source/app.py -o .
      - run: git add -A && git diff --cached --exit-code
      - run: hassembly validate --app automations/source/app.py --offline --container --beside automations.yaml
```
