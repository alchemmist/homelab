"""Prepare (never publish) the narrow HOME HTTPS relay delta for 3x-ui."""

import copy


SITES = (
    "wishlist.alchemmist.xyz",
    "monori.alchemmist.xyz",
    "auth.socrat.alchemmist.xyz",
)
INBOUNDS = {32053: ("in-443-tcp", "vless"), 32087: ("in-10443-tcp", "trojan")}
EDGE = "socrat-home-https-via-msk"
BASE_RULES = [
    {"type": "field", "inboundTag": ["api"], "outboundTag": "api"},
    {"type": "field", "ip": ["geoip:private"], "outboundTag": "blocked"},
]


def prepare(template, runtime):
    """Return a new panel template; reject drift instead of merging unknown routes."""
    routing = {"domainStrategy": "AsIs", "rules": BASE_RULES}
    if template.get("routing") != routing or runtime.get("routing") != routing:
        raise ValueError("ROUTING_PREIMAGE_MISMATCH")
    outs = template.get("outbounds", [])
    if runtime.get("outbounds") != outs or [
        (o["tag"], o["protocol"]) for o in outs
    ] != [("direct", "freedom"), ("blocked", "blackhole")]:
        raise ValueError("OUTBOUND_PREIMAGE_MISMATCH")
    for port, (tag, protocol) in INBOUNDS.items():
        found = [
            i
            for i in runtime["inbounds"]
            if i.get("port") == port or i.get("tag") == tag
        ]
        if len(found) != 1 or (
            found[0]["port"],
            found[0]["tag"],
            found[0]["protocol"],
        ) != (port, tag, protocol):
            raise ValueError("INBOUND_PREIMAGE_MISMATCH")
    new = copy.deepcopy(template)
    new["outbounds"].append(
        {
            "tag": EDGE,
            "protocol": "freedom",
            "settings": {
                "redirect": "10.250.0.40:19449",
                "finalRules": [
                    {
                        "action": "allow",
                        "network": "tcp",
                        "ip": ["10.250.0.40/32"],
                        "port": "19449",
                    },
                    {"action": "block"},
                ],
            },
        }
    )
    for kind, values in (
        ("domain", ["full:" + h for h in SITES]),
        ("ip", ["109.173.40.247/32"]),
    ):
        new["routing"]["rules"].append(
            {
                "type": "field",
                "ruleTag": EDGE + "-" + kind,
                "network": "tcp",
                "port": "443",
                "inboundTag": [tag for tag, _ in INBOUNDS.values()],
                kind: values,
                "outboundTag": EDGE,
            }
        )
    return new
