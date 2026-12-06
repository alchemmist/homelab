# Typed surface of the sibling dashboard_descriptions helper: the Rancher
# playbook copies ansible/files/dashboard_descriptions.py beside the renderer
# at deploy time, so the import only resolves inside that staging directory.

def apply_descriptions(
    dashboard: dict[str, object], descriptions: dict[str, object] | None = ...
) -> None: ...
