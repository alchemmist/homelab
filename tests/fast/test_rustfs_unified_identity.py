"""Offline structural safety gates; not a live Django integration proof."""

import ast
import unittest
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


class IdentityGuards(unittest.TestCase):
    """Ensure the unified identity helper stays atomic and scoped."""

    def test_helper_is_explicit_atomic_and_scoped(self) -> None:
        """Require the helper to be explicit, atomic and scoped.

        No writes to native user/groups/scope — only the newly
        created proxy/app — and importing the module does not
        run the provisioner.
        """
        tree = ast.parse((ROOT / "scripts/rustfs/unified_identity.py").read_text())
        source = ast.unparse(tree)
        integers = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and type(node.value) is int
        }
        assert {384, 448} <= integers
        for guard in (
            "with transaction.atomic():",
            "select_for_update()",
            "if action == 'plan':",
            "if action == 'rollback':",
            "os.O_EXCL",
            "native_guard",
            "'created_hash'",
            "rollback CAS drift",
            "mode='forward_single'",
            "internal_host=''",
            "provider.set_oauth_defaults()",
            "outpost.providers.add(provider)",
            "outpost.providers.remove(provider)",
            "no adoption/overwrite",
        ):
            assert guard in source
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in ("human", "native", "scope", "app_native")
            ):
                assert node.func.attr not in ("save", "delete", "update")
        assert "if __name__" not in source
        assert "hashlib.sha256(provider.client_secret.encode()).hexdigest()" in source
        assert "cookie_secret" not in source
        assert "PolicyBinding.objects.create(target_id=app.pk" in source
        assert "PolicyBinding.objects.create(target=app.pk" not in source

    def test_normalized_authority_guard(self) -> None:
        """Equivalent origins share one authority and unsafe URLs are refused."""
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "unified_identity", ROOT / "scripts/rustfs/unified_identity.py"
        )
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        expected = module.authority(module.HOST)
        for url in (
            "https://rustfs.socrat.alchemmist.xyz",
            "https://RUSTFS.socrat.alchemmist.xyz:443/",
            "https://rustfs.socrat.alchemmist.xyz./",
        ):
            assert module.authority(url) == expected
        assert module.authority("https://rustfs.socrat.alchemmist.xyz:444/") != expected
        for url in (
            "//rustfs.socrat.alchemmist.xyz",
            "https://user:secret@rustfs.socrat.alchemmist.xyz",
        ):
            with pytest.raises(ValueError, match="invalid provider origin"):
                module.authority(url)
        assert "actual['client_id']" in ast.unparse(
            ast.parse((ROOT / "scripts/rustfs/unified_identity.py").read_text())
        )
