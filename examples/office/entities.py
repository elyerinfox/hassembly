"""Every entity the automations use, so that each id is written once."""

from hassembly import BinarySensor, Climate, Light, Sensor

DESK_LAMP = Light("desk_lamp")
HEATER = Climate("office_heater")
HEATER_POWER = Sensor("office_heater_power")
MOTION = BinarySensor("office_motion")
