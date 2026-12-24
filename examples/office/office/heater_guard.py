from datetime import time

from hassembly import Automation, Startup, actions as do, conditions as when, expressions as ex, triggers as on

from entities import HEATER, HEATER_POWER


class HeaterGuard(Automation):
    id = "office_heater_guard"
    filepath = "automations/office/heater_guard.yaml"
    alias = "Office heater guard"
    description = "Turns the heater off if it is still running at night."
    startup = Startup.ENABLED
    triggers = [on.time_pattern(minutes="/10")]
    conditions = [
        when.time(after=time(22), before=time(6)),
        (HEATER.state == "heat") | (HEATER_POWER.state.as_float(0) > 50),
    ]
    actions = [
        do.notify("notify", f"The heater is {HEATER.state} at {ex.now().strftime('%H:%M')}, so I am turning it off."),
        HEATER.set_hvac_mode("off"),
    ]
