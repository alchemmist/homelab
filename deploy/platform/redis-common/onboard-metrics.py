"""Install the INFO-only monitoring identity; never grant key access."""

import importlib.util
import secrets
import sys
from pathlib import Path

if __name__ == "__main__":
    if sys.argv[1:] != ["--create-missing"]:
        sys.exit("usage: onboard-metrics.py --create-missing")
    spec = importlib.util.spec_from_file_location(
        "acl", Path(__file__).with_name("onboard-litellm.py")
    )
    if spec is None or spec.loader is None:
        msg = "onboard-litellm module missing or unloadable"
        raise RuntimeError(msg)
    acl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acl)
    secret = acl.secret(
        "redis", "redis-common-metrics", lambda: {"password": secrets.token_hex(32)}
    )
    acl.install_rules({"db-metrics": (secret["password"], ["+ping", "+info", "+client|setname"])})
