"""What a Home Assistant instance has: entities, devices, areas and actions.

Only reads. Nothing in this module performs an action or changes configuration.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

SCHEMA = 1
# Attributes that carry access tokens, tell where people are, or change constantly; never written to the snapshot.
_DROP = {"access_token", "entity_picture", "entity_picture_local", "media_image_url", "latitude", "longitude", "gps_accuracy"}


class HassError(Exception):
    """Home Assistant could not be reached or refused a request."""


class Client:
    """A minimal websocket client."""

    def __init__(self, url: str, token: str, *, timeout: float = 30):
        base = url.rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise HassError(f"HASS_URL must start with http:// or https://, got {url!r}")
        self._timeout, self._id = timeout, 0
        address = "ws" + base.removeprefix("http") + "/api/websocket"
        try:
            self._connection = connect(address, max_size=None, open_timeout=timeout)
            self._ws = self._connection.__enter__()
        except (OSError, WebSocketException) as error:
            raise HassError(f"cannot connect to {base}: {error}") from error
        try:
            self._receive()  # auth_required
            self._ws.send(json.dumps({"type": "auth", "access_token": token}))
            reply = self._receive()
            if reply["type"] != "auth_ok":
                raise HassError(f"Home Assistant rejected the token: {reply.get('message', reply['type'])}")
        except BaseException:
            self._connection.__exit__(None, None, None)
            raise
        self.version: str = reply["ha_version"]

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_: object) -> None:
        self._connection.__exit__(None, None, None)

    def _receive(self) -> dict[str, Any]:
        try:
            return json.loads(self._ws.recv(timeout=self._timeout))
        except (OSError, WebSocketException) as error:  # TimeoutError is an OSError
            raise HassError(f"lost the connection to Home Assistant: {error or type(error).__name__}") from error

    def command(self, type: str, **params: Any) -> Any:
        self._id += 1
        try:
            self._ws.send(json.dumps({"id": self._id, "type": type, **params}))
        except WebSocketException as error:
            raise HassError(f"lost the connection to Home Assistant: {error}") from error
        while (reply := self._receive()).get("id") != self._id:
            pass
        if not reply["success"]:
            raise HassError(f"{type}: {reply['error']['message']}")
        return reply["result"]


class Snapshot(BaseModel):
    """The instance at one moment. Saved as hass.context.json for offline validation."""

    version: str
    taken_at: float
    partial: bool = False
    """Holds only what the app used when it was taken."""
    states: dict[str, dict[str, Any]]
    entities: dict[str, dict[str, Any]]
    devices: dict[str, dict[str, Any]]
    areas: dict[str, str]
    floors: dict[str, str]
    labels: dict[str, str]
    services: dict[str, dict[str, Any]]
    device_triggers: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    device_actions: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)

    @classmethod
    def fetch(cls, client: Client, device_ids: set[str] = frozenset()) -> Snapshot:
        def registry(kind: str, key: str, keep: tuple[str, ...]) -> dict[str, dict[str, Any]]:
            return {i[key]: {k: i.get(k) for k in keep} for i in client.command(f"config/{kind}_registry/list")}

        def names(kind: str) -> dict[str, str]:
            return {i[f"{kind}_id"]: i["name"] for i in client.command(f"config/{kind}_registry/list")}

        snapshot = cls(
            version=client.version,
            taken_at=time.time(),
            states={s["entity_id"]: {"state": s["state"], "attributes": {
                k: v for k, v in s["attributes"].items() if k not in _DROP}} for s in client.command("get_states")},
            entities=registry("entity", "entity_id", ("id", "device_id", "area_id", "disabled_by", "labels")),
            devices=registry("device", "id", ("name", "name_by_user", "area_id", "disabled_by", "labels")),
            areas=names("area"), floors=names("floor"), labels=names("label"),
            services=client.command("get_services"),
        )
        for id in sorted(device_ids & snapshot.devices.keys()):
            snapshot.device_triggers[id] = client.command("device_automation/trigger/list", device_id=id)
            snapshot.device_actions[id] = client.command("device_automation/action/list", device_id=id)
        return snapshot

    def only(self, configs: Iterable[dict[str, Any]]) -> Snapshot:
        """Just what these automations refer to, so that the snapshot can be shared without describing the whole home."""
        text = json.dumps(list(configs), default=str)
        words = set(re.findall(r"[a-z0-9_]+\.[a-z0-9_]+|[A-Za-z0-9_-]+", text))
        named = {e for e, entry in self.entities.items() if e in words or entry["id"] in words} | (self.states.keys() & words)
        devices = {d for d in self.devices if d in words}
        areas, floors, labels = ({i for i in kind if i in words} for kind in (self.areas, self.floors, self.labels))

        def reached(entry: dict[str, Any]) -> bool:
            device = self.devices.get(entry["device_id"] or "", {})
            return (entry["device_id"] in devices or (entry["area_id"] or device.get("area_id")) in areas
                    or bool(labels & {*(entry["labels"] or ()), *(device.get("labels") or ())}))

        named |= {e for e, entry in self.entities.items() if reached(entry)}
        devices |= {self.entities[e]["device_id"] for e in named & self.entities.keys()} & self.devices.keys()
        pick = lambda source, keys: {k: v for k, v in source.items() if k in keys}  # noqa: E731
        services = {domain: pick(all, {s for s in all if f"{domain}.{s}" in words}) for domain, all in self.services.items()}
        return self.model_copy(update={
            "partial": True, "states": pick(self.states, named), "entities": pick(self.entities, named),
            "devices": pick(self.devices, devices), "areas": pick(self.areas, areas), "floors": pick(self.floors, floors),
            "labels": pick(self.labels, labels), "services": {d: s for d, s in services.items() if s}})

    def save(self, path: Path) -> None:
        from .yamlio import write

        write(path, json.dumps({"schema": SCHEMA, **self.model_dump()}, indent=1, sort_keys=True, ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: Path) -> Snapshot:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise HassError(f"no snapshot at {path}; run `hassembly context` first") from None
        if data.pop("schema", None) != SCHEMA:
            raise HassError(f"{path} was written by another hassembly version; run `hassembly context` again")
        return cls(**data)

    def device_name(self, id: str) -> str:
        device = self.devices.get(id, {})
        return device.get("name_by_user") or device.get("name") or id
