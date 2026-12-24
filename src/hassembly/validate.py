"""Checks synthesized automations against a Home Assistant snapshot.

Home Assistant's own config check accepts triggers on entities that do not exist
and action fields nothing supports; those only fail, often silently, when the
automation runs. These checks catch them beforehand.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Iterator
from typing import Any, Literal

import jinja2
from jinja2 import nodes
from pydantic.dataclasses import dataclass

from .core import Secret, Source, Synthesized
from .entities import DOMAIN_CLASSES, ENTITY_ID
from .hass import Client, Snapshot
from .parity import is_template, normalize, parse, walk

PathT = tuple[Any, ...]
_REGISTRY_ID = re.compile(r"^[0-9a-f]{32}$")
_NOT_READY = {"unavailable", "unknown"}
_ON_OFF = {"on", "off"}
_STATES = {
    **dict.fromkeys(("light", "switch", "input_boolean", "binary_sensor", "fan", "automation", "script"), _ON_OFF),
    "lock": {"locked", "unlocked", "locking", "unlocking", "jammed", "open", "opening"},
    "cover": {"open", "closed", "opening", "closing"},
}
# Action field -> attribute listing the values this entity accepts.
_CHOICES = {
    "hvac_mode": "hvac_modes", "preset_mode": "preset_modes", "fan_mode": "fan_modes", "swing_mode": "swing_modes",
    "effect": "effect_list", "source": "source_list", "sound_mode": "sound_mode_list", "option": "options",
    "operation_mode": "operation_list", "mode": "available_modes",
}
# (domain, action field) -> attributes holding this entity's lower and upper limit.
_LIMITS = {
    ("climate", "temperature"): ("min_temp", "max_temp"),
    ("climate", "target_temp_high"): ("min_temp", "max_temp"),
    ("climate", "target_temp_low"): ("min_temp", "max_temp"),
    ("climate", "humidity"): ("min_humidity", "max_humidity"),
    ("water_heater", "temperature"): ("min_temp", "max_temp"),
    ("light", "color_temp_kelvin"): ("min_color_temp_kelvin", "max_color_temp_kelvin"),
    ("input_number", "value"): ("min", "max"),
    ("number", "value"): ("min", "max"),
}


@dataclass(frozen=True)
class Finding:
    level: Literal["error", "warning"]
    code: str
    message: str
    automation: str
    path: PathT = ()
    source: Source | None = None

    def __str__(self) -> str:
        where = str(self.source) if self.source else self.automation
        spot = ".".join(map(str, self.path))
        return f"{where}: {self.level} [{self.code}] {self.message}\n    in {self.automation!r}{f' at {spot}' if spot else ''}"


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _strings(value: Any, path: PathT = ()) -> Iterator[tuple[PathT, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, (*path, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _strings(v, (*path, i))


def device_ids(configs: Iterable[dict[str, Any]]) -> set[str]:
    """Devices whose device triggers or actions are used, to fetch what they offer."""
    return {node["device_id"] for c in configs for _, _, node in walk(normalize(c)[0])
            if isinstance(node.get("device_id"), str)}


def _flat_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Undo the UI's grouping of action fields into collapsible sections."""
    out: dict[str, Any] = {}
    for name, spec in fields.items():
        out.update(_flat_fields(spec["fields"]) if "fields" in spec else {name: spec})
    return out


def _supports(attributes: dict[str, Any], features: list[Any]) -> bool:
    """Any listed feature will do; a nested list means all of its members."""
    have = int(attributes.get("supported_features") or 0)
    return any(all(have & int(bit) == int(bit) for bit in _list(option)) for option in features)


def _passes(attributes: dict[str, Any], rule: dict[str, Any]) -> bool:
    if (features := rule.get("supported_features")) and _supports(attributes, features):
        return True
    return any(set(_list(attributes.get(name))) & set(allowed) for name, allowed in rule.get("attribute", {}).items())


class Validator:
    def __init__(self, snapshot: Snapshot, automations: list[Synthesized]):
        self.hass, self.automations = snapshot, automations
        self.known = snapshot.states.keys() | snapshot.entities.keys()
        self.by_registry_id = {e["id"]: name for name, e in snapshot.entities.items()}
        self.domains = {e.split(".")[0] for e in self.known} | (DOMAIN_CLASSES.keys() if snapshot.partial else set())
        self.missing = "is not in the snapshot; if it is new, take a new one with `hassembly context`" if snapshot.partial \
            else "does not exist"
        self.findings: list[Finding] = []
        # Scenes made on the fly by scene.create exist only once the automation has run.
        self.created = {
            f"scene.{node['data']['scene_id']}" for a in automations for kind, _, node in walk(normalize(a.config)[0])
            if kind == "action" and node.get("action") == "scene.create" and "scene_id" in (node.get("data") or {})}

    def run(self) -> list[Finding]:
        for item in self.automations:
            self._item = item
            self._config = normalize(item.config)[0]
            self._trigger_ids()
            for kind, path, node in walk(self._config):
                if node.get("enabled") is False:
                    continue
                self._references(node, path)
                getattr(self, f"_{kind}")(node, path)
            for path, text in _strings(self._config):
                if is_template(text):
                    self._template(text, path)
        return self.findings

    def add(self, level: str, code: str, message: str, path: PathT = ()) -> None:
        if code in (self._item.suppressed or {}):
            return
        name = str(self._item.config.get("alias") or self._item.config.get("id"))
        finding = Finding(level, code, message, name, path, self._item.source_of(path))
        if finding not in self.findings:
            self.findings.append(finding)

    # -- references

    def _suggest(self, wanted: str, options: Iterable[str]) -> str:
        close = difflib.get_close_matches(wanted, list(options), n=1, cutoff=0.75)
        return f"; did you mean {close[0]}?" if close else ""

    def _entity(self, entity_id: Any, path: PathT) -> str | None:
        """Check one entity reference. Returns its entity_id when its state can be examined."""
        if not isinstance(entity_id, str) or is_template(entity_id) or entity_id in ("all", "none"):
            return None
        entity_id = self.by_registry_id.get(entity_id, entity_id)
        if entity_id in self.hass.states:
            if self.hass.states[entity_id]["state"] == "unavailable":
                self.add("warning", "entity-unavailable", f"{entity_id} is currently unavailable", path)
            return entity_id
        if entity_id in self.created:
            return None
        if entry := self.hass.entities.get(entity_id):
            if entry["disabled_by"]:
                self.add("error", "entity-disabled", f"{entity_id} is disabled (by {entry['disabled_by']})", path)
            else:
                self.add("error", "entity-not-loaded", f"{entity_id} is registered but its integration does not provide it", path)
            return None
        domain = entity_id.split(".")[0]
        pool = [e for e in self.known if e.startswith(f"{domain}.")] or self.known
        self.add("error", "unknown-entity", f"{entity_id} {self.missing}{self._suggest(entity_id, pool)}", path)
        return None

    def _device(self, device_id: Any, path: PathT) -> bool:
        if not isinstance(device_id, str) or is_template(device_id):
            return False
        device = self.hass.devices.get(device_id)
        if device is None:
            self.add("error", "unknown-device", f"device {device_id} {self.missing}", path)
        elif device["disabled_by"]:
            self.add("error", "device-disabled", f"device {self.hass.device_name(device_id)} is disabled", path)
        return device is not None

    def _references(self, node: dict[str, Any], path: PathT) -> None:
        for key in ("entity_id", "zone"):
            for value in _list(node.get(key)):
                self._entity(value, (*path, key))
        if isinstance(zone := (node.get("options") or {}).get("zone") if isinstance(node.get("options"), dict) else None, (str, list)):
            for value in _list(zone):
                self._entity(value, (*path, "options", "zone"))
        for value in _list(node.get("device_id")):
            self._device(value, (*path, "device_id"))
        if isinstance(target := node.get("target"), dict):
            for value in _list(target.get("entity_id")):
                self._entity(value, (*path, "target", "entity_id"))
            for value in _list(target.get("device_id")):
                self._device(value, (*path, "target", "device_id"))
            for kind, known in (("area", self.hass.areas), ("floor", self.hass.floors), ("label", self.hass.labels)):
                for value in _list(target.get(f"{kind}_id")):
                    if isinstance(value, str) and not is_template(value) and value not in known:
                        self.add("error", f"unknown-{kind}", f"{kind} {value} {self.missing}{self._suggest(value, known)}",
                                 (*path, "target", f"{kind}_id"))

    def _template(self, text: str, path: PathT) -> None:
        try:
            tree = parse(text)
        except jinja2.TemplateSyntaxError as error:
            self.add("error", "template-syntax", f"template does not parse: {error.message}", path)
            return
        for const in tree.find_all(nodes.Const):
            if isinstance(const.value, str) and ENTITY_ID.match(const.value) and const.value.split(".")[0] in self.domains:
                self._entity(const.value, path)
        for attr in tree.find_all(nodes.Getattr):  # states.light.kitchen
            inner = attr.node
            if isinstance(inner, nodes.Getattr) and isinstance(inner.node, nodes.Name) and inner.node.name == "states":
                self._entity(f"{inner.attr}.{attr.attr}", path)
        for call in tree.find_all(nodes.Call):
            if isinstance(call.node, nodes.Name) and call.node.name in ("state_attr", "is_state_attr") and len(call.args) > 1:
                entity, name = call.args[:2]
                if isinstance(entity, nodes.Const) and isinstance(name, nodes.Const):
                    self._attribute(entity.value, name.value, path)

    def _attribute(self, entity_id: Any, attribute: Any, path: PathT) -> None:
        state = self.hass.states.get(entity_id) if isinstance(entity_id, str) else None
        if state and state["state"] not in _NOT_READY and attribute not in state["attributes"]:
            # Some integrations publish attributes only in certain states, so this is not proof of a mistake.
            self.add("warning", "unknown-attribute", f"{entity_id} has no attribute {attribute!r} right now"
                     f"{self._suggest(str(attribute), state['attributes'])}", path)

    def _trigger_ids(self) -> None:
        ids = {str(node.get("id", i)) for i, node in enumerate(_list(self._config.get("triggers"))) if isinstance(node, dict)}
        for kind, path, node in walk(self._config):
            if kind == "condition" and node.get("condition") == "trigger":
                for wanted in _list(node.get("id")):
                    if not is_template(wanted) and str(wanted) not in ids:
                        self.add("error", "unknown-trigger-id", f"no trigger has id {wanted!r}{self._suggest(str(wanted), ids)}", path)

    # -- triggers and conditions

    def _trigger(self, node: dict[str, Any], path: PathT) -> None:
        kind = node.get("trigger")
        if kind == "device":
            self._device_automation("trigger", node, path)
        self._watched(node, path, kind, ("to", "from", "not_to", "not_from"))

    def _condition(self, node: dict[str, Any], path: PathT) -> None:
        self._watched(node, path, node.get("condition"), ("state",))

    def _watched(self, node: dict[str, Any], path: PathT, kind: Any, keys: tuple[str, ...]) -> None:
        if kind not in ("state", "numeric_state"):
            return
        attribute = node.get("attribute")
        for entity_id in _list(node.get("entity_id")):
            entity_id = self.by_registry_id.get(entity_id, entity_id)
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            if attribute:
                self._attribute(entity_id, attribute, (*path, "attribute"))
            elif kind == "numeric_state":
                if "value_template" not in node and state["state"] not in _NOT_READY and not _number(state["state"]):
                    self.add("error", "not-numeric", f"{entity_id} is {state['state']!r}, not a number", path)
            else:
                for key in keys:
                    for value in _list(node.get(key)):
                        self._possible_state(entity_id, value, (*path, key))

    def _possible_state(self, entity_id: str, value: Any, path: PathT) -> None:
        if not isinstance(value, str) or is_template(value) or value in _NOT_READY or value in self.hass.states:
            return
        domain, attributes = entity_id.split(".")[0], self.hass.states[entity_id]["attributes"]
        allowed = _STATES.get(domain)
        if domain == "climate":
            allowed = attributes.get("hvac_modes")
        elif domain in ("select", "input_select") or attributes.get("device_class") == "enum":
            allowed = attributes.get("options")
        if allowed and value not in allowed:
            self.add("error", "impossible-state", f"{entity_id} is never {value!r}; it can be {', '.join(sorted(allowed))}", path)

    def _device_automation(self, kind: str, node: dict[str, Any], path: PathT) -> None:
        offered = getattr(self.hass, f"device_{kind}s").get(node.get("device_id"))
        if offered is None:  # unknown device, already reported, or not captured in the snapshot
            return
        keys = ("domain", "type", "subtype")
        wanted = {k: node.get(k) for k in keys}
        if not any({k: o.get(k) for k in keys} == wanted for o in offered):
            label = lambda o: "/".join(str(o[k]) for k in ("type", "subtype") if o.get(k))  # noqa: E731
            options = ", ".join(sorted({label(o) for o in offered if o.get("domain") == wanted["domain"]})) or "none"
            self.add("error", f"unsupported-device-{kind}",
                     f"{self.hass.device_name(node['device_id'])} has no {kind} {label(wanted)}; it offers: {options}", path)

    # -- actions

    def _action(self, node: dict[str, Any], path: PathT) -> None:
        if "device_id" in node and "type" in node:
            self._device_automation("action", node, path)
        name = node.get("action")
        if not isinstance(name, str) or is_template(name):
            return
        domain, _, service = name.partition(".")
        spec = self.hass.services.get(domain, {}).get(service)
        if spec is None:
            known = [f"{d}.{s}" for d, all in self.hass.services.items() for s in all]
            self.add("error", "unknown-action", f"action {name} {self.missing}{self._suggest(name, known)}", path)
            return
        data = node.get("data")
        if data is not None and not isinstance(data, dict):
            return  # the whole mapping is a template
        data = data or {}
        fields = _flat_fields(spec.get("fields") or {})
        self._fields(name, fields, data, node, path)
        for entity_id in _list(data.get("entity_id")):
            self._entity(entity_id, (*path, "data", "entity_id"))
        for field, value in data.items():
            if "entity" in ((fields.get(field) or {}).get("selector") or {}):
                for entity_id in _list(value):
                    self._entity(entity_id, (*path, "data", field))
        if name == "scene.create":
            for entity_id in _list(data.get("snapshot_entities")):
                self._entity(entity_id, (*path, "data", "snapshot_entities"))
        if name in ("homeassistant.turn_on", "homeassistant.turn_off", "homeassistant.toggle"):
            return
        self._capabilities(name, spec, fields, data, node, path)

    def _fields(self, name: str, fields: dict[str, Any], data: dict[str, Any], node: dict[str, Any], path: PathT) -> None:
        target = node.get("target") if isinstance(node.get("target"), dict) else {}
        for field, spec in fields.items():
            if spec.get("required") and field not in data and field not in target and field not in node:
                self.add("error", "missing-field", f"{name} needs {field}", path)
        for field, value in data.items():
            at = (*path, "data", field)
            if field in ("entity_id", "device_id", "area_id"):
                continue
            if field not in fields:
                # Integrations do accept fields they never document, so only a near miss is surely a typo.
                hint = self._suggest(field, fields.keys() - data.keys())
                if fields:
                    self.add("error" if hint else "warning", "unknown-field", f"{name} does not document a field {field!r}{hint}", at)
                continue
            selector = fields[field].get("selector") or {}
            if is_template(value) or isinstance(value, Secret):
                continue
            if (number := selector.get("number")) and (name.split(".")[0], field) not in _LIMITS:
                self._range(f"{name} {field}", value, number.get("min"), number.get("max"), at)
            if (select := selector.get("select")) and not select.get("custom_value"):
                options = [o["value"] if isinstance(o, dict) else o for o in select.get("options", [])]
                for item in _list(value):
                    if options and str(item) not in map(str, options):
                        self.add("error", "invalid-value", f"{name} {field} cannot be {item!r}; options: {', '.join(map(str, options))}", at)

    def _range(self, what: str, value: Any, low: Any, high: Any, path: PathT, level: str = "error") -> None:
        if not _number(value):
            self.add("error", "invalid-value", f"{what} must be a number, not {value!r}", path)
        elif (low is not None and float(value) < low) or (high is not None and float(value) > high):
            self.add(level, "out-of-range", f"{what} is {value}, outside {low:g}..{high:g}" if None not in (low, high)
                     else f"{what} is {value}, out of range", path)

    def _expand(self, node: dict[str, Any], domains: set[str]) -> tuple[list[str], list[str], bool]:
        """(entities named one by one, entities reached through a device/area/label, whether any selector was used)."""
        target = {**(node.get("data") or {}), **(node["target"] if isinstance(node.get("target"), dict) else {})}
        named = [self.by_registry_id.get(e, e) for e in _list(target.get("entity_id")) if isinstance(e, str)]
        chosen = {k: set(_list(target.get(k))) for k in ("device_id", "area_id", "label_id") if target.get(k)}
        if any(is_template(v) for values in chosen.values() for v in values) or target.get("floor_id"):
            return named, [], False
        reached = []
        for entity_id, entry in self.hass.entities.items():
            device = self.hass.devices.get(entry["device_id"] or "", {})
            hit = (entry["device_id"] in chosen.get("device_id", ())
                   or (entry["area_id"] or device.get("area_id")) in chosen.get("area_id", ())
                   or chosen.get("label_id", set()) & {*(entry["labels"] or ()), *(device.get("labels") or ())})
            if hit and (not domains or entity_id.split(".")[0] in domains) and entity_id in self.hass.states:
                reached.append(entity_id)
        return named, reached, bool(chosen)

    def _capabilities(self, name: str, spec: dict[str, Any], fields: dict[str, Any], data: dict[str, Any],
                      node: dict[str, Any], path: PathT) -> None:
        rules = _list((spec.get("target") or {}).get("entity"))
        domains = {d for rule in rules for d in _list(rule.get("domain"))}
        named, reached, selected = self._expand(node, domains)
        at = (*path, "target")
        if selected and not reached and domains:
            self.add("error", "empty-target", f"{name}: the target has no {' or '.join(sorted(domains))} entities", at)
        for entity_id in named:
            if domains and ENTITY_ID.match(entity_id) and entity_id in self.known and entity_id.split(".")[0] not in domains:
                self.add("error", "wrong-domain", f"{name} works on {', '.join(sorted(domains))}, not on {entity_id}", at)
        self._check_entities(name, rules, fields, data, named, path, everyone=True)
        self._check_entities(name, rules, fields, data, reached, path, everyone=False)

    def _check_entities(self, name: str, rules: list[dict], fields: dict[str, Any], data: dict[str, Any],
                        entity_ids: list[str], path: PathT, *, everyone: bool) -> None:
        """Named entities must each support the call; for a device or area one capable member is enough."""
        problems: list[list[tuple[str, str, str, PathT]]] = []
        for entity_id in entity_ids:
            if (state := self.hass.states.get(entity_id)) is None:
                continue
            attributes, found = state["attributes"], []
            if state["state"] == "unavailable" and "supported_features" not in attributes:
                continue  # already warned; it cannot tell us what it supports
            needs = [r["supported_features"] for r in rules if r.get("supported_features")
                     and entity_id.split(".")[0] in (_list(r.get("domain")) or [entity_id.split(".")[0]])]
            if needs and not any(_supports(attributes, features) for features in needs):
                found.append(("error", "unsupported-action", f"{entity_id} does not support {name}", path))
            for field, value in data.items():
                at = (*path, "data", field)
                rule = (fields.get(field) or {}).get("filter")
                if rule and not _passes(attributes, rule):
                    modes = attributes.get("supported_color_modes")
                    detail = f" (color modes: {', '.join(modes)})" if modes and "attribute" in rule else ""
                    found.append(("error", "unsupported-field", f"{entity_id} does not support {field}{detail}", at))
                    continue
                if is_template(value) or isinstance(value, Secret):
                    continue
                choices = attributes.get(_CHOICES.get(field, ""))
                if isinstance(choices, list) and value not in choices:
                    found.append(("error", "invalid-value",
                                  f"{entity_id} has no {field} {value!r}; options: {', '.join(map(str, choices))}", at))
                if limits := _LIMITS.get((entity_id.split(".")[0], field)):
                    low, high = (attributes.get(a) for a in limits)
                    if not _number(value):
                        found.append(("error", "invalid-value", f"{entity_id} {field} must be a number, not {value!r}", at))
                    elif low is not None and high is not None and not low <= float(value) <= high:
                        # Lights clamp an out-of-range color temperature; everything else refuses the call.
                        level = "warning" if field == "color_temp_kelvin" else "error"
                        found.append((level, "out-of-range", f"{entity_id} {field} is {value}, outside {low:g}..{high:g}", at))
            problems.append(found)
        if everyone or (problems and all(problems)):
            for finding in (f for found in problems for f in found):
                self.add(*finding)


def _number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _plain(value: Any) -> Any:
    """JSON-ready config. Secrets become a placeholder: their values live only in Home Assistant."""
    if isinstance(value, Secret):
        return f"secret-{value.name}"
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


class StaticValidator(Validator):
    """The checks that need no Home Assistant: nothing is known about entities except what their domain allows."""

    def __init__(self, automations: list[Synthesized]):
        nothing: dict[str, Any] = {}
        super().__init__(Snapshot(version="none", taken_at=0, states=nothing, entities=nothing, devices=nothing, areas=nothing,
                                  floors=nothing, labels=nothing, services=nothing), automations)

    def _entity(self, entity_id: Any, path: PathT) -> str | None:
        return None

    def _references(self, node: dict[str, Any], path: PathT) -> None:
        pass

    def _action(self, node: dict[str, Any], path: PathT) -> None:
        pass

    def _watched(self, node: dict[str, Any], path: PathT, kind: Any, keys: tuple[str, ...]) -> None:
        if kind != "state" or node.get("attribute"):
            return
        for entity_id in _list(node.get("entity_id")):
            allowed = _STATES.get(str(entity_id).split(".")[0], ())
            for key in keys:
                for value in _list(node.get(key)):
                    if allowed and isinstance(value, str) and not is_template(value) and value not in {*allowed, *_NOT_READY}:
                        self.add("error", "impossible-state",
                                 f"{entity_id} is never {value!r}; it can be {', '.join(sorted(allowed))}", (*path, key))


def check_ids(automations: list[Synthesized], beside: Iterable[dict[str, Any]]) -> list[Finding]:
    """Home Assistant ignores the second automation with an id, so none may also be in the other files it loads."""
    taken = {str(config["id"]): config.get("alias", "") for config in beside if "id" in config}
    return [Finding("error", "duplicate-id", f"id {item.config['id']!r} is also that of {taken[str(item.config['id'])]!r} in another "
                    "file, and Home Assistant would load only one", str(item.config.get("alias") or item.config["id"]), ("id",),
                    item.source_of(("id",)))
            for item in automations if str(item.config.get("id")) in taken]


def check_with_hass(client: Client, automations: list[Synthesized], *, empty: bool = False) -> list[Finding]:
    """Have Home Assistant parse every trigger, condition and action with its own schemas.

    `empty` if it is not the real one, but one that knows none of the devices.
    """
    findings = []
    for item in automations:
        config = normalize(item.config)[0]
        if "use_blueprint" in config:
            continue
        parts = {k: _plain(config[k]) for k in ("triggers", "conditions", "actions") if config.get(k)}
        for part, result in client.command("validate_config", **parts).items():
            if result["valid"]:
                continue
            for error in result.get("errors") or [{"message": result["error"], "path": []}]:
                path = (part, *error["path"])
                if empty and error["message"].startswith("Unknown device"):
                    continue
                if "hass-config" not in (item.suppressed or {}):
                    findings.append(Finding("error", "hass-config", error["message"],
                                            str(config.get("alias") or config.get("id")), path, item.source_of(path)))
    return findings


def validate(snapshot: Snapshot | None, automations: list[Synthesized], client: Client | None = None, *,
             empty: bool = False) -> list[Finding]:
    """Without a snapshot, only what can be told from the automations themselves. `empty`: see `check_with_hass`."""
    findings = (Validator(snapshot, automations) if snapshot else StaticValidator(automations)).run()
    if client:
        # Drop Home Assistant's version of something already reported more precisely at the same spot.
        reported = {(f.automation, f.path[: len(f.path) - 1]) for f in findings if f.level == "error"} | {
            (f.automation, f.path) for f in findings if f.level == "error"}
        findings += [f for f in check_with_hass(client, automations, empty=empty) if (f.automation, f.path) not in reported]
    return findings
