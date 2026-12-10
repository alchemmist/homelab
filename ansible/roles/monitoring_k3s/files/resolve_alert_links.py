"""Resolve alert annotations into direct Grafana alert links.

Grafana builds an alert page URL from a JavaScript fingerprint of the Prometheus
rule that produced it, so `js_hash`, `query_fingerprint` and `rule_hash` must
match upstream byte for byte; they are pinned by golden tests and are not free to
be simplified. The probe reads only through `k3s kubectl` at fixed reviewed
paths, and refuses to emit a partial answer: an unresolved rule raises rather
than writing a dashboard that quietly lost its links.

Typing boundary decisions owned here: payloads arrive from the Kubernetes
and Grafana APIs as loosely shaped JSON, so a TypedDict per level keeps
`.get()` answers precise — a flat dict[str, object] would widen every lookup
to object, which then escapes into json.dumps, len and sorted; required keys
are only those this module indexes directly. Any of the four reviewed paths
may answer with any JSON shape, so the transport boundary (`Json`) widens to
`object` and the named readers cast once to the shape each call site is
documented to read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Final, TypedDict, cast
from urllib.parse import quote, urlencode

PROMETHEUS_PATH = (
    "/api/v1/namespaces/cattle-monitoring-system/services/http:thanos-query:9090/proxy/api/v1/rules"
)
RULE_RESOURCES_PATH = (
    "/apis/monitoring.coreos.com/v1/namespaces/cattle-monitoring-system/prometheusrules"
)
FORMAT_QUERY_PATH = PROMETHEUS_PATH.rsplit("/", 1)[0] + "/format_query"
GRAFANA_PATH = (
    "/api/v1/namespaces/cattle-monitoring-system/services/http:"
    "kube-prometheus-stack-grafana:80/proxy/api/frontend/settings"
)

Labels = dict[str, str]


class Rule(TypedDict, total=False):
    """One Prometheus rule as the rules API reports it."""

    name: str
    query: str
    type: str
    alert: str
    expr: str
    labels: Labels
    annotations: Labels


class Group(TypedDict, total=False):
    """One rule group, carrying the file it was loaded from."""

    file: str
    name: str
    rules: list[Rule]


class RulesData(TypedDict):
    """The rules payload body."""

    groups: list[Group]


class RulesResponse(TypedDict):
    """A rules query response envelope."""

    data: RulesData


class PanelTarget(TypedDict, total=False):
    """One dashboard query, of which only the expression is read."""

    expr: str


class Panel(TypedDict, total=False):
    """One dashboard panel; `panels` nests row panels."""

    id: int | str
    panels: list[Panel]
    targets: list[PanelTarget]


class Dashboard(TypedDict, total=False):
    """A dashboard document, of which only the panel tree is read."""

    panels: list[Panel]


class FeatureToggles(TypedDict, total=False):
    """Grafana feature toggles this probe honours."""

    alertingPrometheusRulesPrimary: bool


class Settings(TypedDict, total=False):
    """Grafana frontend settings, of which only the toggles are read."""

    featureToggles: FeatureToggles


class ResourceMeta(TypedDict):
    """Resource identity; the uid is part of the loaded file name."""

    namespace: str
    name: str
    uid: str


class RuleSpec(TypedDict, total=False):
    """A PrometheusRule spec."""

    groups: list[Group]


class Resource(TypedDict):
    """One PrometheusRule resource."""

    metadata: ResourceMeta
    spec: RuleSpec


class Resources(TypedDict):
    """A Kubernetes list of PrometheusRule resources."""

    items: list[Resource]


class FormatResponse(TypedDict):
    """One `format-query` response envelope."""

    status: str
    data: str


RuleRef = tuple[str, str, Rule]
Formatter = Callable[[str], str]
Link = dict[str, object]
PanelLinks = dict[str, list[Link]]
Identity = tuple[str, str, str, str]
Values = dict[str, PanelLinks]

Json = object

ALERT_TYPE: Final = "alerting"
UTF16_UNITS: Final = 2
KUBECTL_TIMEOUT: Final = 25
JS_MASK: Final = 0xFFFFFFFF
JS_LIMIT: Final = 0x80000000
JS_MODULUS: Final = 0x100000000
JS_SIGN_BOUNDARY: Final = 0x80000000
ALERT_SELECTOR: Final = re.compile(r"\bALERTS\s*\{([^}]*)\}")
ALERT_NAME: Final = re.compile(r'\balertname\s*(=~?)\s*"([^"\\]*)"')
RULE_IDENTIFIER: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def compact(value: object) -> str:
    """Render JSON the way Grafana's JavaScript fingerprints it."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def js_hash(value: str) -> int:
    """Reproduce the upstream 32-bit string fold over UTF-16 code units.

    UTF-16 little-endian rather than code points: an astral character is two
    units here, which is what makes the emoji golden pass. The wrap to a
    signed 32-bit integer matches JavaScript's arithmetic.
    """
    result = 0
    encoded = value.encode("utf-16-le", errors="surrogatepass")
    for index in range(0, len(encoded), UTF16_UNITS):
        result = (
            31 * result + int.from_bytes(encoded[index : index + UTF16_UNITS], "little")
        ) & 0xFFFFFFFF
    return result if result < JS_SIGN_BOUNDARY else result - JS_MODULUS


def query_fingerprint(query: str) -> str:
    """Canonicalise a PromQL expression so equivalent spellings collide."""
    query = "\n".join(
        line.strip() for line in re.sub(r"#[^\n]*", "", query).split("\n") if line.strip()
    )
    if len(query) > 1 and query.startswith("(") and query.endswith(")"):
        query = query[1:-1]
    query = re.sub(r"\s", "", query).replace('\\"', '"')
    query = re.sub(r"`([^`]*)`", r'"\1"', query)
    query = re.sub(r",(?=})", "", query).replace("{}", "")
    query = re.sub(r"""['"()\[\]\\`]""", "", query)
    return "".join(sorted(query, key=lambda char: char.encode("utf-16-be", errors="surrogatepass")))


def pairs_fingerprint(values: Mapping[str, object] | None) -> str:
    """Fingerprint a label or annotation map as sorted key/value pairs."""
    return compact(sorted((values or {}).items(), key=lambda item: item[0]))


def rule_hash(rule: Rule, *, primary: bool = False) -> str:
    """Fingerprint one loaded rule, optionally ignoring its query text.

    `primary` mirrors Grafana's alertingPrometheusRulesPrimary toggle: when it
    is on, the primary rule's own text is excluded, so a reformat cannot move
    the link a dashboard points at.
    """
    fingerprint = [
        rule["name"],
        ALERT_TYPE,
        "" if primary else query_fingerprint(rule["query"]),
        pairs_fingerprint(rule.get("annotations")),
        pairs_fingerprint(rule.get("labels")),
    ]
    return str(js_hash(compact(fingerprint)))


def rule_url(group: Group, rule: Rule, *, primary: bool = False) -> str:
    """Build the Grafana alert page path for one rule."""
    parts = [
        "pri",
        "Prometheus",
        group["file"],
        group["name"],
        rule["name"],
        rule_hash(rule, primary=primary),
    ]
    identifier = "$".join(
        part.replace("$", "_DOLLAR_").replace("/", "\x1f").replace("\\", "\x1e") for part in parts
    )
    return "/alerting/Prometheus/" + quote(identifier, safe="~!*'()") + "/view"


def panels(dashboard: Panel | Dashboard) -> Iterator[Panel]:
    """Walk a dashboard tree, yielding every panel at any nesting depth."""
    for panel in dashboard.get("panels", []):
        yield panel
        yield from panels(panel)


def panel_rules(panel: Panel, name_prefix: str = "") -> set[str]:
    """Collect the alert names one panel links to, ignoring non-ALERTS metrics.

    A regex selector whose alternatives are not plain identifiers (a wildcard
    or a template variable) cannot name rules, so it is skipped rather than
    guessed at. A literal selector with the same defect is an authoring mistake
    and raises instead.
    """
    result: set[str] = set()
    for target in panel.get("targets", []):
        for selector in re.findall(r"\bALERTS\s*\{([^}]*)\}", target.get("expr", "")):
            match = re.search(r'\balertname\s*(=~?)\s*"([^"\\]*)"', selector)
            if match:
                names = match.group(2).split("|")
                if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in names):
                    if match.group(1) == "=~":
                        continue
                    raise ValueError("Unsupported alert name selector: " + match.group(2))
                result.update(name for name in names if name.startswith(name_prefix))
    return result


def resolve(
    dashboard: Dashboard,
    response: RulesResponse,
    settings: Settings,
    values_key: str = "nodeAlertLinks",
    name_prefix: str = "",
) -> Values:
    """Map each alert panel to direct Grafana links for the rules it names.

    A panel whose rules are not all loaded raises rather than emitting a partial
    link list, because a dashboard that quietly lost a link is worse than a
    failed run: it still looks healthy.
    """
    groups = response["data"]["groups"]
    primary = settings.get("featureToggles", {}).get("alertingPrometheusRulesPrimary", False)
    available: dict[str, list[tuple[Group, Rule]]] = {}
    for group in groups:
        for rule in group.get("rules", []):
            if rule.get("type") == ALERT_TYPE:
                available.setdefault(rule["name"], []).append((group, rule))
    result: PanelLinks = {}
    for panel in panels(dashboard):
        names = panel_rules(panel, name_prefix)
        if not names:
            continue
        missing = names - available.keys()
        if missing:
            raise ValueError("Rules not loaded: " + ", ".join(sorted(missing)))
        links = []
        for name in sorted(names):
            for group, rule in available[name]:
                severity = rule.get("labels", {}).get("severity")
                links.append(
                    {
                        "title": name + (" · " + severity if severity else ""),
                        "url": rule_url(group, rule, primary=primary),
                        "targetBlank": False,
                    }
                )
        result[str(panel["id"])] = sorted(links, key=lambda link: (link["title"], link["url"]))
    if not result:
        msg = "Dashboard has no alert panels"
        raise ValueError(msg)
    return {values_key: result}


def expected_rules(
    dashboard: Dashboard,
    resources: Resources,
    formatter: Formatter,
    name_prefix: str = "",
) -> list[RuleRef]:
    """Build the rule set Prometheus must report, with expressions pre-formatted.

    Formatting shells out per distinct expression, so identical text is served
    from a cache; the same name prefix that scopes the panels scopes discovery,
    otherwise a filtered dashboard would demand rules it never references. Each
    aggregation entry is spelled as a typed Rule rather than an inline dict:
    the literal would otherwise infer its value type as the join of str and
    Labels, i.e. Collection[str], which cannot satisfy Rule.
    """
    names = set().union(*(panel_rules(panel, name_prefix) for panel in panels(dashboard)))
    expected = []
    cache = {}
    for resource in resources["items"]:
        metadata = resource["metadata"]
        suffix = metadata["namespace"] + "-" + metadata["name"] + "-" + metadata["uid"] + ".yaml"
        for group in resource["spec"].get("groups", []):
            for rule in group.get("rules", []):
                if rule.get("alert") not in names:
                    continue
                expression = str(rule["expr"])
                if expression not in cache:
                    cache[expression] = formatter(expression)
                entry: Rule = {
                    "name": rule["alert"],
                    "query": cache[expression],
                    "labels": rule.get("labels", Labels()),
                    "annotations": rule.get("annotations", Labels()),
                }
                expected.append((suffix, group["name"], entry))
    missing = names - {rule["name"] for _, _, rule in expected}
    if missing:
        raise ValueError(
            "Referenced rules have no Kubernetes definition: " + ", ".join(sorted(missing))
        )
    return expected


def require_convergence(response: RulesResponse, expected: list[RuleRef]) -> None:
    """Refuse to link a dashboard until Prometheus reports these exact rules.

    Identity includes the rule hash, so a stale expression, an edited annotation
    or a recreated rule resource (new UID, hence a new file name) all fail here
    rather than producing a link whose fingerprint no longer resolves.
    """
    actual = set()
    for group in response["data"]["groups"]:
        for rule in group.get("rules", []):
            if rule.get("type") == ALERT_TYPE:
                actual.add(
                    (
                        group["file"].rsplit("/", 1)[-1],
                        group["name"],
                        rule["name"],
                        rule_hash(rule),
                    )
                )
    missing = []
    for suffix, group_name, rule in expected:
        identity = (suffix, group_name, rule["name"], rule_hash(rule))
        if identity not in actual:
            missing.append(rule["name"])
    if missing:
        raise ValueError(
            "Prometheus has not loaded current rule definitions: " + ", ".join(sorted(set(missing)))
        )


def fetch(path: str) -> Json:
    """Read one reviewed Kubernetes API path, or format one PromQL expression.

    Both branches shell out to `k3s kubectl` with a fixed argv and no shell, and
    both clear K3S_CONFIG_FILE so an inherited operator kubeconfig cannot
    redirect the probe at another cluster. The format branch still needs
    --experimental, which the deployed promtool requires for `promql format`.
    """
    if "/format_query?" in path:
        from urllib.parse import parse_qs, urlsplit

        expression = parse_qs(urlsplit(path).query)["query"][0]
        result = subprocess.run(
            [
                "k3s",
                "kubectl",
                "--kubeconfig",
                "/etc/rancher/k3s/k3s.yaml",
                "-n",
                "cattle-monitoring-system",
                "exec",
                "prometheus-kube-prometheus-stack-prometheus-0",
                "-c",
                "prometheus",
                "--",
                "/bin/promtool",
                "--experimental",
                "promql",
                "format",
                expression,
            ],
            env=dict(os.environ, K3S_CONFIG_FILE="/dev/null"),
            capture_output=True,
            text=True,
            check=True,
            timeout=KUBECTL_TIMEOUT,
        )
        return {"status": "success", "data": result.stdout.strip()}
    env = dict(os.environ, K3S_CONFIG_FILE="/dev/null")
    completed = subprocess.run(
        [
            "k3s",
            "kubectl",
            "--kubeconfig",
            "/etc/rancher/k3s/k3s.yaml",
            "get",
            "--raw",
            path,
            "--request-timeout=20s",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=KUBECTL_TIMEOUT,
    )
    return json.loads(completed.stdout)


def read_rule_resources() -> Resources:
    """Read the PrometheusRule resources that define the referenced alerts."""
    return cast("Resources", fetch(RULE_RESOURCES_PATH))


def read_loaded_rules() -> RulesResponse:
    """Read the rules Prometheus currently reports as loaded."""
    return cast("RulesResponse", fetch(PROMETHEUS_PATH))


def read_grafana_settings() -> Settings:
    """Read the Grafana frontend settings that carry the feature toggles."""
    return cast("Settings", fetch(GRAFANA_PATH))


def read_format_response(path: str) -> FormatResponse:
    """Read one `format-query` response envelope."""
    return cast("FormatResponse", fetch(path))


def read_formatted_query(expression: str) -> str:
    """Format one PromQL expression and return the formatted text."""
    response = read_format_response(FORMAT_QUERY_PATH + "?" + urlencode({"query": expression}))
    return response["data"]


def main() -> None:
    """Resolve alert links for one dashboard and write the Helm values fragment.

    Discovery, convergence and resolution retry together until the deadline, and
    the rules are re-read each round, so a Prometheus that has not yet loaded a
    just applied rule is a retry rather than a failure. The answer is written
    through a temporary file in the destination directory and renamed into place,
    so a reader never observes a half-written values file.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--dashboard", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--values-key", default="nodeAlertLinks")
    parser.add_argument("--alert-name-prefix", default="")
    args = parser.parse_args()
    dashboard: Dashboard = json.loads(Path(args.dashboard).read_text())
    deadline = time.monotonic() + args.timeout
    expected: list[RuleRef] | None = None
    result: Values
    while True:
        try:
            if expected is None:
                expected = expected_rules(
                    dashboard,
                    read_rule_resources(),
                    read_formatted_query,
                    args.alert_name_prefix,
                )
            response = read_loaded_rules()
            require_convergence(response, expected)
            result = resolve(
                dashboard,
                response,
                read_grafana_settings(),
                args.values_key,
                args.alert_name_prefix,
            )
            break
        except (ValueError, subprocess.SubprocessError) as error:
            if time.monotonic() >= deadline:
                raise SystemExit("Could not resolve Grafana alert links: " + str(error)) from error
            time.sleep(min(5, max(0, deadline - time.monotonic())))
    output = Path(args.output)
    fd, temporary = tempfile.mkstemp(prefix=output.name + ".", dir=output.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(compact(result) + "\n")
        Path(temporary).replace(output)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print("Resolved alert links for " + str(len(result[args.values_key])) + " panels")


if __name__ == "__main__":
    main()
