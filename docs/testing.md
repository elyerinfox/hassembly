# Testing automations

A test puts your automation in a Home Assistant with nothing else in it, makes something happen, and looks at what the
automation did:

```python
from datetime import time, timedelta

from entities import DESK_LAMP, MOTION
from office.desk_lamp import DeskLamp


def test_on_after_sunset(home):
    home.load(DeskLamp)
    home.at(time(21))
    home.set(MOTION, "on")
    assert home.calls == [DESK_LAMP.turn_on(brightness_pct=60)]


def test_off_only_after_three_minutes(home):
    home.set(MOTION, "on")
    home.load(DeskLamp)
    home.set(MOTION, "off")
    home.advance(timedelta(minutes=2, seconds=59))
    assert home.calls == []
    home.advance(timedelta(seconds=1))
    assert home.calls == [DESK_LAMP.turn_off(transition=2)]
```

Put them in `test_*.py` files in a `tests` directory next to `app.py`. They are [pytest](https://docs.pytest.org) tests, so
fixtures and `parametrize` work too.

```bash
pip install "hassembly[test] @ git+https://github.com/elyerinfox/hassembly"
```

```bash
hassembly test
```

This is Home Assistant's own code deciding what triggers, which conditions hold and what a template says, in Docker and
without a network. Only three things are different: time stands still until the test moves it, actions are written down
instead of carried out, and buttons and webhooks are pressed by the test. Your real Home Assistant is not involved.

## What `home` can do

| | |
|---|---|
| `home.set(LAMP, "on", brightness=128)` | change a state, attributes or both; before `load` it is how things already were |
| `home.load(DeskLamp)` | add the automation, or several at once; `starting=True` as when Home Assistant starts |
| `home.at(time(21))` | let time pass until then, or until a `datetime` |
| `home.advance(timedelta(minutes=3))` | let that much time pass |
| `home.fire(REMOTE.short_press("on"))` | set off a trigger from the outside: a device, webhook, MQTT message, tag or sentence |
| `home.event("doorbell", button=1)` | fire an event |
| `home.answer("weather.get_forecasts", {...})` | what an action returns to the automation |
| `home.calls` | what the automations did, in order; each equals the action you would write, and has `.action` and `.data` |
| `home.state(LAMP)`, `home.attr(LAMP, "brightness")` | states follow simple actions: on, off, modes, temperatures, locks, covers |

It starts at noon on Monday 5 January 2026 in Amsterdam. Where it is dark when matters, set `home.start`, `home.time_zone`,
`home.latitude` and `home.longitude` first.

An error in the automation while it runs, such as a template that fails or an option an action does not have, fails the test.

## Every automation needs a test

`hassembly test` also fails if no passing test makes an automation act:

```
office/heater_guard.py:8: error [untested] no passing test makes it act
```

It warns about triggers no test sets off, and about options of a `choose` and sides of an `if` that no test reaches. Add
`--strict` to fail on those too. For an automation that cannot be tested, say why:

```python
class PorchLight(Automation):
    suppress = {"untested": "a blueprint, tested by its author"}
```

While you are getting there, `--warn untested` lets untested automations pass with a warning. `-k NAME` runs only some of the
tests, and then nothing is required.

## Without Docker

`--python PATH` uses a Python that has Home Assistant installed instead, which is quicker to set up in CI. Home Assistant
2026.12 needs Python 3.14:

```yaml
- uses: actions/setup-python@v7
  with: {python-version: "3.14"}
- run: pip install "hassembly[test] @ git+https://github.com/elyerinfox/hassembly" homeassistant==2026.12.3
- run: hassembly test --app automations/source/app.py --python python
```

## What a test does not tell you

- whether the entities exist and your devices can do what is asked: that is what [`hassembly validate`](checking.md) is for
- whether a device really does it
- device conditions, and actions on a whole area or device do not change any states
