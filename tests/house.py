"""A real house's automations and their Python port. Private, so not in this repository: tests that need it are skipped."""

from pathlib import Path

import pytest

EXAMPLE = Path(__file__).parent.parent / "examples/furryfox"
ORIGINAL = EXAMPLE / "automations.original.yaml"
needs_house = pytest.mark.skipif(not ORIGINAL.exists(), reason="needs the private house example")
