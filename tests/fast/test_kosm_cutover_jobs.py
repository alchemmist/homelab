"""Protect the three cutover Job phases from name collisions."""

from pathlib import Path

from ci.quality.common import ROOT, command


def test_cutover_jobs_keep_distinct_names_with_preflight_retained(tmp_path: Path) -> None:
    """The actual Job launcher creates all three Jobs while keeping the first."""
    script = (ROOT / "scripts/cutover-kosm.sh").read_text()
    launcher = script[script.index("run_job() {") : script.index("\nadoption_review() {")]
    fixture = r"""
set -Eeuo pipefail
backup=$1
run_id=0123456789abcdef
context=fixture
platform=(fake_platform)
revision=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
fail() { printf '%s\n' "$*" >&2; exit 1; }
kubectl() { return 0; }
fake_platform() {
    case "$1 $2" in
      'create job')
        [[ $3 =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]]
        printf '{"metadata":{"name":"%s"},"spec":%s}\n' "$3" \
          '{"template":{"spec":{"containers":[{"env":[]}]}}}'
        ;;
      'create -f')
        local name
        name=$(jq -er .metadata.name)
        (set -o noclobber; : >"$backup/$name")
        ;;
      'logs job/'*)
        if [[ $2 == job/cutover-adopt-* ]]; then
            printf 'Applied stack at %s\n' "$revision"
        else
            printf 'Server dry run passed for stack at %s\n' "$revision"
        fi
        ;;
      *) fail "Unexpected fixture command" ;;
    esac
}
"""
    phases = """
run_job preflight "$revision"
run_job merged-check "$revision"
run_job adopt "$revision" approval
"""
    command(["bash", "-c", fixture + launcher + phases, "cutover-fixture", str(tmp_path)])
    assert {path.name for path in tmp_path.glob("cutover-*")} == {
        "cutover-preflight-0123456789abcdef",
        "cutover-merged-check-0123456789abcdef",
        "cutover-adopt-0123456789abcdef",
    }
