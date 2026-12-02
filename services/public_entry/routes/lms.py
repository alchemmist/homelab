"""Translate the reviewed LMS native frontend; no authentication middleware replacement."""

from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Fail closed on owner, catalog, backend or native OIDC configuration drift."""
    try:
        if not eligible(objects, catalog, owner="lms"):
            raise ValueError("unreviewed LMS owner")
        deployment = next(
            d
            for d in objects
            if d.get("kind") == "Deployment" and d["metadata"]["name"] == "lms"
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        env = container["env"]
        db = "LMS_DATABASE_URL"
        approved_refs = {db, "LMS_OIDC_CLIENT_ID", "LMS_OIDC_CLIENT_SECRET"}
        if (
            "envFrom" in container
            or any("valueFrom" in e and e["name"] not in approved_refs for e in env)
            or [e for e in env if e.get("name") == db]
            != [
                {
                    "name": db,
                    "valueFrom": {"secretKeyRef": {"name": "lms-pg-common", "key": db}},
                }
            ]
        ):
            raise ValueError("unreviewed LMS environment reference")
        expected = {
            "LMS_AUTH_MODE": "oidc",
            "LMS_PUBLIC_URL": "https://lms.alchemmist.xyz",
            "LMS_OIDC_ISSUER": "https://auth.socrat.alchemmist.xyz/application/o/lms/",
            "LMS_OIDC_ALLOWED_GROUP": "lms-students",
        }
        for name, value in expected.items():
            if [e for e in env if e.get("name") == name] != [
                {"name": name, "value": value}
            ]:
                raise ValueError("unreviewed LMS authentication")
        for suffix, key in (("ID", "client-id"), ("SECRET", "client-secret")):
            name = "LMS_OIDC_CLIENT_" + suffix
            if [e for e in env if e.get("name") == name] != [
                {
                    "name": name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "socrat-authentik-lms",
                            "key": key,
                            "optional": True,
                        }
                    },
                }
            ]:
                raise ValueError("unreviewed LMS OIDC reference")
    except (KeyError, TypeError, StopIteration, AttributeError) as exc:
        raise ValueError("invalid LMS owner objects") from exc
    return {
        "http": {
            "routers": {
                "lms-native": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`lms.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(
                        "Host(`lms.alchemmist.xyz`) && PathPrefix(`/`)".encode()
                    ),
                    "service": "lms-native",
                }
            },
            "services": {
                "lms-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://lms.lms.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
