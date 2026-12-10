"""Render bounded-trial HAProxy health steps for API-attested probe leaf identity."""

import argparse
import re


def checks(fingerprint: str) -> str:
    """Use a transient self-review on the authenticated TLS path, then require readyz."""
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        msg = "EXPECTED_DER_SHA256"
        raise ValueError(msg)
    return "\n".join(
        (
            "    http-check connect ssl sni api.socrat.alchemmist.xyz",
            "    http-check send meth POST uri /apis/authentication.k8s.io/v1/selfsubjectreviews "
            "ver HTTP/1.1 hdr Host api.socrat.alchemmist.xyz hdr Content-Type application/json "
            'body \'{"apiVersion":"authentication.k8s.io/v1","kind":"SelfSubjectReview"}\'',
            "    http-check expect status 201",
            f"    http-check expect string X509SHA256={fingerprint}",
            "    http-check connect ssl sni api.socrat.alchemmist.xyz",
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fingerprint", help="SHA-256 of the approved DER leaf, not the PEM bundle")
    print(checks(parser.parse_args().fingerprint))
