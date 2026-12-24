"""Python expressions, the templates they become, and back."""

import random

import jinja2
import pytest

from hassembly import (
    Automation, Climate, Condition, Entity, ExpressionError, Light, Sensor, actions as do, cli, conditions as when,
    expressions as ex, triggers as on,
)
from hassembly.core import resolve
from hassembly.entities import Switch
from hassembly.importer import Translator
from hassembly.parity import compare, same_template

HEATER, POWER, LAMP = Climate("heater"), Sensor("power"), Light("lamp")


@pytest.mark.parametrize(("expression", "template"), [
    (HEATER.state == "heat", "states('climate.heater') == 'heat'"),
    (HEATER.state.not_in("off", "unknown"), "states('climate.heater') not in ['off', 'unknown']"),
    (HEATER.state.in_(["off"]), "states('climate.heater') in ['off']"),
    (HEATER.attr("modes").contains("heat"), "'heat' in state_attr('climate.heater', 'modes')"),
    (POWER.state.as_float(0) > 50, "states('sensor.power') | float(0) > 50"),
    (50 < POWER.state.as_float(0), "states('sensor.power') | float(0) > 50"),
    (~(HEATER.state == "off") & ex.is_state(LAMP, "on"), "not states('climate.heater') == 'off' and is_state('light.lamp', 'on')"),
    (ex.min(round(LAMP.attr("brightness").as_int(0) / 255 * 100) + 10, 100),
     "[(state_attr('light.lamp', 'brightness') | int(0) / 255 * 100) | round(0) + 10, 100] | min"),
    (ex.if_(ex.trigger.id == "a", 1, 2), "1 if trigger.id == 'a' else 2"),
    (ex.literal({"day": 1})[ex.var("level")], "{'day': 1}[level]"),
    (ex.trigger.to_state.attributes["friendly name"], "trigger.to_state.attributes['friendly name']"),
    (ex.var("x").is_("defined"), "x is defined"),
    (ex.call("range", 1, 5).filter("random"), "range(1, 5) | random"),
    (ex.states(ex.trigger.entity_id) == "it's", "states(trigger.entity_id) == \"it's\""),
    ("Hi " + ex.var("name"), "'Hi ' + name"),
])
def test_rendering(expression, template):
    assert str(expression) == resolve(expression) == f"{{{{ {template} }}}}"


def test_f_string():
    assert f"It is {HEATER.state} at {ex.now().strftime('%H:%M')}" == (
        "It is {{ states('climate.heater') }} at {{ now().strftime('%H:%M') }}")


# Each builds the same thing from plain numbers and from expressions.
MATH = [lambda a, b: a + b, lambda a, b: a - b, lambda a, b: a * b, lambda a, b: a / b, lambda a, b: a // b, lambda a, b: a % b,
        lambda a, b: -a, lambda a, b: abs(a) + b, lambda a, b: round(a) - b, lambda a, b: (a % 3) ** 2]
TESTS = [lambda a, b: a < b, lambda a, b: a >= b, lambda a, b: a == b, lambda a, b: a != b]


def _number(rng, depth, names):
    if depth == 0:
        return rng.choice([*names, (7, 7), (-3, -3)])
    (a, x), (b, y) = _number(rng, depth - 1, names), _number(rng, rng.randrange(depth), names)
    build = rng.choice(MATH)
    return build(a, b), build(x, y)


def _truth(rng, depth, names):
    if depth == 0:
        (a, x), (b, y) = _number(rng, 2, names), _number(rng, 1, names)
        test = rng.choice(TESTS)
        return test(a, b), test(x, y)
    (a, x), (b, y) = _truth(rng, depth - 1, names), _truth(rng, rng.randrange(depth), names)
    return rng.choice([lambda: (a and b, x & y), lambda: (a or b, x | y),
                       lambda: (not a, ~x if isinstance(x, ex.Expr) else not x)])()


def test_random_expressions_mean_the_same_in_home_assistant():
    """Parentheses, operator order and the importer: checked by calculating, not by looking."""
    rng, environment, checked = random.Random(1), jinja2.Environment(), 0
    # Home Assistant's own round gives a whole number for round(0).
    environment.filters["round"] = lambda value, digits=0: round(value, digits) if digits else round(value)
    for _ in range(3000):
        values = {"p": rng.randint(-9, 9), "q": rng.choice([0.5, 2.25, -1.75])}
        names = [(v, ex.var(k)) for k, v in values.items()]
        try:
            expected, expression = _truth(rng, rng.randrange(4), names) if rng.random() < 0.6 else _number(rng, 3, names)
        except (ZeroDivisionError, OverflowError):
            continue
        if not isinstance(expression, ex.Expr):
            continue  # nothing but constants
        text = str(expression)
        assert environment.compile_expression(expression.code)(**values) == expected, text
        code = Translator().value(text).flat()
        assert same_template(text, str(eval(code, {"ex": ex}))), code
        checked += code.startswith(('"', "'")) is False
    assert checked > 2000


@pytest.mark.parametrize(("mistake", "hint"), [
    (lambda: POWER.state > 50, "add .as_float"),
    (lambda: LAMP.state == True, 'compare with "on"'),  # noqa: E712
    (lambda: HEATER.state.in_("off", 1), "is text"),
    (lambda: POWER.state * 2, "add .as_float"),
    (lambda: ex.min(POWER.state, 5), "cannot mix"),
    (lambda: LAMP.state == "on" or LAMP.state == "off", "instead of and/or/not"),
    (lambda: not LAMP.state == "on", "instead of and/or/not"),
    (lambda: LAMP.state in ["on"], "instead of in"),
    (lambda: "on" in LAMP.state, "contains"),
    (lambda: 1 < POWER.state.as_int(0) < 9, "instead of a < x < b"),
    (lambda: min(POWER.state.as_int(0), 9), "ex.min"),
    (lambda: LAMP.state == "on" | HEATER.state, "need parentheses"),
    (lambda: LAMP.state | HEATER.state, "not true or false"),
    (lambda: when.any_of(LAMP.state), "not true or false"),
    (lambda: when.template(LAMP.state), "not true or false"),
    (lambda: int(POWER.state), "as_int"),
    (lambda: f"{POWER.state.as_float(0):.1f}", "round"),
    (lambda: ex.states("{{ trigger.entity_id }}"), "already a template"),
    (lambda: LAMP.state.as_flaot(0), "as_flaot"),
    (lambda: ex.var("x").as_flaot(0), "as_flaot"),
    (lambda: ex.now().huor, "huor"),
])
def test_mistakes_are_explained(mistake, hint):
    with pytest.raises((ExpressionError, AttributeError), match=hint.replace("(", "\\(").replace("/", "/")):
        mistake()


def test_an_expression_is_a_condition():
    off = LAMP.state == "off"
    template = {"condition": "template", "value_template": "{{ states('light.lamp') == 'off' }}"}
    sun = {"condition": "sun", "after": "sunset"}
    dark = when.sun(after="sunset")
    assert resolve([off & dark, dark | off, when.none_of(off)]) == [
        {"condition": "and", "conditions": [template, sun]}, {"condition": "or", "conditions": [sun, template]},
        {"condition": "not", "conditions": [template]}]
    assert isinstance(off & dark, Condition) and isinstance(off & off, ex.Expr)

    class Lamp(Automation):
        id = "lamp"
        filepath = "lamp.yaml"
        alias = "Lamp"
        triggers = [on.template(off, for_="00:01:00")]
        conditions = [off]
        actions = [do.if_(off, [LAMP.turn_on(brightness_pct=POWER.state.as_int(0))]), do.repeat(do.delay(1), while_=off), off]

    synthesized = Lamp().synth()
    assert synthesized.config["conditions"] == [template] and synthesized.config["actions"][2] == template
    assert synthesized.config["actions"][0]["if"] == [template]
    line = synthesized.source_of(("conditions", 0))
    assert line.file == __file__ and "off = LAMP" in open(__file__).read().splitlines()[line.line - 1]


def test_a_template_as_target():
    assert resolve(Entity.from_template(ex.trigger.entity_id)) == "{{ trigger.entity_id }}"


@pytest.mark.parametrize("line", ['conditions = [LAMP.state.as_flaot(0) > 1]', 'conditions = [LAMP.state > 1]'])
def test_mistakes_are_reported_at_the_users_line(line, tmp_path, capsys):
    (tmp_path / "app.py").write_text(
        f'from hassembly import App, Automation, Light\nLAMP = Light("a")\n\nclass A(Automation):\n    {line}\n')
    assert cli.main(["synth", "--app", str(tmp_path / "app.py"), "-o", str(tmp_path)]) == 2
    assert "app.py:5: " in capsys.readouterr().err


@pytest.mark.parametrize(("template", "code"), [
    ("{{states('light.a')=='on' and trigger.id!='x'}}\n", '(A.state == "on") & (ex.trigger.id != "x")'),
    ("{{ not (a > 1 or b) }}", '~((ex.var("a") > 1) | ex.var("b"))'),
    ("Is \"{{ states('light.a') }}\", {ok}\n{{ x }}!", """f"Is \\"{A.state}\\", {{ok}}\\n{ex.var('x')}!\""""),
    ("{{ x | round }}", 'ex.var("x").filter("round")'),
    ("{{ x[1:2] }}", '"{{ x[1:2] }}"'),
    ("{% if a %}b{% endif %}", '"{% if a %}b{% endif %}"'),
    ("{{ a < b < c }}", '"{{ a < b < c }}"'),
    ("{{ x in ('a', 'b') }}", """"{{ x in ('a', 'b') }}\""""),
    ("{{ broken", '"{{ broken"'),
    ("no template", '"no template"'),
])
def test_import(template, code):
    assert Translator().value(template).flat() == code


def test_import_falls_back_to_a_string_where_only_that_is_accepted():
    node = {"action": "switch.turn_on", "target": {"entity_id": "switch.a"}, "response_variable": "{{ x }}"}
    translator = Translator()
    assert translator.action(node).flat() == 'A.turn_on(response_variable="{{ x }}")' and not translator.raw
    assert Switch("a").turn_on(response_variable="{{ x }}")


@pytest.mark.parametrize(("a", "b", "same"), [
    ("{{ a|int }}\n", "{{ a | int }}", True), ("{{ (a) }}", "{{ a }}", True), ("x {{ a }}", "x  {{ a }}", False),
    ("{{ 1 }}", "{{ true }}", False), ("{{ 1 }}", "{{ 1.0 }}", False), ("{{ 'a  b' }}", "{{ 'a b' }}", False),
    ("{{ a + (b + c) }}", "{{ a + b + c }}", False), ("{{ a", "{{  a", False), ("a", "a ", False),
])
def test_only_spelling_is_ignored_when_comparing(a, b, same):
    assert (not list(compare({"x": a}, {"x": b}))) is same
