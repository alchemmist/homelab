.PHONY: check setup clean graph graph-generate graph-validate \
        canary-decision route-format dns-baseline route-content route-services route-assembly \
        route-health survivor-evidence reconciliation-evidence public-https \
        ownership yaml python-scopes scripts-q000 deploy-i001 rustfs-return-types \
        javascript workflow shell docker ansible secrets dependencies \
        tests-fast tests-medium python manifests tests-cluster image-cves

export PATH := $(CURDIR)/.quality-tools/bin:$(PATH)

check: graph canary-decision route-format dns-baseline route-content route-services route-assembly route-health survivor-evidence reconciliation-evidence production-witness-contracts ingress-parity observer-policy public-https docs-language ownership yaml python-scopes scripts-q000 deploy-i001 rustfs-return-types \
       javascript workflow shell docker ansible secrets dependencies tests-fast tests-medium \
       python manifests tests-cluster image-cves

production-witness-contracts:
	uv run --locked pytest -q tests/medium/test_production_witness_commands.py tests/medium/test_public_advertised_routes.py tests/medium/test_public_dns_snapshot.py tests/medium/test_public_issued_leaf.py tests/fast/test_entrance_renewal_wire.py tests/medium/test_syncthing_browser_wire.py

ingress-parity:
	@command -v helm >/dev/null || { echo "Helm is required for ingress-parity" >&2; exit 1; }
	uv run --locked pytest -q tests/medium/test_rendered_ingress_parity.py tests/medium/test_nl_source_preserving_fallback.py tests/medium/test_moscow_private_traefik.py tests/fast/test_native_web_bundle.py tests/medium/test_syncthing_browser_publication.py

observer-policy:
	uv run --locked pytest -q tests/fast/test_observer_membership.py tests/fast/test_observer_access.py tests/medium/test_identity.py tests/medium/test_app_iam.py tests/fast/test_browser_auth_policy.py tests/medium/test_native_browser_auth.py

public-https:
	uv run --locked pytest -q tests/medium/test_public_web_entrances.py::test_public_https

clean:
	git clean -fdX -- reports/ .quality-graph/tmp/
	find . -mindepth 1 \
	  \( -name .git -o -name .venv -o -name .quality-tools -o -name node_modules \
	     -o -path ./.agents/local -o -name .pi -o -name .playwright-mcp -o -name vendor -o -name _vendor \
	     -o \( -type d -exec test -e '{}/.git' \; \) \) -prune -o \
	  \( -name __pycache__ -o -name .pytest_cache -o -name .mypy_cache -o -name .ruff_cache \
	     -o -name '*.pyc' -o -name '*.pyo' -o -name .DS_Store \) \
	  -prune -exec git --literal-pathspecs clean -fdX -- {} +

setup:
	uv sync --locked
	uv run --locked python -m ci.quality.install_tools
	uv run --locked python -m ci.quality.install_collections

graph-generate:
	uv run --locked python -m ci.quality.graph generate

graph-validate:
	uv run --locked python -m ci.quality.graph validate

graph:
	$(MAKE) graph-validate
	uv run --locked python -m ci.quality.workflow_inventory
	uv run --locked python -m ci.quality.contracts
	uv run --locked python -m ci.quality.strict_guard
	uv run --locked python -m ci.quality.check_sim300
	uv run --locked pytest -q tests/fast/test_quality_python_policy.py

ownership:
	uv run --locked python -m ci.check_infrastructure_contracts
	uv run --locked python -m ci.check_source_pointers
	uv run --locked python -m ci.check_operational_entrypoints
	uv run --locked python -m ci.check_vendor_contracts
	uv run --locked python -m ci.check_alert_graphs
	uv run --locked python -m ci.check_failure_alerts
	uv run --locked python -m pytest -q \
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
	uv run --locked python -m ci.quality.check_docs_language

yaml:
	uv run --locked python -m ci.quality.check_yaml

python-scopes:
	uv run --locked python -m ci.quality.python_scopes

scripts-q000:
	uv run --locked python -m ci.quality.check_q000_d300

deploy-i001:
	uv run --locked python -m ci.quality.check_i001
	uv run --locked python -m ci.quality.check_f401

rustfs-return-types:
	uv run --locked python -m ci.quality.check_ann201

javascript:
	uv run --locked python -m ci.quality.check_javascript

workflow:
	uv run --locked python -m ci.quality.check_workflow

shell:
	uv run --locked python -m ci.quality.check_shell

docker:
	uv run --locked pytest -q tests/fast/test_quality_source_admission.py -k docker
	uv run --locked python -m ci.quality.check_docker

ansible:
	uv run --locked python -m ci.quality.check_ansible

secrets:
	uv run --locked python -m ci.quality.check_secrets

dependencies:
	uv run --locked pytest -q tests/fast/test_quality_dependency_coverage.py \
	  tests/fast/test_quality_p56_56_node_lock.py
	uv run --locked python -m ci.quality.check_dependencies
	uv run --locked python -m ci.quality.npm_smoke

tests-fast:
	uv run --locked python -m ci.quality.tests fast --isolate-network

tests-medium:
	uv run --locked python -m ci.quality.tests medium --isolate-network

python:
	uv run --locked python -m ci.quality.check_python

manifests:
	uv run --locked python -m ci.quality.charts

tests-cluster:
	uv run --locked python -m ci.quality.tests cluster

image-cves:
	uv run --locked python -m ci.quality.image_cves

route-format:
	uv run --locked pytest -q tests/fast/test_entry_route_bundle.py

dns-baseline:
	uv run --locked pytest -q tests/fast/test_public_dns_baseline_identity.py

route-content:
	uv run --locked pytest -q tests/fast/test_entry_route_blog.py tests/fast/test_entry_route_wiki.py tests/fast/test_entry_route_wishlist.py tests/fast/test_entry_route_remark42.py

route-services:
	uv run --locked pytest -q tests/fast/test_entry_route_status.py tests/fast/test_entry_route_format_quorum.py tests/fast/test_entry_route_img_proxy.py tests/fast/test_entry_route_umami.py

route-assembly:
	uv run --locked pytest -q tests/fast/test_public_entry_route_cli.py tests/fast/test_public_entry_ownership.py

route-health:
	uv run --locked pytest -q tests/fast/test_public_entry_resilience.py

survivor-evidence:
	uv run --locked pytest -q tests/fast/test_public_survivor_coverage.py

reconciliation-evidence:
	uv run --locked pytest -q tests/fast/test_public_reconciliation_freeze.py

canary-decision:
	uv run --locked pytest -q tests/fast/test_public_canary_report.py
