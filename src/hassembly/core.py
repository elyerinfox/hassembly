"""App and Automation, and the pieces an automation is made of."""

from __future__ import annotations

import datetime as dt
import enum
import importlib
import pkgutil
import sys
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any, ClassVar, Literal, Protocol, Self

import pydantic
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, validate_call
from pydantic.dataclasses import dataclass
from pydantic_core import core_schema

INTERNAL = (str(Path(__file__).parent), str(Path(pydantic.__file__).parent))
# Strict: a value of the wrong type is an error, never silently converted into something else.
checked = validate_call(config=ConfigDict(strict=True))


class _Unset:
    """Marks an argument that was not given; `None` is a real value in HA (`to: null`)."""

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET: Any = _Unset()


def given(**values: Any) -> dict[str, Any]:
    """Keep the arguments that were given. `for_`/`from_` lose their underscore."""
    return {k.rstrip("_"): v for k, v in values.items() if v is not UNSET}


@dataclass(frozen=True)
class Source:
    file: str
    line: int

    def __str__(self) -> str:
        try:
            return f"{Path(self.file).relative_to(Path.cwd())}:{self.line}"
        except ValueError:
            return f"{self.file}:{self.line}"


def caller() -> Source | None:
    """The nearest stack frame outside this package and pydantic, i.e. the user's own line."""
    frame = sys._getframe(1)
    while frame is not None:
        if not frame.f_code.co_filename.startswith(INTERNAL):
            return Source(frame.f_code.co_filename, frame.f_lineno)
        frame = frame.f_back
    return None


class SynthError(Exception):
    """The app cannot be synthesized."""


class Fragment(BaseModel):
    """A piece of automation config (trigger, condition or action) and where it was written."""

    config: dict[str, Any]
    _source: Source | None = PrivateAttr(default_factory=caller)

    def __init__(self, config: Mapping[str, Any]):
        super().__init__(config=dict(config))

    @property
    def source(self) -> Source | None:
        return self._source

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.config!r})"


class Trigger(Fragment):
    pass


class Action(Fragment):
    pass


def _as_condition(value: Any) -> Any:
    from .expressions import as_condition  # expressions are built on this module

    return as_condition(value)


class Condition(Fragment):
    """Combine with `&`, `|` and `~`. An expression (`LAMP.state == "on"`) is accepted wherever a condition is."""

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> Any:
        return core_schema.no_info_before_validator_function(_as_condition, handler(source))

    def __and__(self, other: Any) -> Condition:
        return self._join("and", other)

    def __or__(self, other: Any) -> Condition:
        return self._join("or", other)

    def __invert__(self) -> Condition:
        return Condition({"condition": "not", "conditions": [self]})

    def _join(self, kind: str, other: Any) -> Condition:
        other = _as_condition(other)
        if not isinstance(other, Condition):
            return NotImplemented
        parts: list[Condition] = []
        for side in (self, other):
            # Flatten a | b | c, but only pure groups (no alias/enabled to lose).
            if side.config.get("condition") == kind and set(side.config) == {"condition", "conditions"}:
                parts.extend(side.config["conditions"])
            else:
                parts.append(side)
        return Condition({"condition": kind, "conditions": parts})


@dataclass(frozen=True)
class Secret:
    """Rendered as `!secret name`, so the value stays in Home Assistant's secrets.yaml."""

    name: str


def hms(value: dt.timedelta) -> str:
    sign, value = ("-", -value) if value < dt.timedelta(0) else ("", value)
    total = value // dt.timedelta(seconds=1)
    fraction = f".{value.microseconds:06}".rstrip("0") if value.microseconds else ""
    return f"{sign}{total // 3600:02}:{total // 60 % 60:02}:{total % 60:02}{fraction}"


Path_ = tuple[Any, ...]


def resolve(value: Any, path: Path_ = (), sources: dict[Path_, Source] | None = None) -> Any:
    """Reduce typed values to plain YAML data, noting which source line produced each path."""
    if isinstance(value, Fragment):
        if sources is not None and value.source:
            sources[path] = value.source
        return resolve(value.config, path, sources)
    if hasattr(value, "__hass_value__"):
        return resolve(value.__hass_value__(), path, sources)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Mapping):
        return {k: resolve(v, (*path, k), sources) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [resolve(v, (*path, i), sources) for i, v in enumerate(value)]
    if isinstance(value, dt.timedelta):
        return hms(value)
    if isinstance(value, dt.time):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool, Secret)):
        return value
    raise SynthError(f"cannot render {type(value).__name__} at {'.'.join(map(str, path))}: {value!r}")


class _Declarative(type(BaseModel)):
    """Lets a subclass fill in fields as plain class attributes: `alias = "Hall light"`."""

    def __new__(mcls, name: str, bases: tuple[type, ...], namespace: dict[str, Any], **kwargs: Any):
        fields = {f for base in bases for f in getattr(base, "model_fields", {})}
        annotated = _annotated(namespace)
        own = {k: namespace.pop(k) for k in list(namespace) if k in fields and k not in annotated}
        cls = super().__new__(mcls, name, bases, namespace, **kwargs)
        inherited: dict[str, Any] = {}
        for base in reversed(bases):
            inherited.update(getattr(base, "__declared__", {}))
        cls.__declared__ = {**{k: v for k, v in inherited.items() if k not in annotated}, **own}
        cls.__source__ = caller()
        return cls


def _annotated(namespace: dict[str, Any]) -> set[str]:
    if "__annotations__" in namespace or sys.version_info < (3, 14):
        return set(namespace.get("__annotations__", {}))
    import annotationlib

    annotate = annotationlib.get_annotate_from_class_namespace(namespace)
    return set(annotationlib.call_annotate_function(annotate, annotationlib.Format.FORWARDREF)) if annotate else set()


class Startup(enum.Enum):
    """Whether an automation is on after Home Assistant starts or loads it."""

    LAST_STATE = None
    """As it was before; on if it is new."""
    ENABLED = True
    """On, even if someone turned it off."""
    DISABLED = False
    """Off, even if someone turned it on."""


class Drift(enum.Enum):
    """What `synth` does when a file it wrote was changed by something else since."""

    STOP = "stop"
    """Write nothing at all, and show the difference."""
    OVERWRITE = "overwrite"
    """Replace the change with what Python says."""
    KEEP = "keep"
    """Leave the file as it is, and say so."""


class BaseAutomation(BaseModel, metaclass=_Declarative):
    model_config = ConfigDict(strict=True, extra="forbid", validate_assignment=True)
    __declared__: ClassVar[dict[str, Any]]
    __source__: ClassVar[Source | None]

    id: str
    """The Home Assistant automation id. Entity history and UI customisations hang off it, so keep it stable."""
    filepath: str
    """The YAML file to write, relative to the Home Assistant configuration directory."""
    suppress: dict[str, str] = Field(default_factory=dict)
    """Validation codes to silence on this automation, each with the reason why."""
    on_drift: Drift = Drift.STOP
    """What to do when its YAML file was changed by something other than `synth`."""
    _source: Source | None = PrivateAttr(None)

    def __init__(self, **values: Any):
        super().__init__(**{**self.__declared__, **values})
        self._source = caller() if values else self.__source__

    def model_post_init(self, context: Any, /) -> None:
        super().model_post_init(context)
        self.build()

    def build(self) -> None:
        """Override in a reusable automation to work out triggers and actions from its own fields."""

    @field_validator("filepath")
    @classmethod
    def _loadable(cls, value: str) -> str:
        parts = value.split("/")
        if "\\" in value or PurePosixPath(value).is_absolute() or any(p in ("", "..") or p.startswith(".") for p in parts):
            raise ValueError("must be a plain path inside the Home Assistant configuration directory")
        if not value.endswith(".yaml") or parts[-1] == "secrets.yaml":
            raise ValueError("must end in .yaml and not be secrets.yaml, or Home Assistant will not load it")
        return value

    @property
    def source(self) -> Source | None:
        return self._source

    def to_config(self) -> dict[str, Any]:
        raise NotImplementedError

    def synth(self) -> Synthesized:
        sources: dict[Path_, Source] = {(): self.source} if self.source else {}
        config = resolve(self.to_config(), (), sources)
        return Synthesized(config, sources, self.filepath, self.suppress, self.on_drift)


class RawAutomation(BaseAutomation):
    """Automation config passed through untouched, for what `Automation` cannot express (e.g. blueprints)."""

    config: dict[str, Any]

    def to_config(self) -> dict[str, Any]:
        return {"id": self.id, **self.config}


class Automation(BaseAutomation):
    """Subclass this, one automation per Python file, and fill in the fields as class attributes.

    Options you leave out are left out of the YAML, where Home Assistant applies its own defaults.
    """

    alias: str
    description: str = UNSET
    triggers: list[Trigger] = UNSET
    conditions: list[Condition] = UNSET
    actions: list[Action | Condition] = UNSET
    mode: Literal["single", "restart", "queued", "parallel"] = UNSET
    max: int = UNSET
    max_exceeded: str = UNSET
    variables: dict[str, Any] = UNSET
    trigger_variables: dict[str, Any] = UNSET
    startup: Startup = Startup.LAST_STATE
    """Whether it is on after a restart."""
    trace: dict[str, Any] = UNSET

    def to_config(self) -> dict[str, Any]:
        for name in ("triggers", "actions"):
            if getattr(self, name) is UNSET:
                raise SynthError(f"{self.source}: {self.alias!r} has no {name}")
        if self.max is not UNSET and self.mode not in ("queued", "parallel"):
            raise SynthError(f"{self.source}: {self.alias!r}: max only applies to mode queued or parallel")
        config = {name: getattr(self, name) for name in Automation.model_fields if name not in BaseAutomation.model_fields}
        startup = config.pop("startup")
        if startup is not Startup.LAST_STATE:
            config["initial_state"] = startup.value
        return {"id": self.id, **given(**config)}


class Aspect(Protocol):
    def visit(self, automation: BaseAutomation) -> None: ...


class App(BaseModel):
    """The automations that are written together. The CLI picks up the App your app.py creates."""

    current: ClassVar[App | None] = None

    automations: list[BaseAutomation] = Field(default_factory=list)
    _aspects: list[Aspect] = PrivateAttr(default_factory=list)
    _prepared: bool = PrivateAttr(False)

    def model_post_init(self, context: Any, /) -> None:
        super().model_post_init(context)
        App.current = self

    def add(self, *automations: type[BaseAutomation] | BaseAutomation) -> Self:
        for item in automations:
            if isinstance(item, type):
                try:
                    item = item()
                except pydantic.ValidationError as error:
                    raise SynthError(f"{item.__source__}: {error}") from error
            self.automations.append(item)
        return self

    def discover(self, package: ModuleType | str) -> Self:
        """Add the automation in every module of a package. Each module may define only one."""
        if isinstance(package, str):
            package = importlib.import_module(package)
        if not hasattr(package, "__path__"):
            raise SynthError(f"{package.__name__} is a module, not a package (a directory with an __init__.py)")
        names = [m.name for m in pkgutil.walk_packages(package.__path__, f"{package.__name__}.", onerror=_reraise)]
        modules = [package, *(importlib.import_module(n) for n in names)]
        for module in modules:  # only once all are imported, so that reusable classes have their subclasses
            found = []
            for cls in {id(v): v for v in vars(module).values()}.values():
                if not (isinstance(cls, type) and issubclass(cls, BaseAutomation) and cls.__module__ == module.__name__):
                    continue
                if "id" in cls.__declared__ or not cls.model_fields["id"].is_required():
                    found.append(cls)
                elif not cls.__subclasses__():
                    raise SynthError(f"{cls.__source__}: {cls.__name__} has no id")
            if len(found) > 1:
                raise SynthError(f"{found[1].__source__}: each automation needs its own Python file, but {module.__name__} "
                                 f"defines {', '.join(c.__name__ for c in found)}")
            self.add(*found)
        return self

    def add_aspect(self, aspect: Aspect) -> None:
        """Run `aspect.visit(automation)` on every automation before synthesis."""
        self._aspects.append(aspect)

    def synth(self) -> list[Synthesized]:
        if not self._prepared:
            self._prepared = True
            for aspect in self._aspects:
                for automation in self.automations:
                    aspect.visit(automation)
        for what in ("id", "filepath"):
            seen: dict[str, BaseAutomation] = {}
            for item in self.automations:
                # Upper and lower case are the same file on macOS and Windows.
                key = getattr(item, what) if what == "id" else item.filepath.lower()
                if key in seen:
                    raise SynthError(f"duplicate automation {what} {getattr(item, what)!r}: {seen[key].source} and {item.source}")
                seen[key] = item
        return [a.synth() for a in self.automations]


def _reraise(name: str) -> None:
    raise  # noqa: PLE0704 - pkgutil calls this while handling the import error


@dataclass
class Synthesized:
    """Plain config for one automation plus what diagnostics need to point back at Python."""

    config: dict[str, Any]
    sources: dict[Path_, Source]
    filepath: str = ""
    suppressed: Mapping[str, str] | None = None
    on_drift: Drift = Drift.STOP

    def source_of(self, path: Path_) -> Source | None:
        for end in range(len(path), -1, -1):
            if path[:end] in self.sources:
                return self.sources[path[:end]]
        return None
