#!/usr/bin/env bash
set -Eeuo pipefail

fail() { printf '%s\n' "$*" >&2; exit 1; }

[[ $# == 1 ]] || fail "Usage: $0 KUBE_CONTEXT"
for dependency in kubectl gh jq docker curl; do
    command -v "${dependency}" >/dev/null || fail "Missing dependency: ${dependency}"
done

context=$1
kube=(kubectl --context "${context}" --request-timeout=30s)
platform=("${kube[@]}" -n kosm-platform)
argo=("${kube[@]}" -n argocd)
apps=(root argo-cd socrat-home authentik harbor kosm rancher)
socrat_repo=alchemmist/homelab
kosm_repo=markmelix/kosm
image_repository=ghcr.io/markmelix/kosm/platform
application=applications.argoproj.io
application_api=/apis/argoproj.io/v1alpha1/namespaces/argocd/applications

pr() { gh pr view "$2" -R "$1" --json state,mergeCommit,headRefOid,headRefName,headRepositoryOwner,isDraft,mergeStateStatus; }

kosm_pr=$(pr "${kosm_repo}" 100)
kosm_sha=$(jq -er 'select(.state == "MERGED") | .mergeCommit.oid' <<<"${kosm_pr}") ||
    fail "Merge Kosm PR #100 and wait for its image first."
socrat_pr=$(pr "${socrat_repo}" 1080)
pr_sha=$(jq -er 'select(.state == "OPEN" and (.isDraft | not) and .mergeStateStatus == "CLEAN") | .headRefOid' <<<"${socrat_pr}") ||
    fail "Socrat PR #1080 must be open and ready to merge."
pr_owner=$(jq -er '.headRepositoryOwner.login | select(. == "markmelix")' <<<"${socrat_pr}")
pr_branch=$(jq -er '.headRefName' <<<"${socrat_pr}")
docker_manifest=$(docker buildx imagetools inspect "${image_repository}:${kosm_sha}") ||
    fail "The platform image for ${kosm_sha} is not available yet."
digest=$(awk '$1 == "Digest:" {print $2; exit}' <<<"${docker_manifest}")
[[ ${digest} =~ ^sha256:[a-f0-9]{64}$ ]] || fail "Could not resolve the platform image digest."

umask 077
backup=$(mktemp -d "${TMPDIR:-/tmp}/socrat-kosm-cutover.XXXXXXXX")
locked=false
cleanup() {
    local status=$?
    if [[ ${locked} == true ]]; then
        "${platform[@]}" delete configmap socrat-cutover-lock --ignore-not-found >/dev/null || true
    fi
    if (( status != 0 )); then
        printf 'Cutover stopped. Inspect the cluster and files in %s before retrying.\n' "${backup}" >&2
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf 'Cutover records will be saved in %s\n' "${backup}"

"${argo[@]}" get "${application}" root -o json |
    jq -e --arg url "https://github.com/${socrat_repo}.git" '
      .spec.source.repoURL == $url and .spec.source.targetRevision == "main" and
      .spec.source.path == "deploy/argocd/apps"' >/dev/null ||
    fail "The selected context does not have the expected Socrat root Application."
"${argo[@]}" get "${application}" blog >/dev/null
"${kube[@]}" create namespace kosm-platform --dry-run=client -o yaml | "${kube[@]}" apply -f -
"${platform[@]}" create configmap socrat-cutover-lock >/dev/null
locked=true

assert_suspended() {
    local cronjob
    cronjob=$("${platform[@]}" get cronjob kosm-platform --ignore-not-found -o json)
    [[ -z ${cronjob} ]] || jq -e '.spec.suspend and ((.status.active // []) | length == 0)' <<<"${cronjob}" >/dev/null ||
        fail "The platform scheduler is active."
    "${platform[@]}" get jobs -o json |
        jq -e 'all(.items[]; any(.status.conditions[]?; .status == "True" and (.type == "Complete" or .type == "Failed")))' >/dev/null ||
        fail "A platform Job is active."
}

assert_suspended
curl -fsSL "https://raw.githubusercontent.com/${kosm_repo}/${kosm_sha}/deploy/platform/sync.yaml" |
    sed "s|${image_repository}:bootstrap|${image_repository}@${digest}|g" >"${backup}/bootstrap.yaml"
grep -Fq "${image_repository}@${digest}" "${backup}/bootstrap.yaml"
"${kube[@]}" apply -f "${backup}/bootstrap.yaml"
"${kube[@]}" create clusterrolebinding socrat-kosm-platform --clusterrole=cluster-admin \
    --serviceaccount=kosm-platform:kosm-platform --dry-run=client -o yaml | "${kube[@]}" apply -f -

source_config() {
    "${platform[@]}" create configmap kosm-platform-source \
        --from-literal=KOSM_STACK_REPOSITORY="$1" --from-literal=KOSM_STACK_BRANCH="$2" \
        --from-literal=KOSM_STACK_RUNTIME_PATH=deploy/kosm-active \
        --from-literal=KOSM_STACK_NAMESPACE= --from-literal=KOSM_STACK_IMAGE_PREFIX= \
        --dry-run=client -o yaml | "${platform[@]}" apply -f -
}

run_job() {
    local mode=$1 revision=$2 job result
    job="cutover-${mode}-${backup##*.}"
    "${platform[@]}" create job "${job}" --from=cronjob/kosm-platform --dry-run=client -o json |
        jq --arg mode "${mode}" --arg revision "${revision}" '
            .spec.template.spec.containers[0] |= (
                .args = [$mode] |
                .env += [{name:"KOSM_STACK_EXPECTED_REVISION",value:$revision}]
            )' |
        "${platform[@]}" create -f -
    kubectl --context "${context}" -n kosm-platform wait --for=condition=complete "job/${job}" --timeout=330s ||
        fail "Job ${job} did not complete. Inspect its logs."
    "${platform[@]}" logs "job/${job}" >"${backup}/${mode}-${revision}.log"
    case "${mode}" in
        check) result="Server dry run passed for stack at ${revision}" ;;
        sync) result="Applied stack at ${revision}" ;;
        *) fail "Unsupported cutover job mode: ${mode}" ;;
    esac
    grep -Fq "${result}" "${backup}/${mode}-${revision}.log" || fail "Job ${job} did not report the expected revision ${revision}."
}

source_config "https://github.com/${pr_owner}/socrat.git" "${pr_branch}"
run_job check "${pr_sha}"

read -r -p "Dry run passed. Review ${backup}/check-${pr_sha}.log and type ${context} to retire the old Argo owners: " confirmation
[[ ${confirmation} == "${context}" ]] || fail "Cutover cancelled."
current_pr=$(pr "${socrat_repo}" 1080)
jq -e --arg sha "${pr_sha}" '.state == "OPEN" and .mergeStateStatus == "CLEAN" and .headRefOid == $sha' <<<"${current_pr}" >/dev/null ||
    fail "The Socrat PR changed during preflight."
assert_suspended

check_application() {
    jq -e --arg name "$1" '
      .metadata.deletionTimestamp == null and .operation == null and
      ((.status.operationState.phase // "") | IN("Running", "Terminating") | not) and
      ((.metadata.finalizers // []) as $f |
        if $name == "rancher" then
          $f == ["resources-finalizer.argocd.argoproj.io",
                 "post-delete-finalizer.argocd.argoproj.io",
                 "post-delete-finalizer.argocd.argoproj.io/cleanup"]
        else
          all($f[]; IN("resources-finalizer.argocd.argoproj.io",
                       "resources-finalizer.argocd.argoproj.io/background"))
        end)' "$2" >/dev/null || fail "Unexpected operation or finalizers for $1."
}

for name in "${apps[@]}"; do
    "${argo[@]}" get "${application}" "${name}" -o json >"${backup}/${name}.json"
    check_application "${name}" "${backup}/${name}.json"
done

for name in "${apps[@]}"; do
    "${argo[@]}" get "${application}" "${name}" -o json >"${backup}/current.json"
    check_application "${name}" "${backup}/current.json"
    jq -e --slurpfile original "${backup}/${name}.json" '
        .metadata.uid == $original[0].metadata.uid and .spec == $original[0].spec
    ' "${backup}/current.json" >/dev/null || fail "Application ${name} changed since preflight."
    finalizer_patch=$(jq -c '[
        {op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion},
        {op:"add",path:"/metadata/annotations",value:((.metadata.annotations // {}) +
            {"argocd.argoproj.io/skip-reconcile":"true"})},
        {op:"add",path:"/metadata/finalizers",value:[]}
    ]' "${backup}/current.json")
    "${argo[@]}" patch "${application}" "${name}" --type=json -p "${finalizer_patch}" -o json |
        jq '{apiVersion:"v1",kind:"DeleteOptions",propagationPolicy:"Orphan",
             preconditions:{uid:.metadata.uid,resourceVersion:.metadata.resourceVersion}}' >"${backup}/delete.json"
    "${argo[@]}" delete --raw "${application_api}/${name}" -f "${backup}/delete.json" >/dev/null
    "${argo[@]}" wait --for=delete "${application}/${name}" --timeout=30s
done
"${argo[@]}" get "${application}" blog >/dev/null

printf 'Old owners retired. Merge Socrat PR #1080 now. Waiting for GitHub.\n'
while true; do
    current_pr=$(pr "${socrat_repo}" 1080)
    state=$(jq -r '.state' <<<"${current_pr}")
    head=$(jq -r '.headRefOid' <<<"${current_pr}")
    [[ ${head} == "${pr_sha}" ]] || fail "Socrat PR head changed after preflight."
    [[ ${state} == MERGED ]] && break
    [[ ${state} == OPEN ]] || fail "Socrat PR closed without merging."
    sleep 10
done

merge_sha=$(jq -er '.mergeCommit.oid' <<<"${current_pr}")
main_sha=$(gh api "repos/${socrat_repo}/commits/main" --jq .sha)
ancestry=$(gh api "repos/${socrat_repo}/compare/${merge_sha}...${main_sha}" --jq .status)
[[ ${ancestry} == identical || ${ancestry} == ahead ]] || fail "Socrat's merge is not on main."
source_config "https://github.com/${socrat_repo}.git" main
run_job check "${main_sha}"
run_job sync "${main_sha}"

for name in "${apps[@]}"; do
    remaining=$("${argo[@]}" get "${application}" "${name}" --ignore-not-found -o name)
    [[ -z ${remaining} ]] ||
        fail "Legacy Application ${name} reappeared."
done
"${argo[@]}" get "${application}" blog
kubectl --context "${context}" -n argocd rollout status deployment/argocd-server --timeout=180s
kubectl --context "${context}" -n argocd rollout status statefulset/argocd-application-controller --timeout=180s
kubectl --context "${context}" -n socrat-home rollout status deployment/socrat-home --timeout=180s
kubectl --context "${context}" -n kosm-test rollout status deployment/kosm-api --timeout=180s
kubectl --context "${context}" -n kosm-test rollout status deployment/kosm-mcp --timeout=180s
for host in socrat argocd.socrat auth.socrat harbor.socrat rancher.socrat; do
    curl -fsSL --max-time 30 -o /dev/null "https://${host}.alchemmist.xyz/"
done
"${platform[@]}" patch cronjob kosm-platform --type=merge -p '{"spec":{"suspend":false}}'
printf 'Kosm applied %s and scheduled reconciliation is enabled. Records: %s\n' "${main_sha}" "${backup}"
