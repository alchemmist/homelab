"""Check the monorepo release boundary instead of the retired repository graph."""

from pathlib import Path

import yaml


def test_release_is_scoped_and_gated():
    root = Path(__file__).resolve().parents[3]
    path = '.github/workflows/socrat-bot-release.yml'
    workflow = yaml.safe_load((root / path).read_text())
    events = workflow.get('on', workflow.get(True))
    assert set(events) == {'push', 'workflow_dispatch'}
    assert events['push'] == {'branches': ['main'], 'paths': ['services/socrat-bot/**', path]}
    assert workflow['permissions'] == {'contents': 'read'}
    jobs = workflow['jobs']
    assert jobs['publish']['needs'] == 'test'
    assert jobs['publish']['if'] == "github.ref == 'refs/heads/main'"
    assert 'pytest -q' in jobs['test']['steps'][-1]['run']
    assert 'secrets.' not in str(jobs['test'])
