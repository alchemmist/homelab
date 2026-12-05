"""Graph renderer client transport contracts over synthetic responses."""

import unittest
from typing import cast, override

import pytest
from graph_client import GraphClient
from graph_contract import GraphError, resolve, validate_png
from test_graph_contract import graph, png


class GraphClientTests(unittest.TestCase):
    """Integrity, login and configuration contracts for the render client."""

    @override
    def setUp(self) -> None:
        """Resolve one graph request fixture with a fresh valid PNG."""
        self.request = resolve(
            graph(),
            {"service": "api"},
            starts_at="2026-11-08T12:00:00Z",
            observed_at="2026-11-08T12:02:00Z",
        )
        self.body = png()
        self.headers = {
            "content-type": "image/png",
            "x-content-sha256": validate_png(self.body)["sha256"],
            "x-render-digest": self.request["digest"],
        }

    def client(self, response: tuple[int, object, bytes]) -> GraphClient:
        """Build a client with a fake transport replaying the given response."""
        return GraphClient("synthetic-token-only", transport=lambda *_args: response)

    def test_exact_bytes(self) -> None:
        """A valid render returns the exact bytes and matching digest."""
        data, meta = self.client((200, self.headers, self.body)).render(self.request)
        assert data == self.body
        assert cast("dict[str, object]", meta)["render_digest"] == self.request["digest"]

    def test_integrity_and_login_fail_closed(self) -> None:
        """Integrity violations and login pages fail closed."""
        for response in [
            (302, {}, b""),
            (200, {"content-type": "text/html"}, b"login"),
            (200, {**self.headers, "x-content-sha256": "0" * 64}, self.body),
            (200, {**self.headers, "x-render-digest": "0" * 64}, self.body),
            (200, self.headers, self.body[:-1]),
        ]:
            with self.subTest(status=response[0]), pytest.raises(GraphError):
                self.client(response).render(self.request)

    def test_typed_busy(self) -> None:
        """A typed BUSY render is re-raised as a typed busy error."""
        with pytest.raises(GraphError, match="BUSY"):
            self.client((503, {}, b'{"code":"BUSY"}')).render(self.request)

    def test_do_not_echo_upstream_error_text(self) -> None:
        """Upstream error text is never echoed into the raised error."""
        with pytest.raises(GraphError, match=r"^RENDER_FAILED$"):
            self.client((500, {}, b'{"code":"secret-upstream-message"}')).render(self.request)

    def test_reject_invalid_configuration(self) -> None:
        """Tokens that violate the shape policy are rejected up front."""
        for token in ("", "short", "x" * 16 + "\n", "x" * 4097):
            with (
                self.subTest(length=len(token)),
                pytest.raises(ValueError, match="GRAPH_CONFIGURATION_INVALID"),
            ):
                GraphClient(token)


if __name__ == "__main__":
    unittest.main()
