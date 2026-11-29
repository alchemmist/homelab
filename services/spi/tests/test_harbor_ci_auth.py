"""Closed tests for the Harbor CI credential broker behind the image push job."""

import base64
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts/harbor_ci_auth.py"
spec = importlib.util.spec_from_file_location("harbor_ci_auth", SOURCE)
# The broker file ships beside this suite; refuse to collect if it cannot load.
assert spec is not None, "harbor_ci_auth source is missing"
assert spec.loader is not None, "harbor_ci_auth source has no loader"
auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth)

DIR_MODE = 0o700
FILE_MODE = 0o600
TOKEN_BYTE_LIMIT = 65537
TOKEN_TIMEOUT_SECONDS = 15
# Synthetic robot identity for the broker; the value is a stand-in, never real.
ROBOT_USER = "synthetic-robot"
ROBOT_KEY = "synthetic-password-only"
GRANTED_REPOSITORY = "homelab/socrat-bot"
UNGRANTED_REPOSITORIES = (
    "https://other.invalid/a",
    "other/private",
    "homelab/name:tag",
    "homelab/a/b",
)


class HarborAuthTests(unittest.TestCase):
    """Requests the broker with synthetic robot credentials only."""

    def run_auth(self, actions: Sequence[str]) -> tuple[MagicMock, MagicMock]:
        """Build an opener whose token response carries the requested actions."""
        claims = (
            base64.urlsafe_b64encode(
                json.dumps(
                    {
                        "access": [
                            {
                                "type": "repository",
                                "name": GRANTED_REPOSITORY,
                                "actions": actions,
                            }
                        ]
                    }
                ).encode()
            )
            .decode()
            .rstrip("=")
        )
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(
            {"token": "header." + claims + ".signature"}
        ).encode()
        opener = MagicMock()
        opener.open.return_value = response
        return opener, response

    def environment(self, temp: str) -> dict[str, str]:
        """Point the broker at one throwaway runner directory."""
        return {
            "RUNNER_TEMP": temp,
            "GITHUB_ENV": temp + "/env",
            "HARBOR_USERNAME": ROBOT_USER,
            "HARBOR_PASSWORD": ROBOT_KEY,
        }

    def test_native_auth_grants_private_standard_config(self) -> None:
        """A push grant yields a private docker config for the pinned host."""
        opener, response = self.run_auth(["push", "pull"])
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, self.environment(temp)),
            patch.object(auth.urllib.request, "build_opener", return_value=opener),
        ):
            auth.configure(GRANTED_REPOSITORY)
            directory = Path(Path(temp + "/env").read_text().strip().split("=", 1)[1])
            assert stat.S_IMODE(directory.stat().st_mode) == DIR_MODE
            assert stat.S_IMODE((directory / "config.json").stat().st_mode) == FILE_MODE
            config = json.loads((directory / "config.json").read_text())
            assert set(config["auths"]) == {auth.HOST}
            request = opener.open.call_args.args[0]
            assert request.full_url.startswith("https://" + auth.HOST + "/service/token?")
            assert opener.open.call_args.kwargs["timeout"] == TOKEN_TIMEOUT_SECONDS
            response.read.assert_called_once_with(TOKEN_BYTE_LIMIT)

    def test_missing_push_never_writes_credentials(self) -> None:
        """A pull-only grant is refused before any credential file exists."""
        opener, _ = self.run_auth(["pull"])
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, self.environment(temp)),
            patch.object(auth.urllib.request, "build_opener", return_value=opener),
        ):
            with pytest.raises(ValueError, match="ROBOT_PUSH_GRANT_MISSING"):
                auth.configure(GRANTED_REPOSITORY)
            assert list(Path(temp).iterdir()) == []

    def test_no_arbitrary_registry_or_repository(self) -> None:
        """Only the reviewed repository name is accepted, never a foreign one."""
        for repo in UNGRANTED_REPOSITORIES:
            with pytest.raises(ValueError, match="INVALID_REPOSITORY"):
                auth.configure(repo)
