import copy

import pytest

from ci.quality.moscow_pair_render import check, main, render


def test_real_chart_matrix():
    main()


@pytest.mark.parametrize('mutation', ['hostNetwork', 'hostPort', 'service', 'replicas'])
def test_rejects_fence_regression(mutation):
    docs = render('vpn-transit', ('podRehearsal=true', 'legacyPortOwner=parked'))
    docs += render('traefik-moscow', ('rehearsal=true',))
    docs = copy.deepcopy(docs)
    deployment = next(d for d in docs if d['kind'] == 'Deployment' and
                      d['metadata']['name'] == 'traefik-moscow')
    pod = deployment['spec']['template']['spec']
    if mutation == 'hostNetwork':
        pod['hostNetwork'] = True
    elif mutation == 'hostPort':
        pod['containers'][0]['ports'] = [{'hostPort': 443}]
    elif mutation == 'service':
        next(d for d in docs if d['kind'] == 'Service')['spec']['type'] = 'NodePort'
    else:
        next(d for d in docs if d['kind'] == 'Deployment')['spec']['replicas'] = 1
    with pytest.raises(ValueError):
        check(docs, 0)
