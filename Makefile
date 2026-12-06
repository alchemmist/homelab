export PATH := $(CURDIR)/.quality-tools/bin:$(PATH)
export UV_LOCKED := 1
export PYTHONDONTWRITEBYTECODE := 1

check: graph canary-decision route-format dns-baseline route-content route-services route-assembly route-health survivor-evidence reconciliation-evidence production-witness-contracts ingress-parity observer-policy public-https docs-language ownership yaml python-scopes scripts-q000 deploy-i001 rustfs-return-types \
       javascript workflow shell docker ansible secrets dependencies tests-fast tests-medium \
       python manifests tests-cluster image-cves

production-witness-contracts:
	uv run pytest -q tests/medium/test_production_witness_commands.py tests/medium/test_public_advertised_routes.py tests/medium/test_public_dns_snapshot.py tests/medium/test_public_issued_leaf.py tests/fast/test_entrance_renewal_wire.py tests/medium/test_syncthing_browser_wire.py

ingress-parity:
	@command -v helm >/dev/null || { echo "Helm is required for ingress-parity" >&2; exit 1; }
	uv run pytest -q tests/medium/test_rendered_ingress_parity.py tests/medium/test_nl_source_preserving_fallback.py tests/medium/test_moscow_private_traefik.py tests/fast/test_native_web_bundle.py tests/medium/test_syncthing_browser_publication.py

observer-policy:
	uv run pytest -q tests/fast/test_observer_membership.py tests/fast/test_observer_access.py tests/medium/test_identity.py tests/medium/test_app_iam.py tests/fast/test_browser_auth_policy.py tests/medium/test_native_browser_auth.py

public-https:
	uv run pytest -q tests/medium/test_public_web_entrances.py::test_public_https

setup:
	uv sync --locked
	uv run python -m ci.quality.install_tools
	uv run python -m ci.quality.install_collections

.PHONY: graph-generate graph-validate
graph-generate:
	uv run python -m ci.quality.graph generate

graph-validate:
	uv run python -m ci.quality.graph validate

graph:
	$(MAKE) graph-validate
	uv run python -m ci.quality.workflow_inventory
	uv run python -m ci.quality.contracts
	uv run python -m ci.quality.strict_guard
	uv run python -m ci.quality.check_sim300
	uv run pytest -q tests/fast/test_quality_python_policy.py

ownership:
	uv run python -m ci.check_infrastructure_contracts
	uv run python -m ci.check_source_pointers
	uv run python -m ci.check_operational_entrypoints
	uv run python -m ci.check_vendor_contracts
	uv run python -m ci.check_alert_graphs
	uv run python -m ci.check_failure_alerts
	uv run python -m pytest -q \
	  tests/medium/test_alert_graph_inventory.py \
	  tests/fast/test_alert_graph_panel_ids.py \
	  tests/medium/test_alert_graphs_chart.py \
	  tests/fast/test_infrastructure_contracts.py \
	  tests/fast/test_n8n_failure_alert_policy.py \
	  tests/test_n8n_failure_alerts.py \
	  tests/fast/test_operational_entrypoints.py \
	  tests/fast/test_source_pointers.py \
	  tests/fast/test_vendor_contracts.py

docs-language:
	uv run python -m ci.quality.check_docs_language

yaml:
	uv run python -m ci.quality.check_yaml

python-scopes:
	uv run --locked python -m ci.quality.python_scopes

scripts-q000:
	uv run python -m ci.quality.check_q000_d300

deploy-i001:
	uv run python -m ci.quality.check_i001
	uv run python -m ci.quality.check_f401

rustfs-return-types:
	uv run python -m ci.quality.check_ann201

javascript:
	uv run python -m ci.quality.check_javascript

workflow:
	uv run python -m ci.quality.check_workflow

shell:
	uv run python -m ci.quality.check_shell

docker:
	uv run pytest -q tests/fast/test_quality_source_admission.py -k docker
	uv run python -m ci.quality.check_docker

ansible:
	uv run python -m ci.quality.check_ansible

secrets:
	uv run python -m ci.quality.check_secrets

dependencies:
	uv run pytest -q tests/fast/test_quality_dependency_coverage.py \
	  tests/fast/test_quality_p56_56_node_lock.py
	uv run python -m ci.quality.check_dependencies
	uv run python -m ci.quality.npm_smoke

tests-fast:
	uv run python -m ci.quality.tests fast --isolate-network

tests-medium:
	uv run python -m ci.quality.tests medium --isolate-network

python:
	uv run python -m ci.quality.check_python

manifests:
	uv run python -m ci.quality.charts

tests-cluster:
	uv run python -m ci.quality.tests cluster

.PHONY: public-https check setup graph ownership yaml python-scopes scripts-q000 deploy-i001 \
        rustfs-return-types javascript workflow shell docker ansible secrets dependencies \
        tests-fast tests-medium python manifests tests-cluster image-cves

image-cves:
	uv run python -m ci.quality.image_cves

route-format:
	uv run pytest -q tests/fast/test_entry_route_bundle.py

dns-baseline:
	uv run pytest -q tests/fast/test_public_dns_baseline_identity.py

route-content:
	uv run pytest -q tests/fast/test_entry_route_blog.py tests/fast/test_entry_route_wiki.py tests/fast/test_entry_route_wishlist.py tests/fast/test_entry_route_remark42.py

route-services:
	uv run pytest -q tests/fast/test_entry_route_status.py tests/fast/test_entry_route_format_quorum.py tests/fast/test_entry_route_img_proxy.py tests/fast/test_entry_route_umami.py

route-assembly:
	uv run pytest -q tests/fast/test_public_entry_route_cli.py tests/fast/test_public_entry_ownership.py

route-health:
	uv run pytest -q tests/fast/test_public_entry_resilience.py

survivor-evidence:
	uv run pytest -q tests/fast/test_public_survivor_coverage.py

reconciliation-evidence:
	uv run pytest -q tests/fast/test_public_reconciliation_freeze.py

.PHONY: route-format dns-baseline route-content route-services route-assembly route-health survivor-evidence reconciliation-evidence

.PHONY: canary-decision
canary-decision:
	uv run pytest -q tests/fast/test_public_canary_report.py
