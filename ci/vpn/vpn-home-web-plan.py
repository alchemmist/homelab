"""Prepare (never publish) the narrow HOME HTTPS relay delta for 3x-ui."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


class Rule(TypedDict, total=False):
    """Fields copied or appended by the relay planner."""

    type: str
    ruleTag: str
    network: str
    port: str
    inboundTag: list[str]
    domain: list[str]
    ip: list[str]
    outboundTag: str


class Routing(TypedDict):
    """Panel routing block, preserved except for the two reviewed rules."""

    domainStrategy: str
    rules: list[Rule]


class Inbound(TypedDict, total=False):
    """Inbound identity, transport and optional local binding."""

    port: int
    tag: str
    protocol: str
    listen: str
    streamSettings: dict[str, str | None]


class Snapshot(TypedDict, total=False):
    """Panel or live snapshot; unrelated keys survive the deep copy."""

    routing: Routing
    outbounds: list[dict[str, object]]
    inbounds: list[Inbound]


SITES = (
    "wishlist.alchemmist.xyz",
    "monori.alchemmist.xyz",
    "auth.socrat.alchemmist.xyz",
)
INBOUNDS = {32053: ("in-443-tcp", "vless"), 32087: ("in-10443-tcp", "trojan")}
EDGE = "socrat-home-https-via-msk"
BASE_RULES: list[Rule] = [
    {"type": "field", "inboundTag": ["api"], "outboundTag": "api"},
    {"type": "field", "ip": ["geoip:private"], "outboundTag": "blocked"},
]


def prepare(template: Snapshot, runtime: Snapshot) -> Snapshot:
    """Return a new panel template; reject drift instead of merging unknown routes."""
    routing = {"domainStrategy": "AsIs", "rules": BASE_RULES}
    if template.get("routing") != routing or runtime.get("routing") != routing:
        message = "ROUTING_PREIMAGE_MISMATCH"
        raise ValueError(message)
    outs = template.get("outbounds", [])
    if runtime.get("outbounds") != outs or [(o["tag"], o["protocol"]) for o in outs] != [
        ("direct", "freedom"),
        ("blocked", "blackhole"),
    ]:
        message = "OUTBOUND_PREIMAGE_MISMATCH"
        raise ValueError(message)
    for port, (tag, protocol) in INBOUNDS.items():
        found = [i for i in runtime["inbounds"] if i.get("port") == port or i.get("tag") == tag]
        if len(found) != 1 or (
            found[0]["port"],
            found[0]["tag"],
            found[0]["protocol"],
        ) != (port, tag, protocol):
            message = "INBOUND_PREIMAGE_MISMATCH"
            raise ValueError(message)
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
        rule: Rule = {
            "type": "field",
            "ruleTag": EDGE + "-" + kind,
            "network": "tcp",
            "port": "443",
            "inboundTag": [tag for tag, _ in INBOUNDS.values()],
        }
        if kind == "domain":
            rule["domain"] = values
        else:
            rule["ip"] = values
        rule["outboundTag"] = EDGE
        new["routing"]["rules"].append(rule)
    return new


HOME_AUTHORITIES = (
    "alchemmist.xyz",
    "antropophag.ru",
    "argocd.socrat.alchemmist.xyz",
    "auth.socrat.alchemmist.xyz",
    "bot.socrat.alchemmist.xyz",
    "canary.kosm.socrat.alchemmist.xyz",
    "cats.alchemmist.xyz",
    "chat.alchemmist.xyz",
    "fq.alchemmist.xyz",
    "grafana-mcp.socrat.alchemmist.xyz",
    "grafana.socrat.alchemmist.xyz",
    "harbor.socrat.alchemmist.xyz",
    "img.alchemmist.xyz",
    "api.kosm.socrat.alchemmist.xyz",
    "kuma.socrat.alchemmist.xyz",
    "litellm.socrat.alchemmist.xyz",
    "llm.alchemmist.xyz",
    "llm.socrat.alchemmist.xyz",
    "lms.alchemmist.xyz",
    "mariadb.socrat.alchemmist.xyz",
    "monori.alchemmist.xyz",
    "n8n.socrat.alchemmist.xyz",
    "netbird.socrat.alchemmist.xyz",
    "openhands.socrat.alchemmist.xyz",
    "pg.socrat.alchemmist.xyz",
    "pr-agent.socrat.alchemmist.xyz",
    "rancher.socrat.alchemmist.xyz",
    "redis.socrat.alchemmist.xyz",
    "remark42.alchemmist.xyz",
    "rustfs.socrat.alchemmist.xyz",
    "search.socrat.alchemmist.xyz",
    "socrat.alchemmist.xyz",
    "spi-evidence.socrat.alchemmist.xyz",
    "spi.socrat.alchemmist.xyz",
    "status.alchemmist.xyz",
    "sync.socrat.alchemmist.xyz",
    "tavrik.antropophag.ru",
    "umami.alchemmist.xyz",
    "venice.socrat.alchemmist.xyz",
    "wiki.socrat.alchemmist.xyz",
    "wishlist.alchemmist.xyz",
    "www.alchemmist.xyz",
    "www.antropophag.ru",
)


def expand_domains(
    template: Snapshot, runtime: Snapshot, answers: Mapping[str, Sequence[str]]
) -> Snapshot:
    """Expand only the exact domain list from the accepted two-inbound postimage."""
    if set(answers) != set(HOME_AUTHORITIES) or any(
        set(values) != {"109.173.40.247"} for values in answers.values()
    ):
        message = "HOME_DNS_MISMATCH"
        raise ValueError(message)
    return _expanded_template(template, runtime)


def _expanded_template(template: Snapshot, runtime: Snapshot) -> Snapshot:
    """Reconstruct the only allowed expansion without performing DNS admission."""
    before = copy.deepcopy(template)
    before["routing"]["rules"] = before["routing"]["rules"][:-2]
    before["outbounds"] = before["outbounds"][:-1]
    expected = prepare(
        before,
        {**runtime, "routing": before["routing"], "outbounds": before["outbounds"]},
    )
    if template != expected or (
        runtime.get("outbounds") != expected["outbounds"]
        or runtime.get("routing") != expected["routing"]
    ):
        message = "POSTIMAGE_MISMATCH"
        raise ValueError(message)
    expected["routing"]["rules"][-2]["domain"] = ["full:" + h for h in HOME_AUTHORITIES]
    return expected


def withdraw_domains(preimage: Snapshot, current: Snapshot, runtime: Snapshot) -> Snapshot:
    """Prepare withdrawal only from the exact published expansion, not a stale backup."""
    expected = _expanded_template(
        preimage,
        {**runtime, "routing": preimage["routing"], "outbounds": preimage["outbounds"]},
    )
    if current != expected or (
        runtime.get("outbounds") != expected["outbounds"]
        or runtime.get("routing") != expected["routing"]
    ):
        message = "WITHDRAWAL_POSTIMAGE_MISMATCH"
        raise ValueError(message)
    result = copy.deepcopy(current)
    result["routing"]["rules"][-2]["domain"] = list(preimage["routing"]["rules"][-2]["domain"])
    return result


PROFILE_INPUTS = (
    (32083, "in-8443-tcp", "vless", "xhttp"),
    (32084, "in-48702-tcp", "vless", "grpc"),
    (32085, "in-51822-udp", "wireguard", None),
    (65110, "amneziawg-51821", "socks", None),
)


def expand_profiles(
    template: Snapshot, runtime: Snapshot, answers: Mapping[str, Sequence[str]]
) -> Snapshot:
    """Select decrypted HOME TCP/443 on the remaining four reviewed routing inputs."""
    old = copy.deepcopy(template)
    old["routing"]["rules"][-2]["domain"] = ["full:" + h for h in SITES]
    expected = expand_domains(old, {**runtime, "routing": old["routing"]}, answers)
    if template != expected or runtime.get("routing") != expected["routing"]:
        message = "PROFILE_POSTIMAGE_MISMATCH"
        raise ValueError(message)
    for port, tag, protocol, network in PROFILE_INPUTS:
        matches = [i for i in runtime["inbounds"] if i.get("port") == port or i.get("tag") == tag]
        if len(matches) != 1:
            message = "PROFILE_INPUT_MISMATCH"
            raise ValueError(message)
        i = matches[0]
        if (
            i.get("port"),
            i.get("tag"),
            i.get("protocol"),
            i.get("streamSettings", {}).get("network"),
        ) != (port, tag, protocol, network):
            message = "PROFILE_INPUT_MISMATCH"
            raise ValueError(message)
        if protocol == "socks" and i.get("listen") != "127.0.0.1":
            message = "PROFILE_BRIDGE_MISMATCH"
            raise ValueError(message)
        for rule in expected["routing"]["rules"][-2:]:
            rule["inboundTag"].append(tag)
    return expected
