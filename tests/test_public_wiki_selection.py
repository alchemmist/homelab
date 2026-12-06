"""The public wiki owner selects one hostname without opting private releases in."""

import subprocess
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _rendered(documents: "list[object]") -> "list[dict[str, object]]":
    """Narrow the rendered manifest stream to mapping documents."""
    return [cast("dict[str, object]", doc) for doc in documents if isinstance(doc, dict)]


def test_wiki_owner_label_only_on_public_exact_host() -> None:
    """The public wiki owner label appears only under the exact public host."""
    spec: object = yaml.safe_load((ROOT / "deploy/argocd/apps/wiki-runtime.yaml").read_text())
    app = cast("dict[str, object]", cast("dict[str, object]", spec)["spec"])
    src = cast("dict[str, object]", app["source"])
    chart = ROOT / str(src["path"])
    release = cast("dict[str, object]", src["helm"])
    destination = cast("dict[str, object]", app["destination"])
    args = [
        "helm",
        "template",
        str(release["releaseName"]),
        str(chart),
        "-n",
        str(destination["namespace"]),
    ]
    for file in cast("list[object]", release["valueFiles"]):
        args.extend(["-f", str(chart / str(file))])

    def render(*opts: str) -> "list[dict[str, object]]":
        """Render the wiki chart with additional helm options."""
        return _rendered(
            list(yaml.safe_load_all(subprocess.check_output([*args, *opts], text=True, timeout=60)))
        )

    def ingress(docs: "list[dict[str, object]]") -> "dict[str, object]":
        """Return the single Ingress document from one rendered set."""
        (item,) = [d for d in docs if d["kind"] == "Ingress"]
        return item

    assert not any(d["kind"] == "Ingress" for d in render("--set", "ingress.enabled=false"))
    for flag, value in [("--set-string", "*.invalid"), ("--set", "true")]:
        invalid = subprocess.run(
            [*args, flag, "publicWebHost=" + value], capture_output=True, timeout=60, check=False
        )
        assert invalid.returncode
        assert b"publicWebHost" in invalid.stderr
    key = "homelab.alchemmist.xyz/public-web"
    current = render()
    item = ingress(current)
    spec = cast("dict[str, object]", item["spec"])
    rules = cast("list[object]", spec["rules"])
    rule = cast("dict[str, object]", rules[0])
    assert rule["host"] == "wiki.socrat.alchemmist.xyz"
    metadata = cast("dict[str, object]", item["metadata"])
    assert metadata.pop("labels") == {key: "true"}
    assert current == render("--set-string", "publicWebHost=")
    for option in ["visibility=private", "ingress.host=other.invalid"]:
        other = ingress(render("--set-string", option))
        other_metadata = cast("dict[str, object]", other["metadata"])
        other_labels: object = other_metadata.get("labels", {})
        assert key not in cast("dict[str, object]", other_labels)
