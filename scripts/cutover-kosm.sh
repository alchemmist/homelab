#!/usr/bin/env bash
set -Eeuo pipefail

fail() { printf '%s\n' "$*" >&2; exit 1; }

usage() { fail "Usage: $0 KUBE_CONTEXT | $0 rollback KUBE_CONTEXT CUTOVER_DIRECTORY"; }
mode=cutover
if [[ ${1:-} == rollback ]]; then
    [[ $# == 3 ]] || usage
    mode=rollback
    shift
else
    [[ $# == 1 ]] || usage
fi
for dependency in kubectl gh jq; do
    command -v "${dependency}" >/dev/null || fail "Missing dependency: ${dependency}"
done

context=$1
kube=(kubectl --context "${context}" --request-timeout=30s)
platform=("${kube[@]}" -n kosm-platform)
argo=("${kube[@]}" -n argocd)
apps=(root argo-cd socrat-home authentik harbor kosm rancher)
socrat_repo=alchemmist/homelab
kosm_repo=markmelix/kosm
kosm_rollout_pr=106
image_repository=ghcr.io/markmelix/kosm/platform
runtime_overlay=deploy/kosm-active
application=applications.argoproj.io
application_api=/apis/argoproj.io/v1alpha1/namespaces/argocd/applications

pr() { gh pr view "$2" -R "$1" --json state,mergeCommit,headRefOid,headRefName,headRepositoryOwner,isDraft,mergeStateStatus; }

umask 077
locked=false
cleanup() {
    local status=$?
    if [[ ${locked} == true ]]; then
        "${platform[@]}" delete configmap socrat-cutover-lock --ignore-not-found >/dev/null || true
    fi
    if (( status != 0 )); then
        printf '%s stopped. Cutover records: %s\n' "${mode}" "${backup}" >&2
    fi
}

acquire_lock() {
    "${platform[@]}" create configmap socrat-cutover-lock >/dev/null ||
        fail "Could not acquire the Socrat cutover lock. Check for a running cutover or rollback."
    locked=true
}

validate_root() {
    jq -e --arg url "https://github.com/${socrat_repo}.git" '
      .metadata.name == "root" and .metadata.namespace == "argocd" and
      .spec.source.repoURL == $url and .spec.source.targetRevision == "main" and
      .spec.source.path == "deploy/argocd/apps"' >/dev/null ||
        fail "The root Application does not match the legacy Socrat catalog."
}

verify_legacy_catalog() {
    local revision catalog name
    revision=$(gh api "repos/${socrat_repo}/commits/main" --jq .sha)
    catalog=$(gh api "repos/${socrat_repo}/contents/deploy/argocd/apps?ref=${revision}" --jq '.[].name')
    for name in "${apps[@]:1}"; do
        if ! grep -Fxq "${name}.yaml" <<<"${catalog}"; then
            fail "Legacy Applications are missing on main. Revert Socrat PR #1080 through Git, then rerun rollback. Kosm is suspended."
        fi
    done
    gh api "repos/${socrat_repo}/git/trees/${revision}" |
        jq -e 'all(.tree[]; .path != "kosm.toml")' >/dev/null ||
        fail "The Kosm stack is still on main. Revert Socrat PR #1080 through Git, then rerun rollback. Kosm is suspended."
}

wait_for_platform_jobs() {
    local jobs
    local deadline=$((SECONDS + 360))
    while true; do
        jobs=$("${platform[@]}" get jobs -o json)
        if jq -e 'all(.items[]; any(.status.conditions[]?;
            .status == "True" and (.type == "Complete" or .type == "Failed")))' <<<"${jobs}" >/dev/null; then
            return
        fi
        (( SECONDS < deadline )) || fail "A platform Job is still running. Inspect it before retrying rollback."
        sleep 5
    done
}

restore_application() {
    local name=$1 original="${backup}/$1.json" live patch
    live=$("${argo[@]}" get "${application}" "${name}" --ignore-not-found -o json)
    if [[ -z ${live} ]]; then
        jq 'del(.status, .operation, .metadata.uid, .metadata.resourceVersion,
                .metadata.generation, .metadata.creationTimestamp, .metadata.managedFields,
                .metadata.ownerReferences,
                .metadata.deletionTimestamp, .metadata.deletionGracePeriodSeconds,
                .metadata.annotations."kubectl.kubernetes.io/last-applied-configuration")' "${original}" |
            "${argo[@]}" create -f -
        return
    fi
    jq -e --slurpfile saved "${original}" '
        .metadata.deletionTimestamp == null and .spec == $saved[0].spec
    ' <<<"${live}" >/dev/null || fail "The live Application ${name} differs from its saved spec."
    patch=$(jq -c --slurpfile saved "${original}" '[
        {op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion},
        {op:"add",path:"/metadata/finalizers",value:($saved[0].metadata.finalizers // [])},
        {op:"add",path:"/metadata/annotations",value:(
            (.metadata.annotations // {}) |
            del(."argocd.argoproj.io/skip-reconcile") |
            . + ($saved[0].metadata.annotations // {})
        )}
    ]' <<<"${live}")
    "${argo[@]}" patch "${application}" "${name}" --type=json -p "${patch}"
}

prepare_argo_recovery() {
    local revision=$1 chart_version archive
    chart_version=$(jq -er '
        .spec.sources[] | select(.repoURL == "https://argoproj.github.io/argo-helm" and
            .chart == "argo-cd" and .helm.valueFiles == ["$values/deploy/platform/argo-cd/values.yaml"]) |
        .targetRevision | select(. == "10.20.14")
    ' "${backup}/argo-cd.json") || fail "The old Argo chart does not match the reviewed recovery chart."
    archive="${backup}/argo-cd-${chart_version}.tgz"
    helm pull argo-cd --repo https://argoproj.github.io/argo-helm --version "${chart_version}" --destination "${backup}"
    printf '%s  %s\n' '7968492da54e6185dfcdb87d51b15cea29b8a07025e263111d20bc77a2e5fb43' "${archive}" |
        sha256sum --check --status || fail "The recovery chart digest differs from the reviewed archive."
    curl -fsSL "https://raw.githubusercontent.com/${socrat_repo}/${revision}/deploy/platform/argo-cd/values.yaml" \
        >"${backup}/legacy-argo-values.yaml"
    helm template argo-cd "${archive}" --namespace argocd --no-hooks \
        --values "${backup}/legacy-argo-values.yaml" |
        yq eval 'select(.kind != null and .kind != "Secret" and .kind != "CustomResourceDefinition")' - \
        >"${backup}/legacy-argo.yaml"
    [[ -s ${backup}/legacy-argo.yaml ]] || fail "The Argo recovery render is empty."
    "${kube[@]}" apply --server-side --dry-run=server --force-conflicts --field-manager=kosm-platform \
        -f "${backup}/legacy-argo.yaml" >"${backup}/recovery-check.log"
}

harbor_registry_claim() {
    "${kube[@]}" -n harbor get pvc harbor-registry -o json |
        jq -er 'select(.status.phase == "Bound" and .metadata.deletionTimestamp == null) |
            [.metadata.uid, .spec.volumeName] | select(all(.[]; type == "string" and length > 0)) |
            @tsv'
}

verify_harbor_registry_claim() {
    local actual
    actual=$(harbor_registry_claim)
    [[ ${actual} == "$(<"${backup}/harbor-registry-claim.tsv")" ]] ||
        fail "The Harbor registry claim or its bound volume changed. Inspect storage before proceeding."
}

rollback() {
    local cronjob name saved_uid actual_uid
    local -a restored=()
    [[ -s ${backup}/cluster-uid ]] || fail "The cutover directory has no cluster identity."
    saved_uid=$(cat "${backup}/cluster-uid")
    actual_uid=$("${kube[@]}" get namespace kube-system -o jsonpath='{.metadata.uid}')
    [[ -n ${actual_uid} && ${actual_uid} == "${saved_uid}" ]] ||
        fail "The cutover directory belongs to a different cluster."
    if [[ ! -e ${backup}/bootstrap-started ]]; then
        printf 'The cutover stopped before bootstrapping Kosm. No cluster rollback is needed.\n'
        return
    fi
    acquire_lock
    cronjob=$("${platform[@]}" get cronjob kosm-platform --ignore-not-found -o name)
    if [[ -n ${cronjob} ]]; then
        "${platform[@]}" patch cronjob kosm-platform --type=merge -p '{"spec":{"suspend":true}}'
    fi
    wait_for_platform_jobs
    if [[ -e ${backup}/handoff-started ]]; then
        verify_legacy_catalog
        validate_root <"${backup}/root.json"
        for name in "${apps[@]}"; do
            jq -e --arg name "${name}" '
                .kind == "Application" and .metadata.name == $name and .metadata.namespace == "argocd"
            ' "${backup}/${name}.json" >/dev/null || fail "Missing or invalid saved Application ${name}."
        done
        if [[ -e ${backup}/sync-started ]]; then
            [[ -s ${backup}/legacy-argo.yaml ]] || fail "The Argo recovery render is missing."
            "${kube[@]}" apply --server-side --force-conflicts --field-manager=kosm-platform \
                -f "${backup}/legacy-argo.yaml"
            kubectl --context "${context}" -n argocd rollout status deployment/argo-cd-argocd-server --timeout=180s
            kubectl --context "${context}" -n argocd rollout status statefulset/argo-cd-argocd-application-controller --timeout=180s
        fi
        for name in "${apps[@]:1}"; do
            restore_application "${name}"
            restored+=("${application}/${name}")
        done
        verify_legacy_catalog
        restore_application root
        kubectl --context "${context}" -n argocd wait --timeout=300s \
            --for=jsonpath='{.status.sync.status}'=Synced "${application}/root" "${restored[@]}" ||
            fail "Legacy Applications were restored but did not all report Synced. Inspect Argo CD."
        if [[ -s ${backup}/harbor-registry-claim.tsv ]]; then
            verify_harbor_registry_claim
        fi
    fi
    if [[ -e ${backup}/new-platform-binding ]]; then
        "${kube[@]}" delete clusterrolebinding socrat-kosm-platform --ignore-not-found
    fi
    printf 'Rollback complete. Kosm scheduling is suspended. Verify legacy application health in Argo CD.\n'
}

if [[ ${mode} == rollback ]]; then
    backup=$(cd -- "$2" && pwd -P)
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    rollback
    exit 0
fi
for dependency in docker curl helm sha256sum yq; do
    command -v "${dependency}" >/dev/null || fail "Missing dependency: ${dependency}"
done

kosm_pr=$(pr "${kosm_repo}" "${kosm_rollout_pr}")
kosm_sha=$(jq -er 'select(.state == "MERGED") | .mergeCommit.oid' <<<"${kosm_pr}") ||
    fail "Merge Kosm PR #${kosm_rollout_pr} and wait for its image first."
socrat_pr=$(pr "${socrat_repo}" 1080)
pr_sha=$(jq -er 'select(.state == "OPEN" and (.isDraft | not) and .mergeStateStatus == "CLEAN") | .headRefOid' <<<"${socrat_pr}") ||
    fail "Socrat PR #1080 must be open and ready to merge."
pr_owner=$(jq -er '.headRepositoryOwner.login | select(. == "markmelix")' <<<"${socrat_pr}")
pr_branch=$(jq -er '.headRefName' <<<"${socrat_pr}")
docker_manifest=$(docker buildx imagetools inspect "${image_repository}:${kosm_sha}") ||
    fail "The platform image for ${kosm_sha} is not available yet."
digest=$(awk '$1 == "Digest:" {print $2; exit}' <<<"${docker_manifest}")
[[ ${digest} =~ ^sha256:[a-f0-9]{64}$ ]] || fail "Could not resolve the platform image digest."

state_dir="${XDG_STATE_HOME:-${HOME}/.local/state}/socrat-kosm"
mkdir -p -- "${state_dir}"
backup=$(mktemp -d "${state_dir}/cutover.XXXXXXXX")
run_id=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
[[ ${run_id} =~ ^[a-f0-9]{16}$ ]] || fail "Could not generate a cutover Job ID."
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf 'Cutover records will be saved in %s\n' "${backup}"

"${argo[@]}" get "${application}" root -o json | validate_root
"${argo[@]}" get "${application}" blog >/dev/null
"${kube[@]}" get namespace kube-system -o jsonpath='{.metadata.uid}' >"${backup}/cluster-uid"
[[ -s ${backup}/cluster-uid ]] || fail "Could not determine the cluster identity."
"${kube[@]}" create namespace kosm-platform --dry-run=client -o yaml | "${kube[@]}" apply -f -
acquire_lock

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
existing_binding=$("${kube[@]}" get clusterrolebinding socrat-kosm-platform --ignore-not-found -o name)
if [[ -z ${existing_binding} ]]; then
    touch "${backup}/new-platform-binding"
fi
touch "${backup}/bootstrap-started"
"${kube[@]}" apply -f "${backup}/bootstrap.yaml"
"${kube[@]}" create clusterrolebinding socrat-kosm-platform --clusterrole=cluster-admin \
    --serviceaccount=kosm-platform:kosm-platform --dry-run=client -o yaml | "${kube[@]}" apply -f -

runtime_overlay_tree() {
    local repository=$1 revision=$2
    gh api "repos/${repository}/contents/${runtime_overlay%/*}?ref=${revision}" |
        jq -er --arg name "${runtime_overlay##*/}" '
            .[] | select(.name == $name and .type == "dir") | .sha |
            select(test("^[0-9a-f]{40}$"))
        '
}

source_config() {
    "${platform[@]}" create configmap kosm-platform-source \
        --from-literal=KOSM_STACK_REPOSITORY="$1" --from-literal=KOSM_STACK_BRANCH="$2" \
        --from-literal=KOSM_STACK_RUNTIME_PATH="${runtime_overlay}" \
        --from-literal=KOSM_STACK_REQUIRE_LOCK=true \
        --from-literal=KOSM_STACK_NAMESPACE= --from-literal=KOSM_STACK_IMAGE_PREFIX= \
        --dry-run=client -o yaml | "${platform[@]}" apply -f -
}

run_job() {
    local phase=$1 revision=$2 approval=${3:-} mode job result
    case "${phase}" in
        preflight|merged-check)
            mode=check-adoption
            result="Server dry run passed for stack at ${revision}"
            ;;
        adopt)
            mode=adopt
            result="Applied stack at ${revision}"
            ;;
        *) fail "Unsupported cutover Job phase: ${phase}" ;;
    esac
    job="cutover-${phase}-${run_id}"
    "${platform[@]}" create job "${job}" --from=cronjob/kosm-platform --dry-run=client -o json |
        jq --arg mode "${mode}" --arg revision "${revision}" --arg approval "${approval}" '
            .spec.template.spec.containers[0] |= (
                .args = [$mode] |
                .env += [{name:"KOSM_STACK_EXPECTED_REVISION",value:$revision},
                         {name:"KOSM_STACK_ADOPTION_PLAN",value:$approval}]
            )' |
        "${platform[@]}" create -f -
    kubectl --context "${context}" -n kosm-platform wait --for=condition=complete "job/${job}" --timeout=330s ||
        fail "Job ${job} did not complete. Inspect its logs."
    "${platform[@]}" logs "job/${job}" >"${backup}/${phase}-${revision}.log"
    grep -Fq "${result}" "${backup}/${phase}-${revision}.log" || fail "Job ${job} did not report the expected revision ${revision}."
}

adoption_review() {
    local phase=$1 revision=$2 fingerprint
    fingerprint=$(awk '/Adoption plan SHA256 [a-f0-9]+$/ {print $NF}' "${backup}/${phase}-${revision}.log" | sort -u)
    [[ ${fingerprint} =~ ^[a-f0-9]{64}$ ]] || fail "No unique adoption fingerprint for ${revision}."
    printf '%s\n' "${fingerprint}"
}

reviewed_tree=$(gh api "repos/${pr_owner}/socrat/git/commits/${pr_sha}" --jq .tree.sha)
[[ ${reviewed_tree} =~ ^[0-9a-f]{40}$ ]] || fail "Could not resolve the reviewed Git tree."
overlay_tree=$(runtime_overlay_tree "${pr_owner}/socrat" "${pr_sha}")
jq -n --arg revision "${pr_sha}" --arg tree "${reviewed_tree}" \
    --arg path "${runtime_overlay}" --arg overlay "${overlay_tree}" \
    '{revision:$revision,git_tree:$tree,runtime_overlay:{path:$path,git_tree:$overlay}}' \
    >"${backup}/reviewed-inputs.json"
printf 'Reviewed runtime overlay and Git fingerprints: %s\n' "${backup}/reviewed-inputs.json"
source_config "https://github.com/${pr_owner}/socrat.git" "${pr_branch}"
run_job preflight "${pr_sha}"
approval=$(adoption_review preflight "${pr_sha}")

read -r -p "Dry run passed. Review ${backup}/preflight-${pr_sha}.log and type ${context} to retire the old Argo owners: " confirmation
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

legacy_revision=$(gh api "repos/${socrat_repo}/commits/main" --jq .sha)
prepare_argo_recovery "${legacy_revision}"
current_pr=$(pr "${socrat_repo}" 1080)
jq -e --arg sha "${pr_sha}" '.state == "OPEN" and .headRefOid == $sha' <<<"${current_pr}" >/dev/null ||
    fail "The Socrat PR changed while preparing rollback."
harbor_registry_claim >"${backup}/harbor-registry-claim.tsv"
touch "${backup}/handoff-started"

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
[[ ${main_sha} == "${merge_sha}" ]] ||
    fail "Main advanced beyond the Socrat merge. Kosm is suspended. Follow the runbook rollback before retrying."
merged_tree=$(gh api "repos/${socrat_repo}/git/commits/${merge_sha}" --jq .tree.sha)
[[ ${merged_tree} == "${reviewed_tree}" ]] ||
    fail "The merged Git tree differs from the reviewed PR tree. Kosm is suspended. Follow the runbook rollback."
source_config "https://github.com/${socrat_repo}.git" main
run_job merged-check "${main_sha}"
merged_approval=$(adoption_review merged-check "${main_sha}")
[[ ${merged_approval} == "${approval}" ]] ||
    fail "The merged adoption plan differs from the reviewed plan. Kosm is suspended. Follow the runbook rollback."
touch "${backup}/sync-started"
run_job adopt "${main_sha}" "${approval}"
verify_harbor_registry_claim

for name in "${apps[@]}"; do
    remaining=$("${argo[@]}" get "${application}" "${name}" --ignore-not-found -o name)
    [[ -z ${remaining} ]] ||
        fail "Legacy Application ${name} reappeared."
done
"${argo[@]}" get "${application}" blog
kubectl --context "${context}" -n argocd rollout status deployment/argo-cd-argocd-server --timeout=180s
kubectl --context "${context}" -n argocd rollout status statefulset/argo-cd-argocd-application-controller --timeout=180s
kubectl --context "${context}" -n socrat-home rollout status deployment/socrat-home --timeout=180s
kubectl --context "${context}" -n kosm-test rollout status deployment/kosm-api --timeout=180s
kubectl --context "${context}" -n kosm-test rollout status deployment/kosm-mcp --timeout=180s
kubectl --context "${context}" -n identity rollout status \
    deployment/authentik-server deployment/authentik-worker --timeout=300s
kubectl --context "${context}" -n harbor rollout status \
    deployment/harbor-core deployment/harbor-registry --timeout=300s
kubectl --context "${context}" -n cattle-system rollout status \
    deployment/rancher deployment/public-web-rancher-proxy --timeout=300s
for host in socrat argocd.socrat auth.socrat harbor.socrat rancher.socrat; do
    curl -fsSL --max-time 30 -o /dev/null "https://${host}.alchemmist.xyz/"
done
main_sha=$(gh api "repos/${socrat_repo}/commits/main" --jq .sha)
[[ ${main_sha} == "${merge_sha}" ]] ||
    fail "Main advanced during first sync. Kosm is suspended. Follow the runbook rollback before retrying."
"${platform[@]}" patch cronjob kosm-platform --type=merge -p '{"spec":{"suspend":false}}'
printf 'Kosm applied %s and scheduled reconciliation is enabled. Records: %s\n' "${main_sha}" "${backup}"
