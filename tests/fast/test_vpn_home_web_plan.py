import copy
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
plan = runpy.run_path(str(ROOT / "ci/vpn/vpn-home-web-plan.py"))


def inputs():
    template = {
        "routing": {
            "domainStrategy": "AsIs",
            "rules": copy.deepcopy(plan["BASE_RULES"]),
        },
        "outbounds": [
            {"tag": "direct", "protocol": "freedom"},
            {"tag": "blocked", "protocol": "blackhole"},
        ],
        "log": {"loglevel": "warning"},
    }
    runtime = copy.deepcopy(template)
    runtime["inbounds"] = [
        dict(port=p, tag=t, protocol=k) for p, (t, k) in plan["INBOUNDS"].items()
    ]
    return template, runtime


def test_exact_additions_leave_baseline_intact():
    t, r = inputs()
    old = copy.deepcopy(t)
    new = plan["prepare"](t, r)
    assert t == old and new["log"] == old["log"]
    assert new["outbounds"][:-1] == t["outbounds"]
    assert new["routing"]["rules"][:-2] == t["routing"]["rules"]
    domains, ip = new["routing"]["rules"][-2:]
    assert domains["domain"] == [
        "full:wishlist.alchemmist.xyz",
        "full:monori.alchemmist.xyz",
        "full:auth.socrat.alchemmist.xyz",
    ]
    assert ip["ip"] == ["109.173.40.247/32"]
    for rule in (domains, ip):
        assert (rule["inboundTag"], rule["network"], rule["port"]) == (
            ["in-443-tcp", "in-10443-tcp"],
            "tcp",
            "443",
        )
    assert new["outbounds"][-1]["settings"]["finalRules"][-1] == {"action": "block"}


@pytest.mark.parametrize("fault", ["reapply", "order", "runtime", "duplicate"])
def test_refuses_unreviewed_state(fault):
    t, r = inputs()
    if fault == "reapply":
        t = plan["prepare"](t, r)
    elif fault == "order":
        t["routing"]["rules"].reverse()
    elif fault == "runtime":
        r["outbounds"][0]["tag"] = "other"
    else:
        r["inbounds"].append(dict(r["inbounds"][0], port=4444))
    with pytest.raises(ValueError, match="MISMATCH"):
        plan["prepare"](t, r)


def test_domain_expansion_requires_exact_home_and_postimage():
    template, runtime = inputs()
    accepted = plan["prepare"](template, runtime)
    current = {**runtime, **copy.deepcopy(accepted)}
    answers = dict.fromkeys(plan["HOME_AUTHORITIES"], ("109.173.40.247",))
    result = plan["expand_domains"](accepted, current, answers)
    domains = result["routing"]["rules"][-2]["domain"]
    assert len(set(domains)) == 41
    assert not {"full:vpn.alchemmist.xyz", "full:inform.sch1357.ru"} & set(domains)
    result["routing"]["rules"][-2]["domain"] = accepted["routing"]["rules"][-2][
        "domain"
    ]
    assert result == accepted
    with pytest.raises(ValueError, match="DNS_MISMATCH"):
        plan["expand_domains"](
            accepted, current, {**answers, next(iter(answers)): ["::1"]}
        )
    current["routing"]["rules"].reverse()
    with pytest.raises(ValueError, match="POSTIMAGE_MISMATCH"):
        plan["expand_domains"](accepted, current, answers)


@pytest.mark.parametrize("drift", [None, "panel", "routing", "outbounds", "inbound"])
def test_domain_withdrawal_refuses_concurrent_changes(drift):
    t, r = inputs()
    accepted = plan["prepare"](t, r)
    expanded = plan["expand_domains"](
        accepted,
        {**r, **accepted},
        dict.fromkeys(plan["HOME_AUTHORITIES"], ("109.173.40.247",)),
    )
    live = {**r, **copy.deepcopy(expanded)}
    if drift is None:
        assert plan["withdraw_domains"](accepted, expanded, live) == accepted
        assert expanded != accepted
        return
    if drift == "panel":
        expanded["log"]["loglevel"] = "info"
    elif drift == "routing":
        live["routing"]["rules"].reverse()
    elif drift == "outbounds":
        live["outbounds"].pop()
    else:
        live["inbounds"][0]["port"] += 1
    with pytest.raises(ValueError, match="MISMATCH"):
        plan["withdraw_domains"](accepted, expanded, live)


def test_four_profile_expansion_preserves_every_other_field():
    t, r = inputs()
    accepted = plan["prepare"](t, r)
    answers = dict.fromkeys(plan["HOME_AUTHORITIES"], ("109.173.40.247",))
    current = plan["expand_domains"](accepted, {**r, **accepted}, answers)
    live = {**r, **copy.deepcopy(current)}
    for p, tag, protocol, net in plan["PROFILE_INPUTS"]:
        live["inbounds"].append(
            dict(
                port=p,
                tag=tag,
                protocol=protocol,
                listen="127.0.0.1",
                streamSettings={"network": net},
            )
        )
    proposed = plan["expand_profiles"](current, live, answers)
    for rule in proposed["routing"]["rules"][-2:]:
        assert rule["inboundTag"][2:] == [i[1] for i in plan["PROFILE_INPUTS"]]
        del rule["inboundTag"][2:]
    assert proposed == current
    live["inbounds"][-1]["listen"] = "0.0.0.0"
    with pytest.raises(ValueError, match="BRIDGE_MISMATCH"):
        plan["expand_profiles"](current, live, answers)
