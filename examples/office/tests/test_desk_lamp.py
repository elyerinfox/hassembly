from datetime import time, timedelta

from entities import DESK_LAMP, MOTION
from office.desk_lamp import DeskLamp


def test_on_after_sunset(home):
    home.load(DeskLamp)
    home.at(time(21))
    home.set(MOTION, "on")
    assert home.calls == [DESK_LAMP.turn_on(brightness_pct=60)]


def test_stays_off_by_day(home):
    home.load(DeskLamp)
    home.set(MOTION, "on")
    assert home.calls == []


def test_off_only_after_three_minutes(home):
    home.set(MOTION, "on")
    home.load(DeskLamp)
    home.set(MOTION, "off")
    home.advance(timedelta(minutes=2, seconds=59))
    assert home.calls == []
    home.advance(timedelta(seconds=1))
    assert home.calls == [DESK_LAMP.turn_off(transition=2)]
