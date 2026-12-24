"""Python expressions that Home Assistant evaluates. Conventionally imported as `ex`.

`HEATER.state == "heat"` is not worked out in Python: it becomes the template
"{{ states('climate.heater') == 'heat' }}". Use one as a condition, as the value of an action
field, or inside an f-string: f"It is {HEATER.state}".
"""

from __future__ import annotations

import builtins
import datetime as dt
import math
from collections.abc import Callable, Mapping
from typing import Any

from pydantic_core import core_schema

from .core import Condition, Secret, Source, caller

# How tightly Jinja binds each construct; an operand that binds less tightly gets parentheses.
_IF, _OR, _AND, _NOT, _COMPARE, _ADD, _MULTIPLY, _UNARY, _FILTER, _ATOM = range(10)
_NUMBERS = (int, float)
_TEXT_ATTRIBUTES = {"state", "entity_id"}
_TEXT_METHODS = {"strftime", "isoformat", "lower", "upper", "title", "capitalize", "strip", "replace", "join"}


class ExpressionError(TypeError):
    """An expression that Home Assistant could not evaluate, or not the way it reads."""


class Expr:
    """A value only Home Assistant knows. `type` is its Python type, or None if that is not known here."""

    __slots__ = ("code", "level", "type", "source")
    __iter__ = None  # __getitem__ would otherwise make it endlessly iterable
    __hash__ = object.__hash__

    def __init__(self, code: str, type: type | None = None, level: int = _ATOM):
        self.code, self.type, self.level = code, type, level
        self.source: Source | None = caller()

    # -- rendering

    def __str__(self) -> str:
        return f"{{{{ {self.code} }}}}"

    __hass_value__ = __str__

    def __format__(self, spec: str) -> str:
        if spec:
            raise ExpressionError(f"Python cannot apply the format {spec!r} to a value only Home Assistant knows; "
                                  "use round(value, digits)")
        return str(self)

    def __repr__(self) -> str:
        return f"<expression {self.code}>"

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> core_schema.CoreSchema:
        return core_schema.is_instance_schema(cls)

    # -- what Python does not let us translate

    def __bool__(self) -> bool:
        raise ExpressionError(
            f"Python cannot decide {self.code!r}, only Home Assistant can. Use & | ~ instead of and/or/not, .in_(...) "
            "instead of in, ex.if_(...) instead of if, ex.min/ex.max instead of min/max, and (a < x) & (x < b) instead of a < x < b")

    def __contains__(self, item: Any) -> bool:
        raise ExpressionError("use value.contains(item) instead of: item in value")

    def __int__(self) -> int:
        raise ExpressionError("use value.as_int(default) instead of int(value)")

    def __float__(self) -> float:
        raise ExpressionError("use value.as_float(default) instead of float(value)")

    # -- logic

    def __and__(self, other: Any) -> Any:
        return self._logic(other, "and", _AND)

    def __or__(self, other: Any) -> Any:
        return self._logic(other, "or", _OR)

    def __rand__(self, other: Any) -> Any:
        return _logical(other)._logic(self, "and", _AND)

    def __ror__(self, other: Any) -> Any:
        return _logical(other)._logic(self, "or", _OR)

    def _logic(self, other: Any, word: str, level: int) -> Any:
        if isinstance(other, Condition):
            mine = as_condition(self)
            return mine & other if word == "and" else mine | other
        left, right = _logical(self), _logical(other)
        return Expr(f"{left._at(level)} {word} {right._at(level + 1)}", bool, level)

    def __invert__(self) -> Expr:
        return Expr(f"not {_logical(self)._at(_COMPARE)}", bool, _NOT)

    # -- comparison

    def __eq__(self, other: object) -> Expr:  # type: ignore[override]
        return self._compare("==", other)

    def __ne__(self, other: object) -> Expr:  # type: ignore[override]
        return self._compare("!=", other)

    def __lt__(self, other: Any) -> Expr:
        return self._compare("<", other)

    def __le__(self, other: Any) -> Expr:
        return self._compare("<=", other)

    def __gt__(self, other: Any) -> Expr:
        return self._compare(">", other)

    def __ge__(self, other: Any) -> Expr:
        return self._compare(">=", other)

    def in_(self, *values: Any) -> Expr:
        """`.in_("heat", "cool")`, or one list or expression to look in."""
        return self._member("in", values)

    def not_in(self, *values: Any) -> Expr:
        return self._member("not in", values)

    def contains(self, item: Any) -> Expr:
        return Expr(f"{literal(item)._at(_ADD)} in {self._at(_ADD)}", bool, _COMPARE)

    def is_(self, test: str, *args: Any) -> Expr:
        """A Jinja test: `.is_("defined")`, `.is_("none")`."""
        return Expr(f"{self._at(_FILTER)} is {_name(test)}{f'({_arguments(args, {})})' if args else ''}", bool, _COMPARE)

    def _member(self, word: str, values: tuple[Any, ...]) -> Expr:
        if not values:
            raise ExpressionError(f"{self.code} {word} nothing at all")
        options = values[0] if len(values) == 1 and isinstance(values[0], (list, tuple, Expr)) else list(values)
        if not isinstance(options, Expr):
            for option in options:
                _comparable(self, literal(option))
        return Expr(f"{self._at(_ADD)} {word} {literal(options)._at(_ADD)}", bool, _COMPARE)

    def _compare(self, sign: str, other: Any) -> Expr:
        other = literal(other)
        _comparable(self, other)
        return Expr(f"{self._at(_ADD)} {sign} {other._at(_ADD)}", bool, _COMPARE)

    # -- arithmetic

    def __add__(self, other: Any) -> Expr:
        return _math(self, "+", other, _ADD)

    def __radd__(self, other: Any) -> Expr:
        return _math(other, "+", self, _ADD)

    def __sub__(self, other: Any) -> Expr:
        return _math(self, "-", other, _ADD)

    def __rsub__(self, other: Any) -> Expr:
        return _math(other, "-", self, _ADD)

    def __mul__(self, other: Any) -> Expr:
        return _math(self, "*", other, _MULTIPLY)

    def __rmul__(self, other: Any) -> Expr:
        return _math(other, "*", self, _MULTIPLY)

    def __truediv__(self, other: Any) -> Expr:
        return _math(self, "/", other, _MULTIPLY)

    def __rtruediv__(self, other: Any) -> Expr:
        return _math(other, "/", self, _MULTIPLY)

    def __floordiv__(self, other: Any) -> Expr:
        return _math(self, "//", other, _MULTIPLY)

    def __rfloordiv__(self, other: Any) -> Expr:
        return _math(other, "//", self, _MULTIPLY)

    def __mod__(self, other: Any) -> Expr:
        return _math(self, "%", other, _MULTIPLY)

    def __rmod__(self, other: Any) -> Expr:
        return _math(other, "%", self, _MULTIPLY)

    def __pow__(self, other: Any) -> Expr:
        # Jinja reads a ** b ** c from the left, Python from the right: always parenthesize.
        power = _math(self, "**", other, _ATOM)
        return Expr(power.code, power.type, _UNARY)

    def __neg__(self) -> Expr:
        _numeric(self)
        return Expr(f"-{self._at(_ATOM)}", self.type, _UNARY)

    def __abs__(self) -> Expr:
        _numeric(self)
        return self._filter("abs", (), {}, self.type)

    def __round__(self, digits: int | None = None) -> Expr:
        _numeric(self)
        return self._filter("round", (digits or 0,), {}, float if digits else int)

    # -- conversion, filters, attributes

    def as_float(self, *default: Any) -> Expr:
        """As a number. `default` is used when it is not one, e.g. while unavailable."""
        return self._convert("float", default, float)

    def as_int(self, *default: Any) -> Expr:
        """As a whole number. `default` is used when it is not one, e.g. while unavailable."""
        return self._convert("int", default, int)

    def _convert(self, name: str, default: tuple[Any, ...], type: type) -> Expr:
        if len(default) > 1:
            raise ExpressionError(f"as_{name} takes one default")
        known = not default or isinstance(default[0], _NUMBERS)  # .as_float(None) may give None
        return self._filter(name, default, {}, type if known else None)

    def filter(self, name: str, *args: Any, **kwargs: Any) -> Expr:
        """Any Jinja filter: `.filter("length")`, `.filter("default", 0)`."""
        return self._filter(name, args, kwargs, None)

    def _filter(self, name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any], type: type | None) -> Expr:
        given = f"({_arguments(args, kwargs)})" if args or kwargs else ""
        return Expr(f"{self._at(_FILTER)} | {_name(name)}{given}", type, _FILTER)

    def __getattr__(self, name: str) -> Expr:
        if name.startswith(("_", "as_")) or (self.type and not hasattr(self.type, name)):
            what = {str: "text", int: "a number", float: "a number"}.get(self.type, getattr(self.type, "__name__", "it"))
            raise AttributeError(f"{self.code} is {what}, which has no {name!r}" if self.type else f"expressions have no {name!r}")
        return Expr(f"{self._at(_ATOM)}.{name}", str if name in _TEXT_ATTRIBUTES else None)

    def __getitem__(self, key: Any) -> Expr:
        if isinstance(key, slice):
            raise ExpressionError("slices are not supported; write this one as a template string")
        return Expr(f"{self._at(_ATOM)}[{literal(key).code}]")

    def __call__(self, *args: Any, **kwargs: Any) -> Expr:
        method = self.code.rpartition(".")[2]
        if self.type:
            raise ExpressionError(f"{self.code} is a value, not something to call")
        return Expr(f"{self._at(_ATOM)}({_arguments(args, kwargs)})", str if method in _TEXT_METHODS else None)

    def _at(self, level: int) -> str:
        return self.code if self.level >= level else f"({self.code})"


def _name(name: str) -> str:
    if not all(part.isidentifier() for part in name.split(".")):
        raise ExpressionError(f"{name!r} is not a name")
    return name


def _arguments(args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> str:
    return ", ".join([*(literal(a).code for a in args), *(f"{_name(k)}={literal(v).code}" for k, v in kwargs.items())])


def _is_number(value: Expr) -> bool:
    return value.type in _NUMBERS


def _comparable(left: Expr, right: Expr) -> None:
    for text, other in ((left, right), (right, left)):
        if text.type is str and (_is_number(other) or other.type is bool):
            hint = 'compare with "on" or "off"' if other.type is bool else "add .as_float(default)"
            raise ExpressionError(f"{text.code} is text in Home Assistant and never matches {other.code}; {hint}")


def _numeric(value: Expr) -> None:
    if value.type is str:
        raise ExpressionError(f"{value.code} is text in Home Assistant; add .as_float(default) to calculate with it")


def _math(left: Any, sign: str, right: Any, level: int) -> Expr:
    left, right = literal(left), literal(right)
    joins = sign == "+" and not (_is_number(left) or _is_number(right))
    if not joins:
        _numeric(left)
        _numeric(right)
    whole = left.type is right.type is int and sign != "/"
    kind = int if whole else float if _is_number(left) and _is_number(right) else str if left.type is right.type is str else None
    tighter = level if level == _ATOM else level + 1
    return Expr(f"{left._at(level)} {sign} {right._at(tighter)}", kind, level)


def _logical(value: Any) -> Expr:
    if isinstance(value, bool):
        return literal(value)
    if not isinstance(value, Expr):
        raise ExpressionError(f"cannot combine {value!r} with & or |; comparisons need parentheses: (a == 1) | (b == 2)")
    if value.type not in (None, bool):
        raise ExpressionError(f"{value.code} is not true or false; compare it with something, in parentheses: (a == 1) | (b == 2)")
    return value


def as_condition(value: Any) -> Any:
    """An expression as a template condition; anything else unchanged."""
    if not isinstance(value, Expr):
        return value
    condition = Condition({"condition": "template", "value_template": _logical(value)})
    condition._source = value.source
    return condition


# --- values and functions ---------------------------------------------------------------------

def literal(value: Any) -> Expr:
    """A plain value as an expression, e.g. `ex.literal({"day": 100, "night": 15})[ex.var("level")]`."""
    if isinstance(value, Expr):
        return value
    if value is None:
        return Expr("none")
    if isinstance(value, bool):
        return Expr("true" if value else "false", bool)
    if isinstance(value, _NUMBERS):
        if not math.isfinite(value):
            raise ExpressionError(f"{value} cannot be written in a template")
        return Expr(repr(value), type(value), _ATOM if value >= 0 else _UNARY)
    if isinstance(value, str):
        if "{{" in value or "{%" in value:
            raise ExpressionError(f"{value!r} is already a template and cannot go inside an expression")
        return Expr(repr(value), str)
    if isinstance(value, (list, tuple)):
        return Expr(f"[{', '.join(literal(v).code for v in value)}]", list)
    if isinstance(value, Mapping):
        return Expr(f"{{{', '.join(f'{literal(k).code}: {literal(v).code}' for k, v in value.items())}}}", dict)
    if isinstance(value, dt.timedelta):
        parts = {k: getattr(value, k) for k in ("days", "seconds", "microseconds") if getattr(value, k)}
        return Expr(f"timedelta({_arguments((), parts)})", dt.timedelta)
    if hasattr(value, "__hass_value__"):  # an entity, device or area stands for its id
        return literal(value.__hass_value__())
    raise ExpressionError(f"cannot use {type(value).__name__} in an expression: {value!r}")


def var(name: str) -> Expr:
    """A variable set by `variables` or `response_variable`."""
    return Expr(_name(name))


def call(function: str, *args: Any, **kwargs: Any) -> Expr:
    """Any Home Assistant template function that has no name of its own here."""
    return Expr(f"{_name(function)}({_arguments(args, kwargs)})")


def if_(condition: Any, then: Any, else_: Any) -> Expr:
    """`then` if `condition` holds, otherwise `else_`."""
    then, else_ = literal(then), literal(else_)
    kind = then.type if then.type is else_.type else None
    return Expr(f"{then._at(_ADD)} if {_logical(condition)._at(_OR)} else {else_._at(_OR)}", kind, _IF)


def _extreme(name: str, values: tuple[Any, ...]) -> Expr:
    options = [literal(v) for v in values]
    if len(options) < 2:
        raise ExpressionError(f"{name} needs at least two values; for one list use .filter({name!r})")
    if builtins.any(o.type is str for o in options) and builtins.any(_is_number(o) for o in options):
        raise ExpressionError(f"{name} cannot mix text and numbers; add .as_float(default)")
    kinds = {o.type for o in options}
    kind = kinds.pop() if len(kinds) == 1 else float if kinds == {int, float} else None
    return literal(options)._filter(name, (), {}, kind)


def min(*values: Any) -> Expr:
    """The smallest of two or more values."""
    return _extreme("min", values)


def max(*values: Any) -> Expr:
    """The largest of two or more values."""
    return _extreme("max", values)


def _function(name: str, type: type | None = None) -> Callable[..., Expr]:
    def function(*args: Any, **kwargs: Any) -> Expr:
        return Expr(f"{name}({_arguments(args, kwargs)})", type)

    function.__name__ = function.__qualname__ = name
    function.__doc__ = f"Home Assistant's template function `{name}`."
    return function


# Home Assistant's own functions; an entity may be given wherever they take an entity id.
states = _function("states", str)
state_attr = _function("state_attr")
is_state = _function("is_state", bool)
is_state_attr = _function("is_state_attr", bool)
has_value = _function("has_value", bool)
is_number = _function("is_number", bool)
now = _function("now", dt.datetime)
utcnow = _function("utcnow", dt.datetime)
today_at = _function("today_at", dt.datetime)
timedelta = _function("timedelta", dt.timedelta)
as_timestamp = _function("as_timestamp")
as_datetime = _function("as_datetime")
as_local = _function("as_local")
area_entities = _function("area_entities", list)
area_name = _function("area_name")
FUNCTIONS = frozenset({
    "states", "state_attr", "is_state", "is_state_attr", "has_value", "is_number", "now", "utcnow", "today_at",
    "timedelta", "as_timestamp", "as_datetime", "as_local", "area_entities", "area_name"})

# Variables Home Assistant provides.
trigger = var("trigger")
repeat = var("repeat")
this = var("this")
wait = var("wait")
VARIABLES = frozenset({"trigger", "repeat", "this", "wait"})

Template = str | Expr
"""Text for Home Assistant to render: a string, possibly with templates in it, or an expression."""
Span = dt.timedelta | Template | int | float | Mapping[str, Any] | Secret
"""How long: a `timedelta`. Also what Home Assistant itself takes, such as "00:03:00", seconds or an expression."""
