"""Home-only recovery-exit rehearsal with an isolated, fingerprint-attested shadow."""

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

from home_activation_trial import generation
from recovery_exit import promote


def trial(root: Path, pin: str, bundle: str, wrong_leaf: bool) -> str:
    """Run one attested Home recovery-exit rehearsal through the shadow trial."""

    def observe(
        region: str, path: Path, leaf: str, challenge: str
    ) -> "Mapping[str, object] | None":
        """Bind the shadow generation to the exact candidate path.

        Negative control: serve the still-valid previous identity, require
        the new one.
        """
        if region != "home" or path != root / "exit-candidate.pem":
            msg = "UNEXPECTED_TRIAL_CONTEXT"
            raise ValueError(msg)
        try:
            with generation(
                root,
                leaf,
                challenge,
                bundle="readyz-client.pem" if wrong_leaf else path.name,
                shadow=True,
            ) as (_, proof):
                if wrong_leaf:
                    msg = "WRONG_SHADOW_ACCEPTED"
                    raise RuntimeError(msg)
                return proof
        except ValueError as exc:
            if wrong_leaf and str(exc) == "SHADOW_RESPONSE_REJECTED":
                return None
            raise

    return promote(root, "home", pin, bundle, observe)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("pin_sha256")
    p.add_argument("bundle_sha256")
    p.add_argument("--wrong-leaf", action="store_true")
    a = p.parse_args()
    print(trial(a.root, a.pin_sha256, a.bundle_sha256, a.wrong_leaf))
