"""The DNS addition may change only OpenHands' A records in all health states."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import override

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "openhands_dns", ROOT / "ansible/scripts/openhands-public-dns.py"
)
assert spec is not None
guard = importlib.util.module_from_spec(spec)
loader = spec.loader
assert loader is not None
loader.exec_module(guard)


def renderer(source: str) -> ModuleType:
    """Load one synthetic zone module from its source text."""
    with tempfile.TemporaryDirectory() as fixture_dir:
        module_file = Path(fixture_dir) / "renderer_fixture.py"
        module_file.write_text(source)
        module_spec = importlib.util.spec_from_file_location("renderer_fixture", module_file)
        assert module_spec is not None
        module = importlib.util.module_from_spec(module_spec)
        module_loader = module_spec.loader
        assert module_loader is not None
        module_loader.exec_module(module)
        return module


class DNSDelta(unittest.TestCase):
    """Tests for OpenHands DNS record changes."""

    @override
    def setUp(self) -> None:
        """Load the rendered DNS zone sources."""
        self.source = (ROOT / "ansible/scripts/public_dns_zone.py").read_text()
        self.before = self.source.replace('    "openhands.socrat",\n', "")

    def test_exact_addition_all_health_states(self) -> None:
        """Verify the draft adds exactly one record for every health state."""
        guard.delta(renderer(self.before), renderer(self.source))

    def test_unrelated_record_rejected(self) -> None:
        """Verify any unrelated record change is rejected."""
        with pytest.raises(RuntimeError):
            guard.delta(
                renderer(self.before),
                renderer(self.source.replace('    "www",', '    "wrong-www",')),
            )

    def test_changed_entrance_rejected(self) -> None:
        """Verify changes to the entrance record are rejected."""
        with pytest.raises(RuntimeError):
            guard.delta(
                renderer(self.before),
                renderer(self.source.replace("109.173.40.247", "203.0.113.1")),
            )

    def test_missing_new_record_rejected(self) -> None:
        """Verify omitting the new record from the draft is rejected."""
        with pytest.raises(RuntimeError):
            guard.delta(renderer(self.before), renderer(self.before))


if __name__ == "__main__":
    unittest.main()
