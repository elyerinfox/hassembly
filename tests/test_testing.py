"""Testing automations: what is untested, and the engine that runs the tests."""

import re
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

from hassembly import Automation, Climate, InputBoolean, Light, MediaPlayer, Weather, ZhaRemote, actions as do, cli, container
from hassembly import conditions as when, expressions as ex, triggers as on
from hassembly.testing import AutomationError, Call, Engine, Home, untested

DOMAINS = re.findall(r'"(\w+)"', re.search(r"DOMAINS = \{(.*?)\}", (Path(cli.__file__).parent / "engine.py").read_text(), re.S)[1])
LAMP, FAN, REMOTE = Light("lamp"), InputBoolean("fan"), ZhaRemote("0" * 32, "Remote")
OFFICE = Path(__file__).parents[1] / "examples/office/app.py"


def make(**parts):
    return Automation(**{"id": "a", "filepath": "a.yaml", "alias": "A", "triggers": [on.state(FAN, to="on")], "actions": [LAMP.turn_on()], **parts})


def codes(reached, **parts):
    return [(f.code, f.path) for f in untested([make(**parts).synth()], {"a": set(reached)})]


def test_an_automation_must_act_in_a_test():
    assert codes([]) == [("untested", ())]
    assert codes(["trigger/0", "condition/0"]) == [("untested", ())]
    assert codes(["trigger/0", "action/0"]) == []
    assert codes([], suppress={"untested": "nothing to see"}) == []


def test_what_the_tests_do_not_touch():
    nested = do.if_(FAN.state == "on", [LAMP.turn_on()], [LAMP.turn_off()])
    choose = do.choose(do.case(when.triggered_by("x"), [nested]), do.case(when.triggered_by("y"), [LAMP.toggle()]), default=[do.delay(seconds=1)])
    parts = {"triggers": [on.state(FAN, to="on", id="x"), on.state(FAN, to="off", id="y"), on.state(FAN, to="z", enabled=False)],
             "actions": [do.parallel(do.sequence(choose), LAMP.turn_on())]}
    inside = "action/0/parallel/0/sequence/0"
    at = ("actions", 0, "parallel", 0, "sequence", 0)
    assert codes(["trigger/0", "action/0", inside], **parts) == [("untested", ())]  # it ran, but no option applied
    found = dict.fromkeys(p for c, p in codes(["trigger/0", "action/0", f"{inside}=0", f"{inside}/choose/0/sequence/0=then",
                                                f"{inside}/choose/0/sequence/0/then/0"], **parts))
    assert list(found) == [("triggers", 1), (*at, "choose", 0, "sequence", 0, "else"), (*at, "choose", 1), (*at, "default")]


def test_calls_equal_the_actions_you_would_write():
    call = Call("light.turn_on", {"entity_id": ["light.lamp"], "brightness_pct": 60.0})
    assert call == LAMP.turn_on(brightness_pct=60) and call != LAMP.turn_on(brightness_pct=61) and call != LAMP.turn_off()
    assert repr(call) == "light.turn_on(entity_id=['light.lamp'], brightness_pct=60.0)"
    with pytest.raises(TypeError, match="only actions that call something"):
        assert call == do.delay(seconds=1)


def test_command_without_tests_needs_no_engine(tmp_path, capsys):
    (tmp_path / "app.py").write_text("from hassembly import App, RawAutomation\n"
                                     "App().add(RawAutomation(id='1', filepath='a.yaml', config={'alias': 'A', 'triggers': [], 'actions': []}))\n")
    app = ["test", "--app", str(tmp_path / "app.py")]
    assert cli.main(app) == 1
    assert "app.py:2: error [untested] no passing test makes it act" in capsys.readouterr().out
    assert cli.main([*app, "--warn", "untested"]) == 0
    assert cli.main([*app, "--warn", "untested", "--strict"]) == 1
    assert cli.main([*app, "--tests", str(tmp_path / "nowhere")]) == 2


@pytest.fixture(scope="module")
def engine():
    engine = Engine(["docker", "run", "-i", "--rm", "--network", "none", "--entrypoint", "python3", f"{container.IMAGE}:{container.VERSION}"])
    yield engine
    engine.close()


@pytest.fixture
def home(engine):
    home = Home(engine)
    yield home
    if home._now:
        engine.ask("end")


@pytest.mark.hass
class TestEngine:
    def test_time(self, home):
        home.load(make(triggers=[on.time(time(5)), on.time_pattern(minutes="/30", id="half")], conditions=[when.time(after=time(4, 45), before=time(5, 15))],
                       actions=[do.delay(minutes=2), do.notify("x", f"{ex.now().strftime('%a %H:%M:%S')}")], mode="parallel"))
        for hour in range(13, 24):  # many small steps end up at the same minute as one large one
            home.at(time(hour))
        home.at(time(5))
        assert home.calls == [] and home.now.replace(microsecond=0) == datetime(2026, 1, 6, 5)
        home.advance(timedelta(minutes=2))
        assert [c.data["message"] for c in home.calls] == ["Tue 05:02:00"] * 2
        with pytest.raises(AutomationError, match="in the past"):
            home.at(datetime(2026, 1, 1))

    def test_states_follow_actions(self, home):
        heater = Climate("h")
        home.set(LAMP, "off")
        home.load(make(actions=[LAMP.turn_on(brightness_pct=50), do.if_(LAMP.state == "on", [heater.set_hvac_mode("heat")]), heater.set_temperature(20)]))
        home.set(FAN, "on")
        assert (home.state(LAMP), home.attr(LAMP, "brightness"), home.state(heater), home.attr(heater, "temperature")) == ("on", 128, "heat", 20)

    def test_triggers_from_outside(self, home):
        hook = on.webhook("door", id="hook")
        home.load(make(triggers=[REMOTE.short_press("on", id="press"), hook, on.event("doorbell", event_data={"button": 1})],
                       actions=[do.notify("x", f"{ex.trigger.id} {ex.trigger.json.open}")]))
        home.fire(REMOTE.short_press("on"), json={"open": 1})
        home.fire(hook, json={"open": 2})
        home.event("doorbell", button=2)
        assert [c.data["message"] for c in home.calls] == ["press 1", "hook 2"]
        with pytest.raises(AutomationError, match="no loaded automation has the trigger"):
            home.fire(REMOTE.long_press("on"))

    def test_starting(self, home):
        home.load(make(triggers=[on.homeassistant("start")]), starting=True)
        assert home.calls == [LAMP.turn_on()]

    def test_mistakes_surface(self, home):
        home.load(make(actions=[RAW]))
        with pytest.raises(AutomationError, match="brightness"):
            home.set(FAN, "on")

    def test_rejected(self, home):
        with pytest.raises(AutomationError, match="A"):
            home.load(make(triggers=[on.raw({"trigger": "state", "entity_id": "light.lamp", "for": "nonsense"})]))

    def test_answers(self, home):
        action = do.action("weather.get_forecasts", target=Weather("w"), data={"type": "daily"}, response_variable="reply")
        automation = make(actions=[action, do.notify("x", "{{ reply.high }}")])
        home.load(automation)
        with pytest.raises(AutomationError, match="home.answer"):
            home.set(FAN, "on")
        home.answer("weather.get_forecasts", {"high": 7})
        home.set(FAN, "off")
        home.set(FAN, "on")
        assert home.calls[-1].data["message"] in (7, "7")

    def test_endless_loop_is_reported(self, home):
        home.load(make(triggers=[on.state(LAMP)], actions=[LAMP.toggle()], mode="queued", max=10))
        with pytest.raises(AutomationError, match="endless loop"):
            home.set(LAMP, "on")

    def test_every_domain_loads(self, home):
        tv = MediaPlayer("tv")
        home.load(make(triggers=[on.state(tv, to="playing")], variables={"all": " ".join(f"{d}.x" for d in DOMAINS)}, actions=[tv.turn_off()]))
        home.set(tv, "playing")
        assert home.calls == [tv.turn_off()] and home.state(tv) == "off"

    def test_place_and_time_can_be_changed(self, home):
        home.start, home.time_zone, home.latitude, home.longitude = datetime(2026, 7, 1, 12), "America/New_York", 40.7, -74.0
        home.load(make(triggers=[on.sun("sunset")]))
        home.at(time(20))
        assert home.calls == []
        home.at(time(21))
        assert home.calls == [LAMP.turn_on()]


RAW = do.action("light.turn_on", target=LAMP, data={"brightness": "very"})


@pytest.mark.hass
def test_example_command(capsys, tmp_path):
    assert cli.main(["test", "--strict", "--app", str(OFFICE)]) == 0
    assert "2 automations checked for tests: 0 errors, 0 warnings" in capsys.readouterr().out
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("from office.desk_lamp import DeskLamp\nfrom entities import MOTION\nfrom datetime import time\n"
                                     "def test_fails(home):\n    home.load(DeskLamp)\n    home.at(time(21))\n    home.set(MOTION, 'on')\n    assert not home.calls\n"
                                     "def test_passes(home):\n    home.load(DeskLamp)\n    home.set(MOTION, 'on')\n")
    args = ["test", "--app", str(OFFICE), "--tests", str(tests)]
    assert cli.main(args) == 1  # what only a failing test did does not count
    assert len(re.findall(r"error \[untested\]", capsys.readouterr().out)) == 2
    assert cli.main([*args, "-k", "passes"]) == 0
    (tests / "test_b.py").write_text("import nothing_like_this\n")
    assert cli.main(args) == 1
