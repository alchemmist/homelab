"""Exercise the clock update without native API or credential access."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest import TestCase
from unittest.mock import patch

from scripts.n8n.release import install


class ClockInstallTest(TestCase):
    """Use local references and the real offline workflow builder."""

    def test_clock_only_update(self) -> None:
        """Update the existing ID without activating or requesting a bridge credential."""
        row = {
            "name": "Monori release clock",
            "id": install.CLOCK_ID,
            "settings": {"errorWorkflow": "existing"},
            "active": False,
        }
        with (
            TemporaryDirectory() as home,
            patch.object(Path, "home", return_value=Path(home)),
            patch.object(sys, "argv", ["install.py", install.CLOCK_ID]),
            patch.object(install, "api", return_value=row) as api,
        ):
            folder = Path(home) / ".config/n8n"
            folder.mkdir(parents=True)
            (folder / "monori-clock-table-id").write_text("clockTable")
            (folder / "monori-release-github.json").write_text(
                json.dumps({"id": "github", "name": "github"})
            )
            install.main()
            get, put = api.call_args_list
            path = f"workflows/{install.CLOCK_ID}"
            if get.args != ("GET", path) or put.args[:2] != ("PUT", path):
                self.fail("Expected a single read and update")
            body = cast("dict[str,object]", put.args[2])
            if body["name"] != "Monori Release Clock" or "bridge" in json.dumps(body):
                self.fail("Expected only the direct clock")
            if cast("dict[str,object]", body["settings"])["errorWorkflow"] != "existing":
                self.fail("Missing existing failure handler")
            row["name"] = "Unexpected workflow"
            try:
                install.main()
            except RuntimeError as exc:
                if "identity" not in str(exc):
                    raise
            else:
                self.fail("Unexpected workflow identity accepted")
            if api.call_args != get:
                self.fail("Unexpected API operation on name mismatch")

    def test_requires_existing_clock_id(self) -> None:
        """No API calls should precede identity validation."""
        with (
            patch.object(sys, "argv", ["install.py", "other"]),
            patch.object(install, "api") as api,
        ):
            try:
                install.main()
            except SystemExit:
                api.assert_not_called()
            else:
                self.fail("Unexpected workflow ID accepted")
