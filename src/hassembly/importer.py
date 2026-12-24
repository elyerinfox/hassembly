"""Reverse-engineer automations.yaml into Python.

Every generated expression is evaluated and compared with the YAML it came from.
Whatever the typed API cannot express exactly is emitted as `raw({...})`, so the
result is always faithful, just less pretty.
"""

from __future__ import annotations

import datetime as dt
import inspect
import io
import keyword
import re
import tokenize
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import jinja2

from . import actions, conditions, core, entities, expressions, triggers
from .core import Secret, resolve
from .parity import CLOCKS, GROUPS, SPANS, compare, is_template, normalize, parse, same_template, span, walk
from .pythonize import Pythonizer, Untranslatable
from .yamlio import Tagged

WIDTH = 110


# --- a tiny code model with a line-breaking printer -------------------------------------------

@dataclass
class Code:
    text: str

    def flat(self) -> str:
        return self.text

    def render(self, indent: int, used: int) -> str:
        return self.text


@dataclass
class Text(Code):
    """A string literal; long ones are split into adjacent literals."""

    def flat(self) -> str:
        return _quote(self.text)

    def render(self, indent: int, used: int) -> str:
        if used + len(self.flat()) <= WIDTH:
            return self.flat()
        room, pad = max(WIDTH - indent - 8, 40), " " * (indent + 4)
        lines, line = [], ""
        for word in re.findall(r"\s*\S+\s*?(?=\s|$)|\s+", self.text):
            if line and len(_quote(line + word)) > room:
                lines.append(line)
                line = ""
            line += word
        lines.append(line)
        # Break after the space rather than before it.
        for i in range(1, len(lines)):
            stripped = lines[i].lstrip(" ")
            lines[i - 1] += " " * (len(lines[i]) - len(stripped))
            lines[i] = stripped
        assert "".join(lines) == self.text
        return "(\n" + "".join(f"{pad}{_quote(p)}\n" for p in lines) + " " * indent + ")"


@dataclass
class Seq(Code):
    """Anything bracketed: a call, list or dict. `text` is the opening, e.g. "do.if_("."""

    items: list[tuple[str, Code]] = field(default_factory=list)
    close: str = ")"

    def flat(self) -> str:
        return self.text + ", ".join(p + c.flat() for p, c in self.items) + self.close

    def render(self, indent: int, used: int) -> str:
        flat = self.flat()
        if not self.items or used + len(flat) <= WIDTH:
            return flat
        pad = " " * (indent + 4)
        if len(self.items) == 1 and isinstance(self.items[0][1], Text) and not self.items[0][0]:
            # A lone long string needs no parentheses of its own.
            text = self.items[0][1].render(indent, WIDTH)
            return self.text + (text[1:-1] if text.startswith("(\n") else f"\n{pad}{text},\n{' ' * indent}") + self.close
        body = "".join(f"{pad}{p}{c.render(indent + 4, indent + 5 + len(p))},\n" for p, c in self.items)
        return f"{self.text}\n{body}{' ' * indent}{self.close}"


@dataclass
class Chain(Code):
    """`a | b | c`; a long one gets a line for each part."""

    parts: list[str]

    def render(self, indent: int, used: int) -> str:
        if used + len(self.text) <= WIDTH or len(self.parts) == 1:
            return self.text
        sign, pad = self.text[len(self.parts[0]):][:3], " " * (indent + 4)
        return "(\n" + pad + f"\n{pad}{sign[1:]}".join(self.parts) + "\n" + " " * indent + ")"


@dataclass
class Format(Code):
    """An f-string; a long one is split between words. `chunks` are pieces of its source that stay whole."""

    chunks: list[str]

    def render(self, indent: int, used: int) -> str:
        if used + len(self.text) <= WIDTH:
            return self.text
        room, pad = max(WIDTH - indent - 8, 40), " " * (indent + 4)
        lines = [""]
        for chunk in self.chunks:
            if lines[-1] and len(lines[-1] + chunk) + 3 > room:
                lines.append("")
            lines[-1] += chunk
        # `{{` is only a brace in an f-string, so every line that has one needs the prefix.
        return "(\n" + "".join(f'{pad}{"f" if "{" in p or "}" in p else ""}"{p}"\n' for p in lines) + " " * indent + ")"


def _readable(code: Code, pieces: list[str]) -> Code:
    if max(map(len, pieces)) > WIDTH:
        raise Untranslatable("a piece that cannot be split over lines is no easier to read than the template")
    return code


def _timedelta(length: dt.timedelta) -> Code:
    sign, length = (-1, -length) if length < dt.timedelta(0) else (1, length)
    minutes, seconds = divmod(length // dt.timedelta(seconds=1), 60)
    parts = {"hours": minutes // 60, "minutes": minutes % 60, "seconds": seconds}
    if length.microseconds:
        whole = length.microseconds % 1000 == 0
        parts["milliseconds" if whole else "microseconds"] = length.microseconds // (1000 if whole else 1)
    if not length:
        return Code("timedelta(0)")
    return call("timedelta", **{k: Code(str(sign * v)) for k, v in parts.items() if v})


def _escape(text: str) -> str:
    """`text` as it is written between double quotes in an f-string."""
    single = repr(text + '"')[1:-2]  # the added quote makes repr choose single quotes
    return single.replace("\\'", "'").replace('"', '\\"').replace("{", "{{").replace("}", "}}")


def _quote(value: str) -> str:
    out = repr(value)
    if out[0] == "'" and '"' not in value:
        out = '"' + out[1:-1].replace("\\'", "'") + '"'
    return out


def literal(value: Any) -> Code:
    if isinstance(value, Tagged):
        return Code(f"Tagged({value.tag!r}, {str(value)!r})")
    if isinstance(value, Secret):
        return Code(f"Secret({_quote(value.name)})")
    if isinstance(value, str):
        return Text(value)
    if isinstance(value, dict):
        return Seq("{", [(f"{literal(k).flat()}: ", literal(v)) for k, v in value.items()], "}")
    if isinstance(value, list):
        return Seq("[", [("", literal(v)) for v in value], "]")
    return Code(repr(value))


def call(name: str, *args: Code, **kwargs: Code) -> Seq:
    return Seq(f"{name}(", [*(("", a) for a in args), *((f"{k}=", v) for k, v in kwargs.items())])


def listing(items: list[Code]) -> Seq:
    return Seq("[", [("", i) for i in items], "]")


# --- names ------------------------------------------------------------------------------------

def slug(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "automation"
    return f"_{text}" if text[0].isdigit() or keyword.iskeyword(text) else text


class Names:
    """Assigns a Python constant to every entity and device it meets."""

    def __init__(self, device_names: Mapping[str, str]):
        self.device_names = device_names
        self.by_key: dict[tuple[str, str], str] = {}
        self.objects: dict[str, Any] = {}

    def _add(self, key: tuple[str, str], wanted: list[str], obj: Any) -> str:
        if key not in self.by_key:
            candidates = [*wanted, *(f"{wanted[-1]}_{n}" for n in range(2, 999))]
            name = next(n for n in candidates if n not in self.objects)
            self.by_key[key], self.objects[name] = name, obj
        return self.by_key[key]

    def entity(self, entity_id: str) -> str:
        domain, object_id = entity_id.split(".")
        cls = entities.DOMAIN_CLASSES.get(domain, entities.Entity)
        plain, full = (slug(t).upper() for t in (object_id, f"{object_id}_{domain}"))
        return self._add(("entity", entity_id), [plain, full], cls(entity_id))

    def device(self, device_id: str, zha: bool = False) -> str:
        label = self.device_names.get(device_id, "")
        name = slug(label).upper() if label else f"DEVICE_{device_id[:8].upper()}"
        cls = entities.ZhaRemote if zha else entities.Device
        return self._add(("device", device_id), [name, f"{name}_DEVICE"], cls(device_id, label))

    def module(self) -> str:
        lines = ['"""Every entity and device the automations use."""', ""]
        ordered = sorted(self.objects.items(), key=lambda kv: (type(kv[1]).__name__, kv[0]))
        classes = sorted({type(o).__name__ for o in self.objects.values()})
        lines += [_import("hassembly", classes), ""]
        previous = None
        for name, obj in ordered:
            if type(obj) is not previous:
                lines.append("")
                previous = type(obj)
            args = [obj.device_id, *([obj.name] if obj.name else [])] if isinstance(obj, entities.Device) else \
                [obj.entity_id.split(".")[1] if obj.domain else obj.entity_id]
            lines.append(f"{name} = {type(obj).__name__}({', '.join(map(_quote, args))})")
        return "\n".join(lines) + "\n"


def _import(module: str, names: list[str]) -> str:
    flat = f"from {module} import {', '.join(names)}"
    if len(flat) <= WIDTH:
        return flat
    return f"from {module} import (\n" + "".join(f"    {n},\n" for n in names) + ")"


# --- translation ------------------------------------------------------------------------------

class CannotExpress(Exception):
    """The typed API has no exact form; use raw()."""


def _kwargs(func: Callable) -> set[str]:
    return {p.name for p in inspect.signature(func).parameters.values() if p.kind is p.KEYWORD_ONLY}


def _py(key: str) -> str:
    return f"{key}_" if keyword.iskeyword(key) else key


class Translator:
    def __init__(self, device_names: Mapping[str, str] | None = None):
        self.names = Names(device_names or {})
        self.raw: list[str] = []  # what fell back, for the import report
        self._where = ""
        self._pythonize = True

    def _scope(self) -> dict[str, Any]:
        return {**vars(entities), **self.names.objects, "on": triggers, "when": conditions, "do": actions, "ex": expressions,
                "timedelta": dt.timedelta, "time": dt.time,
                "Secret": Secret, "Tagged": Tagged, "Automation": core.Automation, "Startup": core.Startup}

    def value(self, value: Any) -> Code:
        """Like `literal`, but with templates as expressions and f-strings where that gives exactly the same template."""
        if type(value) is str and self._pythonize and is_template(value):
            before = dict(self.names.by_key), dict(self.names.objects)
            try:
                code = self._template(value)
                if same_template(value, resolve(eval(code.flat(), self._scope()))):  # noqa: S307 - see _faithful
                    return code
            except (Untranslatable, jinja2.TemplateSyntaxError, TypeError, ValueError, AttributeError, SyntaxError, core.SynthError):
                pass
            self.names.by_key, self.names.objects = before
        if isinstance(value, dict):
            return Seq("{", [(f"{literal(k).flat()}: ", self.value(v)) for k, v in value.items()], "}")
        if isinstance(value, list):
            return listing([self.value(v) for v in value])
        return literal(value)

    def field(self, key: str, value: Any) -> Code:
        """The value of an option Home Assistant itself defines, where a span or time of day has a type of its own."""
        if not self._pythonize:
            return literal(value)
        if key in SPANS and (length := span(value)) is not None:
            return _timedelta(length)
        if key in CLOCKS:
            if isinstance(value, list):
                return listing([self.field(key, v) for v in value])
            if type(value) is str and re.fullmatch(r"([01]\d|2[0-3])(:[0-5]\d){2}", value):
                hour, *rest = map(int, value.split(":"))
                while rest and not rest[-1]:
                    rest.pop()
                return call("time", *(Code(str(n)) for n in (hour, *rest)))
        return self.value(value)

    def _template(self, text: str) -> Code:
        body = parse(text).body
        if len(body) != 1 or not isinstance(body[0], jinja2.nodes.Output):
            raise Untranslatable("statements")
        pieces = body[0].nodes
        if len(pieces) == 1:
            python = Pythonizer(self.names.entity, _quote)
            return _readable(Chain(python.code(pieces[0]), python.parts(pieces[0])), python.parts(pieces[0]))
        python, chunks = Pythonizer(self.names.entity, repr), []
        for piece in pieces:
            if isinstance(piece, jinja2.nodes.TemplateData):
                chunks += [_escape(word) for word in re.findall(r"\S+\s*|\s+", piece.data)]
            else:
                code = python.code(piece)
                if '"' in code or "\\" in code:  # not possible inside an f-string before Python 3.12
                    raise Untranslatable("quotes")
                chunks.append(f"{{{' ' if code.startswith('{') else ''}{code}}}")
        return _readable(Format(f'f"{"".join(chunks)}"', chunks), chunks)

    # Evaluate generated code against the live namespace and insist on equality.
    def _faithful(self, code: Code, original: Any) -> bool:
        try:
            value = resolve(eval(code.flat(), self._scope()))  # noqa: S307 - code we just generated, all data is repr()'d
        except (TypeError, ValueError, AttributeError, core.SynthError):
            return False
        return not list(compare(original, value))

    def _checked(self, module: str, node: Any, build: Callable[[dict], Code]) -> Code:
        if not isinstance(node, dict):
            raise CannotExpress(repr(node))
        fallbacks, pythonize = len(self.raw), self._pythonize
        for self._pythonize in (True, False) if pythonize else (False,):  # a field may only take a string
            del self.raw[fallbacks:]
            try:
                code = build(dict(node))
                if self._faithful(code, node):
                    return code
            except (CannotExpress, KeyError, TypeError, AttributeError):
                pass
            finally:
                self._pythonize = pythonize
        self.raw.append(f"{self._where}: {next(iter(node.items()), '')}")
        return call(f"{module}.raw", literal(node))

    def entity(self, value: Any) -> Code:
        if isinstance(value, str) and entities.ENTITY_ID.match(value):
            return Code(self.names.entity(value))
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            return listing([self.entity(v) for v in value])
        if isinstance(value, str) and "{" in value:
            return call("Entity.from_template", self.value(value))
        raise CannotExpress(value)

    def target(self, target: Any, cls: str = "") -> Code:
        """A target as an expression. With `cls`, one that has that entity class's methods."""
        if not isinstance(target, dict) or len(target) != 1:
            raise CannotExpress(target)
        [(kind, value)] = target.items()
        if kind == "entity_id":
            if isinstance(value, list) and value:
                members = [self.entity(v) for v in value]
                if not cls:
                    return listing(members)
                if not all(v.startswith(f"{getattr(entities, cls).domain}.") for v in value):
                    raise CannotExpress(value)
                return call(f"{cls}.group", *members)
            if "{" in value:
                return call(f"{cls or 'Entity'}.from_template", self.value(value))
            return self.entity(value)
        if kind == "device_id" and isinstance(value, str):
            device = Code(self.names.device(value))
            return call(f"{cls}.on_device", device) if cls else device
        if kind == "area_id" and isinstance(value, str):
            return call(f"{cls or 'Entity'}.in_area", literal(value))
        raise CannotExpress(target)

    # -- triggers

    def trigger(self, node: Any) -> Code:
        return self._checked("on", node, self._trigger)

    def _trigger(self, n: dict) -> Code:
        kind = n.pop("trigger")
        if "." in kind:
            return self._purpose("on", kind, n)
        if kind == "device":
            zha = n.get("domain") == "zha"
            device = Code(self.names.device(n.pop("device_id"), zha))
            press = re.fullmatch(r"remote_button_(short|double|long)_press", n.get("type", ""))
            if zha and press and "subtype" in n:
                del n["domain"], n["type"]
                return call(f"{device.text}.{press[1]}_press", literal(n.pop("subtype")), **self._rest(n))
            return call("on.device", device, **self._rest(n))
        lead = {"state": ["entity_id"], "numeric_state": ["entity_id"], "time": ["at"], "sun": ["event"],
                "template": ["value_template"], "webhook": ["webhook_id"], "homeassistant": ["event"],
                "event": ["event_type"], "mqtt": ["topic"], "zone": ["entity_id", "zone", "event"],
                "time_pattern": []}[kind]
        return call(f"on.{kind}", *self._lead(n, lead), **self._rest(n))

    def _lead(self, n: dict, keys: list[str]) -> list[Code]:
        return [self.entity(n.pop(k)) if k in ("entity_id", "zone") else self.field(k, n.pop(k)) for k in keys]

    def _rest(self, n: dict, *, data: bool = False) -> dict[str, Code]:
        """Keyword arguments. `data` if they are the fields of an action, whose names are not Home Assistant's own."""
        if not all(isinstance(k, str) and k.isidentifier() for k in n):
            raise CannotExpress(n)
        return {_py(k): literal(v) if k in ("alias", "id", "description") else self.value(v) if data else self.field(k, v)
                for k, v in n.items()}

    def _purpose(self, module: str, kind: str, n: dict) -> Code:
        target = self.target(n.pop("target"))
        options = n.pop("options", {})
        code = {_py(k): self.entity(v) if k == "zone" else self.field(k, v) for k, v in options.items()}
        return call(f"{module}.purpose", literal(kind), target, **code, **self._rest(n))

    # -- conditions

    def condition(self, node: Any) -> Code:
        if isinstance(node, dict) and set(node) == {"condition", "value_template"} and node["condition"] == "template":
            code = self.value(node["value_template"])
            if isinstance(code, Chain) and self._faithful(call("when.template", code), node):
                return code  # an expression is a condition by itself
        return self._checked("when", node, self._condition)

    def _condition(self, n: dict) -> Code:
        kind = n.pop("condition")
        if "." in kind:
            return self._purpose("when", kind, n)
        if kind in GROUPS:
            parts = [self.condition(c) for c in n.pop("conditions")]
            return call({"and": "when.all_of", "or": "when.any_of", "not": "when.none_of"}[kind], *parts, **self._rest(n))
        if kind == "trigger":
            return call("when.triggered_by", literal(n.pop("id")), **self._rest(n))
        if kind == "device":
            return call("when.device", Code(self.names.device(n.pop("device_id"))), **self._rest(n))
        lead = {"state": ["entity_id", "state"], "numeric_state": ["entity_id"], "time": [], "sun": [],
                "template": ["value_template"], "zone": ["entity_id", "zone"]}[kind]
        return call(f"when.{kind}", *self._lead(n, lead), **self._rest(n))

    # -- actions

    def action(self, node: Any) -> Code:
        if isinstance(node, dict) and "condition" in node:
            return self.condition(node)
        return self._checked("do", node, self._action)

    def steps(self, value: Any) -> Code:
        if not isinstance(value, list):
            raise CannotExpress(value)
        return listing([self.action(a) for a in value])

    def _conditions(self, value: Any) -> Code:
        if not isinstance(value, list):
            raise CannotExpress(value)
        items = [self.condition(c) for c in value]
        return items[0] if len(items) == 1 else listing(items)

    def _action(self, n: dict) -> Code:
        if "action" in n:
            return self._perform(n)
        if "choose" in n:
            cases = []
            for case in n.pop("choose"):
                case = dict(case)
                when, then = self._conditions(case.pop("conditions")), self.steps(case.pop("sequence"))
                cases.append(call("do.case", when, then, **self._rest(case)))
            default = {"default": self.steps(n.pop("default"))} if "default" in n else {}
            return call("do.choose", *cases, **default, **self._rest(n))
        if "if" in n:
            branches = [self._conditions(n.pop("if")), self.steps(n.pop("then"))]
            if "else" in n:
                branches.append(self.steps(n.pop("else")))
            return call("do.if_", *branches, **self._rest(n))
        for kind in ("parallel", "sequence"):
            if kind in n:
                return call(f"do.{kind}", *(self.action(a) for a in n.pop(kind)), **self._rest(n))
        if "repeat" in n:
            loop = dict(n.pop("repeat"))
            steps = [self.action(a) for a in loop.pop("sequence")]
            how = {_py(k): self._conditions(v) if k in ("while", "until") else self.value(v) for k, v in loop.items()}
            return call("do.repeat", *steps, **how, **self._rest(n))
        if "delay" in n:
            value = n.pop("delay")
            if isinstance(value, dict):
                return call("do.delay", **self._rest(value), **self._rest(n))
            return call("do.delay", self.field("delay", value), **self._rest(n))
        if "wait_for_trigger" in n:
            waits = n.pop("wait_for_trigger")
            return call("do.wait_for_trigger", *(self.trigger(t) for t in waits), **self._rest(n))
        for kind in ("wait_template", "stop", "event"):
            if kind in n:
                return call(f"do.{kind}", self.value(n.pop(kind)), **self._rest(n))
        if set(n) == {"variables"}:
            return call("do.variables", **self._rest(n["variables"], data=True))
        if "device_id" in n and "type" in n:
            return call("do.device", Code(self.names.device(n.pop("device_id"))), **self._rest(n))
        raise CannotExpress(n)

    def _perform(self, n: dict) -> Code:
        name = n.pop("action")
        domain, _, service = name.partition(".")
        data, options = n.get("data"), {k: v for k, v in n.items() if k not in ("target", "data")}
        cls = entities.DOMAIN_CLASSES.get(domain)
        method = {"set_volume": "set_volume"}.get(service, service)
        if cls and "target" in n and callable(getattr(cls, method, None)) and method not in vars(entities.Entity):
            func = getattr(cls, method)
            try:
                receiver = self.target(n["target"], cls.__name__)
                required = [p.name for p in inspect.signature(func).parameters.values()
                            if p.kind is p.POSITIONAL_OR_KEYWORD and p.name != "self"]
                known = {*required, *_kwargs(func)}
                named = {k: v for k, v in (data or {}).items() if k in known}
                extra = {k: v for k, v in (data or {}).items() if k not in known}
                args = [self.value(named.pop(k)) for k in required if k in named]
                rest = self._rest(named, data=True)
                if extra or data == {}:
                    rest["data"] = self.value(extra)
                code = call(f"{receiver.flat()}.{method}", *args, **rest, **self._rest(options))
                if self._faithful(code, {"action": name, **n}):
                    if len(receiver.flat()) > 70:
                        raise CannotExpress  # a long target reads better as target=[...]
                    return code
            except CannotExpress:
                pass
        if domain == "notify" and "target" not in n and isinstance(data, dict) and "message" in data:
            data = dict(data)
            code = call("do.notify", literal(service), self.value(data.pop("message")), **self._rest(data, data=True), **self._rest(options))
            if self._faithful(code, {"action": name, **n}):
                return code
        rest = self._rest(options)
        if "target" in n:
            rest["target"] = self.target(n["target"])
        if "data" in n:
            rest["data"] = self.value(data)
        return call("do.action", literal(name), **{k: rest[k] for k in sorted(rest, key=lambda k: k not in ("target", "data"))})

    # -- whole automations

    def automation(self, config: dict[str, Any]) -> Code:
        """An `Automation(...)` or `RawAutomation(...)` call; `_module` prints it as a class."""
        normal, _ = normalize(config)
        n = dict(normal)
        id = n.pop("id")
        self._where = str(id)
        head: dict[str, Code] = {}
        try:
            if not isinstance(id, str) or "use_blueprint" in n:
                raise CannotExpress(id)
            head["alias"] = literal(n.pop("alias"))
            if "description" in n:
                head["description"] = literal(n.pop("description"))
            for key, one in (("triggers", self.trigger), ("conditions", self.condition), ("actions", self.action)):
                if key in n:
                    value = n.pop(key)
                    if not isinstance(value, list):
                        raise CannotExpress(value)
                    head[key] = listing([one(v) for v in value])
            startup = {}
            if isinstance(n.get("initial_state"), bool):
                startup["startup"] = Code(f"Startup.{core.Startup(n.pop('initial_state')).name}")
            if unknown := set(n) - set(core.Automation.model_fields):
                raise CannotExpress(unknown)
            code = call("Automation", id=literal(id), **head, **self._rest(n), **startup)
            if self._automation_faithful(code, normal):
                return code
        except (CannotExpress, KeyError):
            pass
        self.raw.append(f"{id}: whole automation")
        body = {k: v for k, v in normal.items() if k != "id"}
        return call("RawAutomation", id=literal(str(id)), config=literal(body))

    def _automation_faithful(self, code: Code, normal: dict) -> bool:
        try:
            built = eval(code.flat()[:-1] + ', filepath="check.yaml")', self._scope()).synth().config  # noqa: S307 - as above
        except (TypeError, ValueError, core.SynthError):
            return False
        return not list(compare(normal, built))


def file_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:80].rstrip("_")


def _module(alias: str, code: Seq, filepath: str, names: Names, package: str) -> str:
    """The Python file for one automation."""
    # Look for names in code only, never inside string literals.
    words = _identifiers(code.flat())
    base = code.text.removesuffix("(")
    # A digit cannot start a class name, and the class may not hide a name its own body uses.
    cls = "".join(p.capitalize() for p in slug(alias).split("_") if p)
    cls = f"Automation{cls}" if cls[0].isdigit() else cls
    if cls in words or cls in names.objects or hasattr(core, cls) or hasattr(entities, cls) or keyword.iskeyword(cls):
        cls = f"{cls}Automation"
    core_names = sorted(words & ({"Automation", "RawAutomation", "Secret", "Startup", "Entity", "Tagged"}
                                 | {c.__name__ for c in entities.DOMAIN_CLASSES.values()}))
    modules = [f"{m} as {a}" for m, a in (("actions", "do"), ("conditions", "when"), ("expressions", "ex"), ("triggers", "on")) if a in words]
    datetimes = [n for n in ("time", "timedelta") if _calls(code.flat(), n)]
    lines = [_import("datetime", datetimes), ""] if datetimes else []
    lines.append(_import("hassembly", core_names + modules))
    if constants := sorted(words & set(names.objects)):
        lines += ["", _import(f"{package}.entities", constants)]
    items = [code.items[0], ("filepath=", literal(filepath)), *code.items[1:]]
    lines += ["", "", f"class {cls}({base}):"]
    for name, value in items:
        head = f"{name.removesuffix('=')} = "
        lines.append(f"    {head}{value.render(4, 4 + len(head))}")
    return "\n".join(lines) + "\n"


def _tokens(code: str) -> list[tokenize.TokenInfo]:
    return list(tokenize.generate_tokens(io.StringIO(code).readline))


def _identifiers(code: str) -> set[str]:
    return {t.string for t in _tokens(code) if t.type == tokenize.NAME}


def _calls(code: str, name: str) -> bool:
    """Whether `name(` is called, as opposed to `on.name(` or `name=`."""
    words = ["", *(t.string for t in _tokens(code))]
    return any(b == name and c == "(" and a != "." for a, b, c in zip(words, words[1:], words[2:], strict=False))


@dataclass
class Generated:
    files: dict[str, str]
    raw: list[str]


def generate(
    configs: list[dict[str, Any]],
    *,
    package: str = "home",
    groups: Mapping[str, list[str]] | None = None,
    device_names: Mapping[str, str] | None = None,
    directory: str = "automations",
) -> Generated:
    """Python source for `configs`: app.py plus a package with the entities and one file per automation.

    `groups` maps a folder name to the automation ids that go in it, both in the package and under `directory`.
    """
    seen: set[str] = set()
    for config in configs:
        if "id" not in config:
            raise ValueError(f"automation {config.get('alias', '?')!r} has no id; Home Assistant's UI needs one, add it first")
        if (key := str(config["id"])) in seen:
            raise ValueError(f"duplicate automation id {key!r}")
        seen.add(key)
    module_of = {id: slug(m) for m, ids in (groups or {}).items() for id in ids}
    if unknown := set(module_of) - seen:
        raise ValueError(f"groups name unknown automations: {', '.join(sorted(unknown))}")
    if "entities" in module_of.values():
        raise ValueError("a group cannot be called 'entities'")
    translator = Translator(device_names)
    # Register ZHA remotes first, so a device is typed the same wherever it is first used.
    for config in configs:
        for kind, _, node in walk(config):
            if kind == "trigger" and node.get("domain") == "zha" and "device_id" in node:
                translator.names.device(node["device_id"], zha=True)
    coded: list[tuple[str, str, Seq, str]] = []
    taken = {"entities", "secrets"}
    for config in configs:
        code = translator.automation(config)
        id, group = str(config["id"]), module_of.get(str(config["id"]), "")
        folder = f"{group}/" if group else ""
        alias = str(config.get("alias") or id)
        name = file_slug(alias) or file_slug(id) or "automation"
        unique, n = name, 2
        while f"{folder}{unique}" in taken or unique == "secrets":
            unique, n = f"{name}_{n}", n + 1
        taken.add(f"{folder}{unique}")
        coded.append((f"{folder}{slug(unique)}", alias, code, f"{directory}/{folder}{unique}.yaml"))
    files = {f"{package}/__init__.py": "", f"{package}/entities.py": translator.names.module()}
    files |= {f"{package}/{g}/__init__.py": "" for g in module_of.values()}
    for path, alias, code, filepath in coded:
        files[f"{package}/{path}.py"] = _module(alias, code, filepath, translator.names, package)
    files["app.py"] = f'from hassembly import App\n\nApp().discover("{package}")\n'
    return Generated(files, translator.raw)
