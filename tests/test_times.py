"""Spans are timedeltas and times of day are times, in both directions."""

from datetime import time, timedelta

import pytest
from pydantic import ValidationError

from hassembly import InputDatetime, Light, actions as do, conditions as when, expressions as ex, triggers as on
from hassembly.core import resolve
from hassembly.importer import Translator, generate
from hassembly.parity import compare, compare_files

LAMP = Light("a")


@pytest.mark.parametrize(("length", "text"), [
    (timedelta(minutes=3), "00:03:00"), (timedelta(0), "00:00:00"), (timedelta(days=1, hours=2), "26:00:00"),
    (timedelta(minutes=-30), "-00:30:00"), (timedelta(milliseconds=200), "00:00:00.2"),
    (timedelta(milliseconds=-1500), "-00:00:01.5"), (timedelta(microseconds=50), "00:00:00.00005"),
])
def test_spans(length, text):
    assert resolve(on.state(LAMP, for_=length))["for"] == text
    code = Translator().trigger({"trigger": "state", "entity_id": "light.a", "for": text}).flat()
    assert "timedelta(" in code
    assert resolve(eval(code, {"on": on, "A": LAMP, "timedelta": timedelta}))["for"] == text


def test_times_of_day():
    assert resolve(on.time([time(7), InputDatetime("wake")])) == {"trigger": "time", "at": ["07:00:00", "input_datetime.wake"]}
    assert resolve(when.time(after=time(22, 30), before=time(5))) == {
        "condition": "time", "after": "22:30:00", "before": "05:00:00"}
    assert resolve(on.state(LAMP, for_=ex.var("wait_for").as_int(5)))["for"] == "{{ wait_for | int(5) }}"


@pytest.mark.parametrize("mistake", [
    lambda: on.state(LAMP, for_=time(0, 3)), lambda: when.state(LAMP, "on", for_=time(0, 3)), lambda: do.delay(time(0, 3)),
    lambda: on.time(timedelta(hours=7)), lambda: when.time(after=timedelta(hours=7)), lambda: on.sun("sunset", offset=time(1)),
])
def test_a_span_is_not_a_time_of_day(mistake):
    with pytest.raises(ValidationError):
        mistake()


@pytest.mark.parametrize(("node", "code"), [
    ({"trigger": "time", "at": "15:35:00"}, "on.time(time(15, 35))"),
    ({"trigger": "time", "at": ["00:00:00", "07:00:05", "sensor.x"]}, 'on.time([time(0), time(7, 0, 5), "sensor.x"])'),
    ({"trigger": "time", "at": "7:00"}, 'on.time("7:00")'),
    ({"trigger": "time", "at": "25:00:00"}, 'on.time("25:00:00")'),
    ({"trigger": "sun", "event": "sunset", "offset": "-01:30:00"}, 'on.sun("sunset", offset=timedelta(hours=-1, minutes=-30))'),
    ({"trigger": "state", "entity_id": "light.a", "for": "00:00:00"}, "on.state(A, for_=timedelta(0))"),
    ({"trigger": "state", "entity_id": "light.a", "for": {"hours": 0, "minutes": 20, "seconds": 0}},
     "on.state(A, for_=timedelta(minutes=20))"),
])
def test_import(node, code):
    assert Translator().trigger(node).flat() == code


def test_the_data_of_an_action_is_left_alone():
    node = {"action": "notify.phone", "data": {"message": "x", "timeout": "00:00:05", "after": "10:00:00", "for": {"minutes": 1}}}
    code = Translator().action(node).flat()
    assert "timedelta(" not in code and "time(" not in code and '"00:00:05"' in code
    assert list(compare({"data": {"for": {"minutes": 1}}}, {"data": {"for": "00:01:00"}}))


def test_only_equal_spans_are_equal():
    assert not list(compare({"for": {"minutes": 3}}, {"for": "00:03:00"}))
    assert list(compare({"for": {"minutes": 3}}, {"for": "00:03:01"}))
    assert list(compare({"for": "00:03"}, {"for": "00:03:00"}))  # hours and minutes, easily misread: report it
    assert list(compare({"x": {"minutes": 3}}, {"x": "00:03:00"}))
    a, b = ([{"id": "1", "triggers": [{"trigger": "state", "for": f}]}] for f in ({"minutes": 3}, "00:03:00"))
    assert compare_files(a, b).renamed == {"template or span": 1}


def test_imports_only_what_is_used():
    def code(trigger):
        return generate([{"id": "1", "alias": "x", "triggers": [trigger], "actions": []}]).files["home/x.py"]

    assert code({"trigger": "time", "at": "07:00:00"}).startswith("from datetime import time\n\nfrom hassembly")
    assert "datetime" not in code({"trigger": "time", "at": "sensor.x"})
