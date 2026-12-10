"""Print a snapshot of private Syncthing certificate, devices, and folders."""

import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def device_ids(config: ET.Element) -> list[str]:
    """Return device ids, refusing an element without the identifying attribute."""
    ids = []
    for device in config.findall("device"):
        ident = device.get("id")
        if ident is None:
            message = "device element without id"
            raise ValueError(message)
        ids.append(ident)
    return ids


root = Path(sys.argv[1])
config = ET.parse(root / "config.xml").getroot()
snapshot = {
    "certificate": hashlib.sha256((root / "cert.pem").read_bytes()).hexdigest(),
    "devices": sorted(device_ids(config)),
    "folders": sorted(
        (
            folder.get("id"),
            folder.get("path"),
            folder.get("paused") or folder.findtext("paused", "false"),
        )
        for folder in config.findall("folder")
    ),
}
print(json.dumps(snapshot, sort_keys=True))
