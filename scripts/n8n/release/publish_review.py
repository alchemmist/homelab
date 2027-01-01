"""Publish a reviewed Monori evidence-only commit from a dedicated checkout."""

import subprocess

EVIDENCE = "deploy/monori/stages/compatibility.json"
GUARDED = ("charts/monori", "deploy/monori", ":(exclude)deploy/monori/stages/dev.yaml")


def git(*args: str) -> str:
    """Return trimmed output from a successful Git command."""
    return subprocess.check_output(["git", *args], text=True).strip()


def publish() -> str:
    """Publish the evidence commit while preserving concurrent development updates."""
    if git("status", "--porcelain") or git("branch", "--show-current"):
        msg = "Use a clean detached checkout"
        raise SystemExit(msg)
    parent = git("rev-parse", "HEAD^")
    if git("diff", "--name-only", parent, "HEAD") != EVIDENCE:
        msg = "Expected only the compatibility review"
        raise SystemExit(msg)
    blob = git("rev-parse", "HEAD:" + EVIDENCE)
    for _ in range(5):
        commit = git("rev-parse", "HEAD")
        result = subprocess.run(["git", "push", "origin", "HEAD:refs/heads/main"], check=False)
        git("fetch", "origin", "refs/heads/main")
        remote = git("rev-parse", "FETCH_HEAD")
        if git("merge-base", commit, remote) == commit:
            if git("rev-parse", remote + ":" + EVIDENCE) != blob:
                msg = "Remote review replaced"
                raise SystemExit(msg)
            return commit
        if (
            result.returncode == 0
            or parent == remote
            or git("merge-base", parent, remote) != parent
        ):
            msg = "Unexpected GitOps history or push error"
            raise SystemExit(msg)
        if git("diff", "--name-only", parent, remote, "--", *GUARDED):
            msg = "Monori configuration changed; review again"
            raise SystemExit(msg)
        git("rebase", "--onto", remote, parent)
        if (
            git("rev-parse", "HEAD:" + EVIDENCE) != blob
            or git("diff", "--name-only", remote, "HEAD") != EVIDENCE
        ):
            msg = "Rebase changed the reviewed patch"
            raise SystemExit(msg)
        parent = remote
    msg = "GitOps remained busy; check remote evidence before retrying"
    raise SystemExit(msg)


if __name__ == "__main__":
    print(publish())
