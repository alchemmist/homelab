import sys
from types import SimpleNamespace

import yaml

from services.public_entry import route_cli as cli


def test_success(tmp_path, monkeypatch, capsys):
    snapshot = tmp_path / 'snapshot.json'
    snapshot.write_text('[]')
    calls = []
    def compile_route(objects, catalog):
        calls.append((objects, catalog))
        return {'owner': 'blog'}
    monkeypatch.setitem(sys.modules, cli.ADAPTERS['blog'], SimpleNamespace(compile_route=compile_route))
    monkeypatch.setitem(sys.modules, 'services.public_entry.route_bundle',
                        SimpleNamespace(compose=lambda fragments: {'http': {'routers': {}}}))
    assert cli.main([str(snapshot), '--owner', 'blog']) == 0
    assert yaml.safe_load(capsys.readouterr().out) == {'http': {'routers': {}}}
    assert len(calls) == 1


def test_failure_has_no_partial_output(tmp_path, monkeypatch, capsys):
    snapshot = tmp_path / 'snapshot.json'
    snapshot.write_text('[]')
    def fail(*args):
        raise ValueError('private payload')
    monkeypatch.setitem(sys.modules, cli.ADAPTERS['blog'], SimpleNamespace(compile_route=fail))
    assert cli.main([str(snapshot), '--owner', 'blog']) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'private payload' not in captured.err


def test_secret_and_duplicate_keys_rejected(tmp_path, capsys):
    snapshot = tmp_path / 'snapshot.json'
    for value in ('[{"kind":"Secret"}]', '[{"kind":"Service","kind":"Ingress"}]'):
        snapshot.write_text(value)
        assert cli.main([str(snapshot), '--owner', 'blog']) == 1
        assert capsys.readouterr().out == ''
