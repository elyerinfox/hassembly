"""Runs inside the Home Assistant container: parse two sets of automations with HA's own schemas.

Each argument is an automations.yaml or a directory, which is loaded with !include_dir_list.

Exits 1 unless every automation comes out the same.
"""

import asyncio
import datetime
import sys
import tempfile
from pathlib import Path

from homeassistant.components.automation.config import PLATFORM_SCHEMA
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template
from homeassistant.util.yaml import load_yaml


def plain(value):
    if isinstance(value, Template):
        return ("template", value.template)
    if isinstance(value, dict):
        # Variables are evaluated in order, so order counts everywhere it could matter.
        return {str(k): (list(v) if str(k) == "variables" and isinstance(v, dict) else None, plain(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if hasattr(value, "as_dict"):
        return (type(value).__name__, plain(value.as_dict()))
    if value is None or isinstance(value, (str, int, float, datetime.timedelta, datetime.time)):
        return (type(value).__name__, value) if isinstance(value, (bool, int, float)) else value
    raise TypeError(f"cannot compare {type(value)}")


def parse(path):
    out = {}
    if Path(path).is_dir():
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as file:
            file.write(f"!include_dir_list {path}\n")
        items = load_yaml(file.name)
    else:
        items = load_yaml(path)
    for item in items:
        try:
            out[item["id"]] = plain(PLATFORM_SCHEMA(item))
        except Exception as error:  # noqa: BLE001 - any refusal is a failure
            sys.exit(f"{path}: Home Assistant rejects {item.get('alias')!r}: {error}")
    if len(out) != len(items):
        sys.exit(f"{path}: duplicate ids")
    return out


async def main():
    HomeAssistant("/tmp")  # templates only validate inside a running instance
    left, right = parse(sys.argv[1]), parse(sys.argv[2])
    if bad := [i for i in left.keys() | right.keys() if left.get(i) != right.get(i)]:
        sys.exit(f"{len(left)} vs {len(right)} automations; different: {bad}")
    print(f"{len(left)} automations parse identically")


asyncio.run(main())
