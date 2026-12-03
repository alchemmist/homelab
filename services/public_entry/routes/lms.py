"""Translate the reviewed LMS native frontend; no authentication middleware replacement."""

from ci.quality.closed_root_backend import Obj, entries, plain, view
from ci.quality.closed_root_owners import eligible


def compile_route(objects: list[Obj], catalog: Obj) -> Obj:
    """Fail closed on owner, catalog, backend or native OIDC configuration drift."""
    try:
        if not eligible(objects, catalog, owner="lms"):
            message = "unreviewed LMS owner"
            raise ValueError(message)
        deployment = next(
            d
            for d in objects
            if d.get("kind") == "Deployment" and view(d["metadata"])["name"] == "lms"
        )
        template = view(view(deployment["spec"])["template"])
        container = view(entries(view(template["spec"])["containers"])[0])
        env = [view(item) for item in entries(container["env"])]
        db = "LMS_DATABASE_URL"
        approved_refs = {db, "LMS_OIDC_CLIENT_ID", "LMS_OIDC_CLIENT_SECRET"}
        if (
            "envFrom" in container
            or any("valueFrom" in e and plain(e["name"]) not in approved_refs for e in env)
            or [e for e in env if e.get("name") == db]
            != [
                {
                    "name": db,
                    "valueFrom": {"secretKeyRef": {"name": "lms-pg-common", "key": db}},
                }
            ]
        ):
            message = "unreviewed LMS environment reference"
            raise ValueError(message)
        expected = {
            "LMS_AUTH_MODE": "oidc",
            "LMS_PUBLIC_URL": "https://lms.alchemmist.xyz",
            "LMS_OIDC_ISSUER": "https://auth.socrat.alchemmist.xyz/application/o/lms/",
            "LMS_OIDC_ALLOWED_GROUP": "lms-students",
        }
        for name, value in expected.items():
            if [e for e in env if e.get("name") == name] != [{"name": name, "value": value}]:
                message = "unreviewed LMS authentication"
                raise ValueError(message)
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
                message = "unreviewed LMS OIDC reference"
                raise ValueError(message)
    except (KeyError, TypeError, StopIteration, IndexError, AttributeError) as exc:
        message = "invalid LMS owner objects"
        raise ValueError(message) from exc
    return {
        "http": {
            "routers": {
                "lms-native": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": "Host(`lms.alchemmist.xyz`) && PathPrefix(`/`)",
                    "priority": len(b"Host(`lms.alchemmist.xyz`) && PathPrefix(`/`)"),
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
