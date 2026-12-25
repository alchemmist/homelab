"""The watchdog only reads its mounted script; the API still owns the writable workspace."""

import yaml

from ci.quality.common import command


def test_watchdog_root_is_sealed_without_hiding_workspace() -> None:
    rendered = command(
        ["helm", "template", "open-terminal", "charts/open-terminal"], timeout=60
    )
    workload = next(
        doc
        for doc in yaml.safe_load_all(rendered.stdout)
        if doc and doc["kind"] == "Deployment"
    )
    containers = {
        item["name"]: item
        for item in workload["spec"]["template"]["spec"]["containers"]
    }
    watchdog = containers["browser-cleanup"]
    assert watchdog["securityContext"].get("readOnlyRootFilesystem") is True
    assert watchdog["volumeMounts"] == [
        {"name": "browser-cleanup", "mountPath": "/guard", "readOnly": True}
    ]
    workspace = next(
        m
        for m in containers["open-terminal"]["volumeMounts"]
        if m["mountPath"] == "/home/user"
    )
    assert not workspace.get("readOnly", False)
