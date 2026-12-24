"""Runs inside a Python that has Home Assistant, not inside yours: see testing.py, which starts it.

It is Home Assistant's own core and automation engine, with three things replaced: the clock, which only moves when a
test moves it; actions, which are recorded instead of carried out; and triggers that come from the outside (devices,
webhooks, MQTT, ...), which only a test can fire. Commands arrive as lines of JSON on stdin.
"""

import asyncio
import datetime as dt
import json
import logging
import os
import sys
import tempfile
import time
import unittest.mock

EPSILON = 1e-5
EXTERNAL = {"device", "webhook", "mqtt", "tag", "conversation"}
# Loading one makes its actions, purpose-specific triggers and conditions known. No devices, no network.
DOMAINS = {
    "alarm_control_panel", "binary_sensor", "button", "climate", "counter", "cover", "event", "fan", "humidifier", "input_boolean",
    "input_button", "input_datetime", "input_number", "input_select", "input_text", "lawn_mower", "light", "lock", "media_player",
    "number", "person", "remote", "scene", "script", "select", "sensor", "siren", "sun", "switch", "text", "timer", "update",
    "vacuum", "valve", "water_heater", "weather", "zone",
}


class Clock:
    """`loop` is what timers go by, `wall` what the automations see. Kept a fixed distance apart: adding up every step
    instead would add up rounding errors too, and stop just short of the minute something is due.
    """

    loop = 0.0
    epoch = 0.0

    @property
    def wall(self) -> float:
        return self.epoch + self.loop


CLOCK = Clock()


class Loop(asyncio.SelectorEventLoop):
    """An event loop whose timers follow the test's clock, and that does file access in place, so nothing is left to wait for."""

    def time(self) -> float:
        return CLOCK.loop

    def run_in_executor(self, executor, func, *args):
        future = self.create_future()
        try:
            future.set_result(func(*args))
        except Exception as error:  # noqa: BLE001
            future.set_exception(error)
        return future


async def settle() -> None:
    """Until everything has happened that can happen without time passing."""
    loop = asyncio.get_running_loop()
    for _ in range(100_000):
        await asyncio.sleep(0)
        if not loop._ready:
            return
    raise Failure("the automations never come to rest; is there an endless repeat without a delay, or two that trigger each other?")


async def move_to(target: float) -> None:
    loop = asyncio.get_running_loop()
    await settle()
    for _ in range(1_000_000):
        waiting = [h._when for h in loop._scheduled if not h._cancelled and h._when <= target + EPSILON]
        if not waiting:
            break
        CLOCK.loop = max(min(waiting) + EPSILON, CLOCK.loop)
        await settle()
    else:
        raise Failure("too much happens in this much time")
    CLOCK.loop = max(target, CLOCK.loop)


class Failure(Exception):
    """Something the test's author should hear about."""


class Errors(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if record.levelno >= logging.ERROR or (record.name.startswith("homeassistant.components.automation") and "rror" in text):
            if record.exc_info and record.exc_info[1]:
                text += f": {record.exc_info[1]!r}"
            self.found.append(text)


time.time = lambda: CLOCK.wall

import homeassistant.util.dt as dt_util  # noqa: E402

dt_util.utcnow = lambda: dt.datetime.fromtimestamp(CLOCK.wall, dt.UTC)
dt_util.now = lambda time_zone=None: dt.datetime.fromtimestamp(CLOCK.wall, time_zone or dt_util.DEFAULT_TIME_ZONE)
sys.modules["homeassistant.util"].utcnow = dt_util.utcnow

from homeassistant import bootstrap, config_entries, core, loader  # noqa: E402
from homeassistant.const import EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_STARTED  # noqa: E402
from homeassistant.helpers import event as event_helper, trigger as trigger_helper  # noqa: E402
from homeassistant.helpers.json import json_dumps  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

event_helper.RANDOM_MICROSECOND_MIN = event_helper.RANDOM_MICROSECOND_MAX = 0


def _same_trigger(config: dict) -> dict:
    kind = config.get("trigger", config.get("platform"))
    return {"trigger": kind, **{k: v for k, v in config.items() if k not in ("trigger", "platform", "id", "alias", "enabled", "variables")}}


class External:
    """Stands in for the integration behind a trigger from the outside."""

    listeners: list = []

    @staticmethod
    async def async_validate_trigger_config(hass, config):
        return config

    @staticmethod
    async def async_attach_trigger(hass, config, action, trigger_info):
        entry = (_same_trigger(config), action, trigger_info)
        External.listeners.append(entry)
        return lambda: External.listeners.remove(entry)


_real_platform = trigger_helper._async_get_trigger_platform


async def _platform(hass, key):
    return (key, External) if key in EXTERNAL else await _real_platform(hass, key)


trigger_helper._async_get_trigger_platform = _platform


class House:
    """One test's Home Assistant."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.loaded: list[str] = []
        self.answers: dict[str, dict] = {}

    async def begin(self, now: str, time_zone: str, latitude: float, longitude: float, unit_system: str) -> None:
        External.listeners = []
        zone = await dt_util.async_get_time_zone(time_zone)
        if zone is None:
            raise Failure(f"unknown time zone {time_zone!r}")
        CLOCK.loop, CLOCK.epoch = 0.0, dt.datetime.fromisoformat(now).replace(tzinfo=zone).timestamp()
        self.dir = tempfile.TemporaryDirectory()
        self.hass = hass = core.HomeAssistant(self.dir.name)
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await hass.config.async_update(time_zone=time_zone, latitude=latitude, longitude=longitude, unit_system=unit_system)
        await bootstrap.async_load_base_functionality(hass)
        # Some domains add pages to the web server, which nobody is going to visit.
        hass.http = unittest.mock.MagicMock()
        hass.config.components.add("http")
        for name in ("homeassistant", "sun"):
            await async_setup_component(hass, name, {name: {}})
        hass.set_state(core.CoreState.running)
        await settle()

    async def end(self) -> dict:
        from homeassistant.components.trace.const import DATA_TRACE

        reached = {}
        for id in self.loaded:
            bucket = self.hass.data.get(DATA_TRACE, {}).get(f"automation.{id}")
            steps = reached[id] = set()
            for run in bucket.runs.values() if bucket else ():
                for path, elements in run.as_extended_dict()["trace"].items():
                    steps.add(path)
                    steps.update(f"{path}={e['result']['choice']}" for e in elements if "choice" in (e.get("result") or {}))
        for task in asyncio.all_tasks() - {asyncio.current_task()}:
            task.cancel()
        await settle()
        for handle in asyncio.get_running_loop()._scheduled:
            handle.cancel()
        self.hass.import_executor.shutdown(wait=False)
        self.dir.cleanup()
        return {id: sorted(steps) for id, steps in reached.items()}

    async def set(self, entity: str, state: str | None, attributes: dict) -> None:
        old = self.hass.states.get(entity)
        if state is None:
            state = old.state if old else "unknown"
        self.hass.states.async_set(entity, state, {**(old.attributes if old else {}), **attributes})

    async def load(self, configs: list[dict], domains: list[str], entities: list[str], starting: bool) -> None:
        hass = self.hass
        for domain in sorted(DOMAINS & set(domains)):
            await async_setup_component(hass, domain, {})
        for entity in entities:
            if core.valid_entity_id(entity) and not hass.states.get(entity):
                hass.states.async_set(entity, "unknown")
        await settle()
        if starting:
            hass.set_state(core.CoreState.starting)
        configs = [{**c, "trace": {"stored_traces": 100_000}} for c in configs]
        if self.loaded:
            raise Failure("load everything the test needs with one home.load(...)")
        self.loaded = [c["id"] for c in configs]
        if not await async_setup_component(hass, "automation", {"automation": configs}):
            raise Failure("Home Assistant does not accept the automations")
        await settle()
        states = hass.states.async_all("automation")
        for config in configs:
            state = next((s for s in states if s.attributes.get("id") == config["id"]), None)
            if state is None or state.state == "unavailable":
                raise Failure(f"Home Assistant does not accept {config.get('alias', config['id'])!r}")
        if starting:
            hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
            await settle()
            hass.set_state(core.CoreState.running)
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)

    async def fire(self, trigger: dict, data: dict) -> None:
        wanted = _same_trigger(trigger)
        found = [entry for entry in External.listeners if entry[0] == wanted]
        if not found:
            raise Failure(f"no loaded automation has the trigger {wanted}")
        for _, action, info in found:
            variables = {**info["trigger_data"], "platform": wanted["trigger"], **data}
            self.hass.async_run_hass_job(core.HassJob(action), {"trigger": variables}, core.Context())

    async def event(self, type: str, data: dict) -> None:
        self.hass.bus.async_fire(type, data)

    async def answer(self, action: str, response: dict) -> None:
        self.answers[action] = response

    async def state(self, entity: str) -> dict | None:
        state = self.hass.states.get(entity)
        return state and {"state": state.state, "attributes": dict(state.attributes)}

    async def advance(self, seconds: float) -> None:
        await move_to(CLOCK.loop + seconds)

    async def until(self, moment: str) -> None:
        when = dt.datetime.fromisoformat(moment).replace(tzinfo=dt_util.DEFAULT_TIME_ZONE).timestamp()
        if when < CLOCK.wall - 1:
            raise Failure(f"{moment} is in the past; it is {dt_util.now():%Y-%m-%d %H:%M:%S}")
        await move_to(CLOCK.loop + when - CLOCK.wall)

    def called(self, domain: str, service: str, data: dict) -> dict | None:
        """Record an action, and give the states it obviously leads to."""
        self.calls.append({"action": f"{domain}.{service}", "data": data})
        ids = data.get("entity_id", [])
        for id in [ids] if isinstance(ids, str) else ids:
            state = self.hass.states.get(id)
            if state is None or domain not in (id.split(".")[0], "homeassistant"):
                continue
            new, attributes = state.state, {}
            if service in ("turn_on", "turn_off", "toggle"):
                on = service == "turn_on" or (service == "toggle" and state.state == "off")
                if id.split(".")[0] not in ("scene", "script", "climate"):
                    new = "on" if on else "off"
                if domain == "light" and on:
                    attributes = {k: v for k, v in data.items() if k in ("brightness", "color_temp_kelvin", "rgb_color", "hs_color", "effect")}
                    if "brightness_pct" in data:
                        attributes["brightness"] = round(data["brightness_pct"] * 255 / 100)
                        new = "on" if data["brightness_pct"] else "off"
            elif service == "set_hvac_mode":
                new = data["hvac_mode"]
            elif service == "set_temperature":
                attributes = {k: v for k, v in data.items() if k in ("temperature", "target_temp_high", "target_temp_low")}
                new = data.get("hvac_mode", new)
            elif service in ("lock", "unlock"):
                new = service + "ed"
            elif service in ("open_cover", "close_cover"):
                new = "open" if service == "open_cover" else "closed"
            elif service in ("select_option", "set_value") and ("option" in data or "value" in data):
                new = str(data.get("option", data.get("value")))
            self.hass.states.async_set(id, new, {**state.attributes, **attributes})
        return self.answers.get(f"{domain}.{service}")


HOUSE: House | None = None


async def _call(self, domain, service, service_data=None, blocking=False, context=None, target=None, return_response=False):
    data = {**(service_data or {}), **(target or {})}
    handler = self._services.get(domain.lower(), {}).get(service.lower())
    if handler and handler.schema:
        handler.schema(dict(data))  # Home Assistant's own check of the action's options
    response = HOUSE.called(domain, service, data)
    if domain == "automation" and handler:
        await _real_call(self, domain, service, data, blocking, context)
    if return_response and response is None:
        raise Failure(f"the automation uses the response of {domain}.{service}; give one with home.answer({f'{domain}.{service}'!r}, ...)")
    return response if return_response else None


_real_call = core.ServiceRegistry.async_call
core.ServiceRegistry.async_call = _call


async def _device_action(hass, config, variables, context):
    HOUSE.calls.append({"action": "device", "data": {k: v for k, v in config.items() if k not in ("alias", "enabled")}})


async def _as_is(hass, config):
    return config


async def main(replies) -> None:
    global HOUSE
    from homeassistant.components.device_automation import action as device_action

    device_action.async_call_action_from_config = _device_action
    device_action.async_validate_action_config = _as_is
    errors = Errors()
    logging.basicConfig(level=logging.CRITICAL)
    logging.getLogger("homeassistant").setLevel(logging.WARNING)
    logging.getLogger().addHandler(errors)
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: errors.found.append(str(context.get("exception") or context["message"])))
    for line in sys.stdin:
        request = json.loads(line)
        command, reply = request.pop("do"), {}
        errors.found.clear()
        try:
            if command == "begin":
                HOUSE = House()
            result = await getattr(HOUSE, command)(**request)
            if command != "end":
                await settle()
            reply["result"] = result
        except Exception as error:  # noqa: BLE001
            reply["failure"] = str(error) if isinstance(error, Failure) else repr(error)
        if command == "end":
            errors.found.clear()
        reply.update(errors=list(errors.found), calls=HOUSE.calls, now=dt_util.now().replace(tzinfo=None).isoformat())
        HOUSE.calls = []
        replies.write(json_dumps(reply) + "\n")
        replies.flush()


if __name__ == "__main__":
    # Replies have stdout to themselves; whatever else prints goes to stderr.
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    with asyncio.Runner(loop_factory=Loop) as runner:
        runner.run(main(channel))
        os._exit(0)
