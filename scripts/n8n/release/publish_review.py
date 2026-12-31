"""Publish a reviewed Monori evidence-only commit from a dedicated checkout."""

import subprocess

EVIDENCE = "deploy/monori/stages/compatibility.json"
GUARDED = ("charts/monori", "deploy/monori", ":(exclude)deploy/monori/stages/dev.yaml")


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def publish():
    if git("status", "--porcelain") or git("branch", "--show-current"):
        raise SystemExit("Use a clean detached checkout")
    parent = git("rev-parse", "HEAD^")
    if git("diff", "--name-only", parent, "HEAD") != EVIDENCE:
        raise SystemExit("Expected only the compatibility review")
    blob = git("rev-parse", "HEAD:" + EVIDENCE)
    for _ in range(5):
        commit = git("rev-parse", "HEAD")
        result = subprocess.run(
            ["git", "push", "origin", "HEAD:refs/heads/main"], check=False
        )
        git("fetch", "origin", "refs/heads/main")
        remote = git("rev-parse", "FETCH_HEAD")
        if git("merge-base", commit, remote) == commit:
            if git("rev-parse", remote + ":" + EVIDENCE) != blob:
                raise SystemExit("Remote review replaced")
            return commit
        if (
            result.returncode == 0
            or parent == remote
            or git("merge-base", parent, remote) != parent
        ):
            raise SystemExit("Unexpected GitOps history or push error")
        if git("diff", "--name-only", parent, remote, "--", *GUARDED):
            raise SystemExit("Monori configuration changed; review again")
        git("rebase", "--onto", remote, parent)
        if (
            git("rev-parse", "HEAD:" + EVIDENCE) != blob
            or git("diff", "--name-only", remote, "HEAD") != EVIDENCE
        ):
            raise SystemExit("Rebase changed the reviewed patch")
        parent = remote
    raise SystemExit("GitOps remained busy; check remote evidence before retrying")


if __name__ == "__main__":
    print(publish())
