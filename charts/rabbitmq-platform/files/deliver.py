"""Project only a public trust anchor and tenant credentials using name-scoped PATCH."""

import base64
import hashlib
import json
import os
import ssl
from http import HTTPStatus
from pathlib import Path
from urllib.parse import quote
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

sa = Path("/var/run/secrets/kubernetes.io/serviceaccount")
source = Path("/source")
bundle = (source / "ca.crt").read_text().rstrip() + "\n"
overlap = Path("/code/overlap.pem").read_text().strip()
if overlap:
    bundle += overlap + "\n"


def validate_anchors(pem: str) -> None:
    """Reject individual malformed or non-CA anchors before publishing any credentials."""
    end = "-----END CERTIFICATE-----"
    error = "Secret delivery failed: invalid CA trust bundle"
    if not pem.strip() or not pem.rstrip().endswith(end):
        raise SystemExit(error)
    for block in pem.split(end)[:-1]:
        try:
            trust = ssl.create_default_context(cadata=block.strip() + "\n" + end + "\n")
        except (ssl.SSLError, ValueError):
            raise SystemExit(error) from None
        if not trust.cert_store_stats()["x509_ca"]:
            raise SystemExit(error)


validate_anchors(bundle)
values = {"ca.crt": bundle}
if tenant := os.getenv("TENANT"):
    values["RABBITMQ_CA_SHA256"] = hashlib.sha256(values["ca.crt"].encode()).hexdigest()
    user = (source / "username").read_text()
    password = (source / "password").read_text()
    host = os.environ["HOST"]
    credentials = f"{quote(user, safe='')}:{quote(password, safe='')}"
    values.update(
        RABBITMQ_HOST=host,
        RABBITMQ_PORT="5671",
        RABBITMQ_USERNAME=user,
        RABBITMQ_PASSWORD=password,
        RABBITMQ_VHOST=tenant,
        RABBITMQ_URL=f"amqps://{credentials}@{host}:5671/{tenant}",
    )
body = {"data": {k: base64.b64encode(v.encode()).decode() for k, v in values.items()}}
request = Request(
    "https://kubernetes.default.svc/api/v1/namespaces/" + os.environ["TARGET"],
    data=json.dumps(body).encode(),
    headers={
        "Content-Type": "application/merge-patch+json",
        "Authorization": "Bearer " + (sa / "token").read_text(),
    },
    method="PATCH",
)
client = build_opener(
    ProxyHandler({}),
    HTTPSHandler(context=ssl.create_default_context(cafile=str(sa / "ca.crt"))),
)
with client.open(request, timeout=10) as response:
    if response.status != HTTPStatus.OK:
        message = "Secret delivery failed"
        raise RuntimeError(message)
