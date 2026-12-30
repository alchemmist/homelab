"""Tests for the public DNS zone management script."""

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ansible/scripts" / "public_dns_zone.py"
spec = importlib.util.spec_from_file_location("public_dns_zone", SCRIPT)
zone = importlib.util.module_from_spec(cast("importlib.machinery.ModuleSpec", spec))
cast(
    "importlib.machinery.SourceFileLoader",
    cast("importlib.machinery.ModuleSpec", spec).loader,
).exec_module(zone)
MONORI_RECHECK_SECONDS = 3.5


@pytest.mark.parametrize(
    ("home", "vps"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_stage_addresses_do_not_inherit_public_failover(*, home: bool, vps: bool) -> None:
    """Serve the exact stage names on HOME only, never on a production fallback."""
    records = zone.render(1, home_up=home, vps_up=vps).splitlines()
    for owner in ("dev.monori", "prestable.monori"):
        assert [line for line in records if line.startswith(owner + " ")] == [
            f"{owner} IN A {zone.HOME}"
        ]
        assert owner not in zone.SELF_IP_OWNERS


def test_both_entrances_stay_published_while_both_are_healthy() -> None:
    text = zone.render(1, home_up=True, vps_up=True)
    assert text.count(f"chat IN A {zone.HOME}") == 1
    assert text.count(f"chat IN A {zone.VPS}") == 1
    assert f"mail IN A {zone.HOME}" in text
    assert f"mail IN A {zone.VPS}" not in text


def test_home_failure_leaves_only_the_vps_on_failover_names() -> None:
    text = zone.render(2, home_up=False, vps_up=True)
    assert f"llm IN A {zone.VPS}" in text
    assert f"llm IN A {zone.HOME}" not in text
    assert f"ns1 IN A {zone.HOME}" in text
    assert f"sync IN A {zone.HOME}" in text


def test_netbird_and_existing_bot_survive_renderer_deploys_and_follow_health() -> None:
    for home_up, vps_up in [(True, True), (False, True), (True, False), (False, False)]:
        text = zone.render(3, home_up=home_up, vps_up=vps_up)
        expected = zone.healthy_addresses(home_up=home_up, vps_up=vps_up)
        for name in ["netbird.socrat", "bot.socrat"]:
            for address in [zone.HOME, zone.VPS]:
                assert (f"{name} IN A {address}" in text) == (address in expected)
    assert zone.FAILOVER.count("netbird.socrat") == 1


def test_independent_vps_relay_never_points_to_home() -> None:
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        text = zone.render(4, home_up=home, vps_up=vps)
        assert f"netbird-relay-vps.socrat IN A {zone.VPS}" in text
        assert f"netbird-relay-vps.socrat IN A {zone.HOME}" not in text


def test_total_probe_failure_keeps_both_addresses() -> None:
    assert zone.healthy_addresses(home_up=False, vps_up=False) == [zone.HOME, zone.VPS]


def _reviewed_openhands_addition(lines: list[str], addresses: list[str]) -> list[str]:
    """Validate the entire reviewed additive delta, retaining all unrelated lines."""
    prefix = "openhands.socrat IN A "
    assert [line for line in lines if line.startswith(prefix)] == [
        prefix + address for address in addresses
    ]
    return [line for line in lines if not line.startswith(prefix)]


@pytest.mark.parametrize(
    "records",
    [
        [],
        ["192.0.2.1"],
        ["192.0.2.1", "203.0.113.1"],
        ["192.0.2.1", "192.0.2.2", "192.0.2.2"],
    ],
)
def test_reviewed_addition_refuses_missing_wrong_or_duplicate_records(
    records: list[str],
) -> None:
    """The new name cannot be excluded from history until its exact full delta passes."""
    lines = ["openhands.socrat IN A " + address for address in records]
    with pytest.raises(AssertionError):
        _reviewed_openhands_addition(lines, ["192.0.2.1", "192.0.2.2"])


def test_rustfs_names_additive_without_changes_to_existing_records() -> None:
    """New records are additive; the historical fixture is normalized for approved moves.

    The additive-name contract is independent of the approved VPS IP
    migration, so only that address is normalized in the historical
    fixture. The independently approved VPN-only Moscow cutover removed
    only the two numbered public owners and the retired "vpn" name; the
    independently approved concurrent SPI DNS addition is also
    historical-fixture scope. The exact reviewed new records are
    required before the unchanged-record comparison; monori alone has a
    separately tested primary/standby publication policy.
    """
    import subprocess

    original = subprocess.check_output(
        ["git", "show", "cde1027:scripts/public_dns_zone.py"], text=True
    )
    prior = ModuleType("prior_public_dns_zone").__dict__
    exec(compile(original, "prior_public_dns_zone.py", "exec"), prior)
    prior["VPS"] = zone.VPS
    prior["STATIC_A"]["netbird-relay-vps.socrat"] = [zone.VPS]
    for numbered in ("0.socrat", "1.socrat"):
        prior["FAILOVER"].remove(numbered)
        assert numbered not in zone.SELF_IP_OWNERS
        assert numbered not in zone.STATIC_A
    prior["FAILOVER"].remove("vpn")
    prior["STATIC_A"]["vpn"] = ["91.189.82.238"]
    for home, vps in [(True, True), (False, True), (True, False), (False, False)]:
        new = zone.render(123, home_up=home, vps_up=vps).splitlines()
        new = _reviewed_openhands_addition(new, zone.healthy_addresses(home_up=home, vps_up=vps))
        for tier in ("common", "critical"):
            rabbit = f"rabbitmq.{tier}.socrat IN A "
            assert [r for r in new if r.startswith(rabbit)] == [rabbit + zone.HOME]
            new = [r for r in new if not r.startswith(rabbit)]
        for stage in ("dev", "prestable"):
            record = f"{stage}.monori IN A {zone.HOME}"
            assert new.count(record) == 1
            new.remove(record)
        mariadb_prefix = "mariadb.socrat IN A "
        assert [r for r in new if r.startswith(mariadb_prefix)] == [mariadb_prefix + zone.HOME]
        new = [r for r in new if not r.startswith(mariadb_prefix)]
        compute_prefix = "compute.socrat IN A "
        assert [r for r in new if r.startswith(compute_prefix)] == [compute_prefix + zone.HOME]
        new = [r for r in new if not r.startswith(compute_prefix)]
        redis_prefix = "redis.socrat IN A "
        assert [r for r in new if r.startswith(redis_prefix)] == [redis_prefix + zone.HOME]
        new = [r for r in new if not r.startswith(redis_prefix)]
        prefix = "pg.socrat IN A "
        assert [r for r in new if r.startswith(prefix)] == [prefix + zone.HOME]
        new = [r for r in new if not r.startswith(prefix)]
        names = (
            "rustfs.socrat IN A ",
            "spi-evidence.socrat IN A ",
            "kuma.socrat IN A ",
            "tv IN A ",
            "spi.socrat IN A ",
            "wishlist IN A ",
            "venice.socrat IN A ",
            "password.socrat IN A ",
        )
        historical = prior["render"](123, home, vps).splitlines()
        assert [x for x in new if x.startswith("monori IN A ")] == [
            "monori IN A " + ip for ip in zone.monori_addresses(home_ok=home, moscow_ok=True)
        ]
        assert [
            line
            for line in new
            if not line.startswith((*names, "monori IN A ", "lms IN A ", "auth.socrat IN A "))
            and line not in ("@ IN NS ns3.alchemmist.xyz.", "ns3 IN A 91.189.82.238")
        ] == [
            x
            for x in historical
            if not x.startswith(("monori IN A ", "lms IN A ", "auth.socrat IN A "))
        ]
        for name in ("rustfs.socrat", "spi-evidence.socrat"):
            for address in zone.healthy_addresses(home_up=home, vps_up=vps):
                assert new.count(f"{name} IN A {address}") == 1


def test_current_vps_address_after_provider_migration() -> None:
    assert zone.VPS == "109.120.141.60"


def test_kuma_administration_name_follows_both_reviewed_entrances() -> None:
    for home, vps in [(True, True), (False, True), (True, False), (False, False)]:
        text = zone.render(7, home_up=home, vps_up=vps)
        for ip in [zone.HOME, zone.VPS]:
            assert (f"kuma.socrat IN A {ip}" in text) == (
                ip in zone.healthy_addresses(home_up=home, vps_up=vps)
            )


def test_retired_tv_alias_is_not_rendered() -> None:
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        assert "tv IN A " not in zone.render(8, home_up=home, vps_up=vps)


def test_vpn_has_only_moscow_even_when_original_entrances_fail() -> None:
    assert "vpn" not in zone.FAILOVER
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        lines = zone.render(123, home_up=home, vps_up=vps).splitlines()
        assert [line for line in lines if line.startswith("vpn IN A ")] == [
            "vpn IN A 91.189.82.238"
        ]
        assert "ns1 IN A 109.173.40.247" in lines
        assert "ns2 IN A 109.120.141.60" in lines


@pytest.mark.parametrize(
    ("home", "moscow", "ips"),
    [
        (True, True, [zone.HOME, zone.MOSCOW]),
        (True, False, [zone.HOME]),
        (False, True, [zone.MOSCOW]),
        (False, False, [zone.HOME, zone.MOSCOW]),
    ],
)
def test_monori_https_selection_is_scoped(*, home: bool, moscow: bool, ips: "list[str]") -> None:
    lines = zone.render(123, home_up=True, vps_up=True, monori_health=(home, moscow)).splitlines()
    assert [x for x in lines if x.startswith("monori IN A ")] == ["monori IN A " + ip for ip in ips]
    assert [x for x in lines if x.startswith("lms IN A ")] == ["lms IN A " + zone.HOME]


@pytest.mark.parametrize(
    ("rc", "status", "healthy"),
    [(0, "200", True), (0, "503", False), (60, "000", False)],
)
def test_monori_https_requires_verified_exchange(
    monkeypatch: pytest.MonkeyPatch, *, rc: int, status: str, healthy: bool
) -> None:
    import subprocess

    def run(argv: "list[str]", **kwargs: object) -> "subprocess.CompletedProcess[str]":
        assert argv[argv.index("--resolve") + 1] == "monori.alchemmist.xyz:8443:127.0.0.1"
        assert argv[-1] == "https://monori.alchemmist.xyz:8443/"
        assert argv[argv.index("--max-time") + 1] == "3"
        assert "--insecure" not in argv
        assert "-k" not in argv
        assert kwargs["timeout"] == MONORI_RECHECK_SECONDS
        return subprocess.CompletedProcess(argv, rc, stdout=status)

    monkeypatch.setattr(zone.subprocess, "run", run)
    assert zone.monori_https("127.0.0.1", 8443, 3) is healthy


@pytest.mark.parametrize(
    ("home", "vps"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_existing_production_oidc_pair_preserved(*, home: bool, vps: bool) -> None:
    lines = zone.render(123, home_up=home, vps_up=vps).splitlines()
    for name in ("lms", "auth.socrat"):
        prefix = name + " IN A "
        assert [x for x in lines if x.startswith(prefix)] == [
            prefix + ip
            for ip in ([zone.HOME] if home else zone.healthy_addresses(home_up=home, vps_up=vps))
        ]


def test_disposable_moscow_record_preserves_every_working_rrset() -> None:
    from itertools import product

    for home, nl, mhome, moscow in product((False, True), repeat=4):
        for enabled in (False, True):
            kwargs = {"monori_health": (mhome, moscow)}
            baseline = zone.render(123, home_up=home, vps_up=nl, **kwargs)
            rendered = zone.render(123, home_up=home, vps_up=nl, **kwargs, moscow_canary=enabled)
            assert "ingress-canary-moscow" not in baseline
            assert rendered == baseline + (
                "ingress-canary-moscow IN A 91.189.82.238\n" if enabled else ""
            )
    with pytest.raises(ValueError, match="Canary owner already exists"):
        zone.render(
            123,
            home_up=True,
            vps_up=True,
            web_answers={"ingress-canary-moscow": zone.HOME},
            moscow_canary=True,
        )


def test_site_cohort_matches_managed_catalog_and_reverses_without_neighbor_changes() -> None:
    import yaml

    catalog = yaml.safe_load((SCRIPT.parents[2] / "deploy/public-web/entrances.yaml").read_text())
    expected = {
        "@" if h == "alchemmist.xyz" else h.removesuffix(".alchemmist.xyz")
        for names in catalog["hosts"].values()
        for h, row in names.items()
        if row.get("route", "web") == "web" and row["dns"] == "managed"
    }
    assert expected == zone.SELF_IP_OWNERS
    for node, ip in zone.SELF_IP_BY_NODE.items():
        for owners in [{"monori"}, expected]:
            for home, nl in [
                (False, False),
                (False, True),
                (True, False),
                (True, True),
            ]:
                baseline = zone.render(123, home_up=home, vps_up=nl)
                candidate = zone.render(
                    123,
                    home_up=home,
                    vps_up=nl,
                    web_answers=zone.local_web_answers(",".join(sorted(owners)), node),
                )

                def untouched(
                    text: str, *, owners: "frozenset[str]" = frozenset(owners)
                ) -> "list[str]":
                    return [
                        line
                        for line in text.splitlines()
                        if not (line.split()[0] in owners and line.split()[1:3] == ["IN", "A"])
                    ]

                assert untouched(candidate) == untouched(baseline)
                assert sorted(
                    line
                    for line in candidate.splitlines()
                    if line.split()[0] in owners and line.split()[1:3] == ["IN", "A"]
                ) == sorted(f"{owner} IN A {ip}" for owner in owners)
                assert (
                    zone.render(
                        123, home_up=home, vps_up=nl, web_answers=zone.local_web_answers("", node)
                    )
                    == baseline
                )
    for owner_names, node in [
        ("vpn", "socrat-4"),
        ("monori,monori", "socrat-0"),
        ("*", "socrat-0"),
    ]:
        with pytest.raises(ValueError, match="Invalid unmanaged/duplicate public web owner"):
            zone.local_web_answers(owner_names, node)
    with pytest.raises(ValueError, match="Invalid public web authority"):
        zone.local_web_answers("monori", "socrat-3")


def test_kosm_wildcard_requires_managed_decision() -> None:
    """Only a successful or retained managed decision can publish the wildcard."""
    wildcard = "*.kosm.socrat"
    cohort = f"www,{wildcard}"
    assert zone.managed_web_owners(cohort) == ["www", wildcard]
    local = zone.local_web_answers(cohort, "socrat-0")
    assert local == {"www": zone.HOME}
    fallback = zone.render(123, home_up=True, vps_up=True, web_answers=local)
    assert f"{wildcard} IN A" not in fallback

    managed = {**local, wildcard: zone.MOSCOW}
    rendered = zone.render(123, home_up=True, vps_up=True, web_answers=managed)
    assert rendered.replace(f"{wildcard} IN A {zone.MOSCOW}\n", "") == fallback
    assert rendered.count(f"{wildcard} IN A ") == 1


def test_kosm_wildcard_probes_api_canary(monkeypatch: pytest.MonkeyPatch) -> None:
    """The selector tests a real TLS/HTTP hostname before publishing the wildcard."""
    from tools.public_web_dns import round as priority

    attempted: list[tuple[str, str]] = []

    def probe(host: str, ip: str) -> str:
        attempted.append((host, ip))
        return "matched" if ip == priority.SITES["moscow"] else "tls-verification-failed"

    monkeypatch.setattr(priority, "check", probe)
    assert priority.choose("*.kosm.socrat") == ("*.kosm.socrat", "moscow")
    assert attempted == [
        ("api.kosm.socrat.alchemmist.xyz", priority.SITES["home"]),
        ("api.kosm.socrat.alchemmist.xyz", priority.SITES["moscow"]),
        ("canary.kosm.socrat.alchemmist.xyz", priority.SITES["moscow"]),
    ]


def test_kosm_wildcard_retains_verified_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cold start stays unpublished and corrupt caches cannot remove an active record."""
    import subprocess

    from tools.public_web_dns import fetch

    monkeypatch.setattr(fetch, "Path", lambda *_args: tmp_path)
    wildcard = "*.kosm.socrat"
    owners = ["www", wildcard]
    local = {"www": zone.HOME}

    def unavailable(*_args: object, **_kwargs: object) -> bytes:
        timeout_cmd = "ssh"
        raise subprocess.TimeoutExpired(timeout_cmd, 4)

    monkeypatch.setattr(subprocess, "check_output", unavailable)
    assert fetch.answers(local, owners) == local

    raw = b'{"www":"home","*.kosm.socrat":"moscow"}'
    monkeypatch.setattr(subprocess, "check_output", lambda *_args, **_kwargs: raw)
    expected = {"www": zone.HOME, wildcard: zone.MOSCOW}
    assert fetch.answers(local, owners) == expected

    monkeypatch.setattr(subprocess, "check_output", unavailable)
    (tmp_path / "sites.json").write_text("corrupt")
    assert fetch.answers(local, owners) == expected
    (tmp_path / "last-verified-sites.json").write_text("corrupt")
    with pytest.raises(ValueError, match="retaining the existing zone"):
        fetch.answers(local, owners)


def test_refresh_timer_and_manual_invocation_use_the_same_reviewed_cohort() -> None:
    import shlex

    from jinja2 import Environment, StrictUndefined

    template = (
        SCRIPT.parents[1] / "roles/public_authoritative_dns/templates/public-dns-refresh.sh.j2"
    ).read_text()
    env = Environment(undefined=StrictUndefined, trim_blocks=True, autoescape=True)
    env.filters["quote"] = shlex.quote
    params = {
        "inventory_hostname": "socrat-2",
        "public_dns_moscow_canary": False,
        "public_dns_vps_address": zone.VPS,
        "public_dns_home_address": zone.HOME,
    }
    render = env.from_string(template).render
    baseline = render(**params)
    assert "PUBLIC_DNS_SELF_IP_OWNERS" not in baseline
    assert baseline == render(**params, public_dns_self_ip_owners=[])
    selected = render(**params, public_dns_self_ip_owners=["www", "@", "monori"])
    assignment = "export PUBLIC_DNS_SELF_IP_OWNERS=@,monori,www\n"
    assert selected.count(assignment) == 1
    assert selected.replace(assignment, "") == baseline
    for node, ip in zone.SELF_IP_BY_NODE.items():
        assert zone.local_web_answers("@,monori,www", node) == dict.fromkeys(
            ("@", "monori", "www"), ip
        )


def test_published_inventory_cohort_has_only_the_four_authority_writers() -> None:
    import yaml

    inventory = SCRIPT.parents[1] / "inventory"
    groups = yaml.safe_load((inventory / "hosts.yml").read_text())["all"]["children"]
    assert set(groups["public_zone_writers"]["hosts"]) == set(zone.SELF_IP_BY_NODE)
    variables = yaml.safe_load((inventory / "group_vars/public_zone_writers.yml").read_text())
    cohort = sorted(zone.SELF_IP_OWNERS | {zone.KOSM_WILDCARD})
    assert variables["public_dns_self_ip_owners"] == cohort


@pytest.mark.parametrize("node", ["socrat-0", "socrat-1", "socrat-2", "socrat-4"])
@pytest.mark.parametrize(
    ("home", "vps"), [(False, False), (False, True), (True, False), (True, True)]
)
def test_numbered_owners_and_validation_stay_retired(*, node: str, home: bool, vps: bool) -> None:
    answers = zone.local_web_answers("sync.socrat", node)
    text = zone.render(1, home_up=home, vps_up=vps, web_answers=answers)
    assert "sync-validation" not in text
    owners = {line.split()[0] for line in text.splitlines() if line.strip()}
    for number in (0, 1):
        assert f"{number}.socrat" not in owners
        assert f"_acme-challenge.{number}.socrat" not in owners
