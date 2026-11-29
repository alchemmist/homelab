"""Offline, all-or-nothing owner route compilation. No cluster transport."""
import argparse
import importlib
import json
from pathlib import Path
import sys

import yaml

CATALOG = Path(__file__).resolve().parents[2] / 'deploy/public-web/entrances.yaml'
ADAPTERS = {name: f'services.public_entry.routes.{name}'
            for name in ('blog', 'monori', 'wishlist', 'lms')}
MAX_BYTES = 4 * 1024 * 1024
MAX_OBJECTS = 4096


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _snapshot(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('snapshot too large')
    objects = json.loads(raw, object_pairs_hook=_pairs,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if not isinstance(objects, list) or len(objects) > MAX_OBJECTS:
        raise ValueError('invalid snapshot')
    for obj in objects:
        if not isinstance(obj, dict) or not isinstance(obj.get('kind'), str):
            raise ValueError('invalid object')
        # Snapshots must never carry Kubernetes credentials or Secret material.
        if obj['kind'] not in {'Ingress', 'Service', 'Endpoints', 'EndpointSlice',
                               'Middleware', 'IngressRoute', 'ServersTransport'}:
            raise ValueError('unsupported object kind')
    return objects


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', help='sanitized JSON array of owner objects')
    parser.add_argument('--owner', action='append', required=True, choices=tuple(ADAPTERS))
    args = parser.parse_args(argv)
    try:
        if len(set(args.owner)) != len(args.owner):
            raise ValueError('duplicate owner')
        objects = _snapshot(args.snapshot)
        catalog = yaml.safe_load(CATALOG.read_text())
        if not isinstance(catalog, dict):
            raise ValueError('invalid catalog')
        fragments = [importlib.import_module(ADAPTERS[owner]).compile_route(objects, catalog)
                     for owner in args.owner]
        bundle = importlib.import_module('services.public_entry.route_bundle').compose(fragments)
        if not isinstance(bundle, dict) or not isinstance(bundle.get('http'), dict):
            raise ValueError('invalid bundle')
        output = yaml.safe_dump(bundle, sort_keys=True)
    except Exception:
        # Never echo snapshot content, parser diagnostics, or adapter exception payloads.
        print('Route compilation failed; no configuration emitted.', file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
