from datetime import timedelta

from hassembly import Automation, actions as do, conditions as when, triggers as on

from entities import DESK_LAMP, MOTION


class DeskLamp(Automation):
    id = "office_desk_lamp"
    filepath = "automations/office/desk_lamp.yaml"
    alias = "Office desk lamp"
    description = "On when someone is there after sunset, off three minutes after they leave."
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
    mode = "restart"
