"""Verify generated alert graphs without writing repository files."""

import json
import tomllib

from scripts.alert_graphs import ROOT, inventory, outputs


def main() -> None:
    """Compare each generated artifact to the committed copy."""
    generated, mappings = outputs(inventory())
    for path, content in generated.items():
        if not path.exists() or path.read_text() != content:
            raise SystemExit("Generated alert graph file differs: " + str(path.relative_to(ROOT)))

    stack = tomllib.loads((ROOT / "kosm.toml").read_text())
    actual = stack["rancher"]["public_entry"]["alertGraphAnnotations"]
    if {name: json.loads(value) for name, value in actual.items()} != mappings["rancher"]:
        raise SystemExit("Generated Rancher alert graphs differ from kosm.toml")


if __name__ == "__main__":
    main()
