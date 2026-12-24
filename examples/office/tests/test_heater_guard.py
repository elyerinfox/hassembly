from datetime import time

import pytest

from entities import HEATER, HEATER_POWER
from office.heater_guard import HeaterGuard


@pytest.mark.parametrize(("mode", "watts"), [("heat", 0), ("unavailable", 900)])
def test_turns_off_at_night(home, mode, watts):
    home.set(HEATER, mode)
    home.set(HEATER_POWER, watts)
    home.load(HeaterGuard)
    home.at(time(22))
    message, off = home.calls
    assert off == HEATER.set_hvac_mode("off")
    assert message.data["message"] == f"The heater is {mode} at 22:00, so I am turning it off."


def test_leaves_it_alone_by_day_and_when_off(home):
    home.set(HEATER, "heat")
    home.set(HEATER_POWER, 0)
    home.load(HeaterGuard)
    home.at(time(21, 55))
    assert home.calls == []
    home.set(HEATER, "off")
    home.at(time(5))
    assert home.calls == []
