"""Acceptance contracts for the isolated Tavrik SMB test service."""

from configparser import ConfigParser

from tests.medium.test_tavrik_chart import object_named, render


def test_smb_is_opt_in_and_does_not_change_web_storage() -> None:
    """Default installations preserve their existing photo storage."""
    assert not any(
        obj["metadata"]["name"] == "tavrik-smb" for obj in render(release=False)
    )
    objects = render("smb.enabled=true")
    deployment = object_named(objects, "Deployment", "tavrik-smb")
    assert deployment["spec"]["replicas"] == 1
    assert deployment["spec"]["strategy"] == {"type": "Recreate"}
    pod = deployment["spec"]["template"]["spec"]
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-5"}
    assert pod["automountServiceAccountToken"] is False
    assert not pod.get("hostNetwork", False)
    assert all("hostPath" not in volume for volume in pod["volumes"])
    claim = object_named(objects, "PersistentVolumeClaim", "tavrik-smb")
    assert claim["spec"]["storageClassName"] == "local-hdd"
    assert claim["spec"]["resources"]["requests"]["storage"] == "20Gi"
    assert (
        claim["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        == "Prune=false,Delete=false"
    )
    web = object_named(objects, "Deployment", "tavrik")
    assert {v["name"]: v for v in web["spec"]["template"]["spec"]["volumes"]}["photos"][
        "persistentVolumeClaim"
    ]["claimName"] == "tavrik-photos"


def test_smb_is_private_and_uses_external_credentials() -> None:
    """Only explicitly authorized local clients can reach the share."""
    objects = render("smb.enabled=true")
    service = object_named(objects, "Service", "tavrik-smb")
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["ports"] == [
        {"name": "smb", "port": 445, "targetPort": "smb", "protocol": "TCP"}
    ]
    policy = object_named(objects, "NetworkPolicy", "tavrik-smb")
    assert policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert policy["spec"]["egress"] == []
    ingress = policy["spec"]["ingress"]
    assert len(ingress) == 1
    assert ingress[0]["ports"] == [{"protocol": "TCP", "port": 1445}]
    assert ingress[0]["from"] == [
        {
            "podSelector": {
                "matchLabels": {"app.kubernetes.io/instance": "tavrik"},
                "matchExpressions": [
                    {
                        "key": "app.kubernetes.io/component",
                        "operator": "In",
                        "values": ["web", "smb-client"],
                    }
                ],
            }
        }
    ]
    pod = object_named(objects, "Deployment", "tavrik-smb")["spec"]["template"]["spec"]
    assert any(
        v.get("secret", {}).get("secretName") == "tavrik-smb" for v in pod["volumes"]
    )
    assert not any(obj["kind"] == "Secret" for obj in objects)


def test_disabling_smb_removes_only_its_resources() -> None:
    """The feature switch leaves the existing application render unchanged."""
    disabled = render("smb.enabled=false", "smb.clientEnabled=false")
    enabled = render("smb.enabled=true", "smb.clientEnabled=false")
    assert disabled == [
        obj for obj in enabled if obj["metadata"]["name"] != "tavrik-smb"
    ]


def test_smb_runtime_wiring_matches_its_service_and_storage() -> None:
    """The reachable server actually consumes its retained volume and password."""
    objects = render("smb.enabled=true")
    deployment = object_named(objects, "Deployment", "tavrik-smb")
    template = deployment["spec"]["template"]
    labels = template["metadata"]["labels"]
    service = object_named(objects, "Service", "tavrik-smb")
    policy = object_named(objects, "NetworkPolicy", "tavrik-smb")
    for selector in [
        service["spec"]["selector"],
        policy["spec"]["podSelector"]["matchLabels"],
        deployment["spec"]["selector"]["matchLabels"],
    ]:
        assert selector
        assert all(labels.get(key) == value for key, value in selector.items())
    pod = template["spec"]
    container = pod["containers"][0]
    assert container["command"] == ["sh", "/config/start.sh"]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    mounts = {
        mount["mountPath"]: volumes[mount["name"]]
        for mount in container["volumeMounts"]
    }
    assert mounts["/share"]["persistentVolumeClaim"]["claimName"] == "tavrik-smb"
    assert mounts["/config"]["configMap"]["name"] == "tavrik-smb"
    assert mounts["/credentials"]["secret"]["secretName"] == "tavrik-smb"
    assert mounts["/credentials"]["secret"]["items"] == [
        {"key": "password", "path": "password"}
    ]
    assert all("hostPort" not in port for port in container["ports"])
    assert all(port.get("protocol", "TCP") == "TCP" for port in container["ports"])
    assert {port["name"]: port["containerPort"] for port in container["ports"]}[
        "smb"
    ] == 1445
    for obj in objects:
        if obj["kind"] == "Ingress":
            for rule in obj["spec"]["rules"]:
                assert all(
                    path["backend"]["service"]["name"] != "tavrik-smb"
                    for path in rule["http"]["paths"]
                )


def test_smb_satisfies_restricted_namespace_security() -> None:
    """The share must be admitted without weakening Tavrik namespace policy."""
    pod = object_named(render("smb.enabled=true"), "Deployment", "tavrik-smb")["spec"][
        "template"
    ]["spec"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] == 10002
    assert pod["securityContext"]["fsGroup"] == 10002
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    for container in pod["containers"]:
        assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
        assert container["securityContext"]["readOnlyRootFilesystem"] is True
        assert container["securityContext"]["allowPrivilegeEscalation"] is False


def test_rootless_runtime_mounts_are_writable_and_accounts_are_projected() -> None:
    """Kubernetes supplies the same rootless runtime boundary as the smoke."""
    pod = object_named(render("smb.enabled=true"), "Deployment", "tavrik-smb")["spec"][
        "template"
    ]["spec"]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    mounts = {
        mount["mountPath"]: mount for mount in pod["containers"][0]["volumeMounts"]
    }
    for path, key in [("/etc/passwd", "passwd"), ("/etc/group", "group")]:
        mount = mounts[path]
        assert mount["subPath"] == key
        assert mount["readOnly"] is True
        assert volumes[mount["name"]]["configMap"]["name"] == "tavrik-smb"
    for path in ["/state", "/tmp"]:
        mount = mounts[path]
        assert not mount.get("readOnly", False)
        assert volumes[mount["name"]]["emptyDir"]["sizeLimit"]
    assert volumes[mounts["/state"]["name"]]["emptyDir"]["medium"] == "Memory"


def test_standalone_share_does_not_advertise_dfs_referrals() -> None:
    """The DNS-isolated file server must not resolve client-facing DFS names."""
    config = object_named(render("smb.enabled=true"), "ConfigMap", "tavrik-smb")["data"]
    parsed = ConfigParser(interpolation=None)
    parsed.read_string(config["smb.conf"])
    assert parsed.defaults() == {}
    assert parsed["global"]["host msdfs"] == "no"
    assert all(
        "host msdfs" not in parsed[section]
        for section in parsed.sections()
        if section != "global"
    )
