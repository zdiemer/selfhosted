"""The cloudflare-tunnel stack: its plan guard, discovery and the hosts cross-check."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
from run import check_plan
from discover import tunnel_inventory, ORIGIN

spec = importlib.util.spec_from_file_location('provider_drift_tunnel', ROOT / 'drift.py')
drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift)

TUNNEL = '6f2c0000-0000-4000-8000-000000000001'
CNAME = {'type': 'CNAME', 'proxied': True, 'content': TUNNEL + '.cfargotunnel.com', 'name': 'a.example.com'}


def plan(kind, actions, before=None, after=None, address=None):
    return {'complete': True, 'resource_changes': [{
        'address': address or ('cloudflare_dns_record.tunnel["a.example.com"]' if kind == 'cloudflare_dns_record'
                               else 'cloudflare_zero_trust_tunnel_cloudflared_config.shared'),
        'mode': 'managed', 'type': kind, 'change': {'actions': actions, 'before': before, 'after': after}}]}


class TunnelGuard(unittest.TestCase):
    def test_hostnames_may_be_published_and_delisted(self):
        check_plan(plan('cloudflare_dns_record', ['create'], None, CNAME), 'cloudflare-tunnel')
        check_plan(plan('cloudflare_dns_record', ['delete'], CNAME, None), 'cloudflare-tunnel')
        check_plan(plan('cloudflare_dns_record', ['update'], CNAME, dict(CNAME, comment='x')), 'cloudflare-tunnel')
        check_plan(plan('cloudflare_zero_trust_tunnel_cloudflared_config', ['update'], {}, {}), 'cloudflare-tunnel')

    def test_only_proxied_tunnel_cnames(self):
        for bad in [dict(CNAME, type='A', content='192.0.2.1'), dict(CNAME, proxied=False),
                    dict(CNAME, content='elsewhere.example.net')]:
            for actions, before, after in [(['create'], None, bad), (['delete'], bad, None), (['update'], CNAME, bad)]:
                with self.subTest(bad=bad, actions=actions), self.assertRaises(ValueError):
                    check_plan(plan('cloudflare_dns_record', actions, before, after), 'cloudflare-tunnel')

    def test_never_replaced_or_the_config_deleted(self):
        with self.assertRaises(ValueError):
            check_plan(plan('cloudflare_dns_record', ['delete', 'create'], CNAME, CNAME), 'cloudflare-tunnel')
        for actions in [['delete'], ['create'], ['delete', 'create']]:
            with self.subTest(actions=actions), self.assertRaises(ValueError):
                check_plan(plan('cloudflare_zero_trust_tunnel_cloudflared_config', actions, {}, None), 'cloudflare-tunnel')

    def test_other_records_and_stacks_keep_their_rules(self):
        with self.assertRaises(ValueError):  # a record outside tunnel[...]
            check_plan(plan('cloudflare_dns_record', ['create'], None, CNAME, 'cloudflare_dns_record.managed["x"]'),
                       'cloudflare-tunnel')
        with self.assertRaises(ValueError):  # the DNS stack still never deletes
            check_plan(plan('cloudflare_dns_record', ['delete'], CNAME, None), 'cloudflare')
        with self.assertRaises(ValueError):  # nor owns the tunnel
            check_plan(plan('cloudflare_zero_trust_tunnel_cloudflared_config', ['update'], {}, {}), 'cloudflare')
        with self.assertRaises(ValueError):  # adoption stays import-only
            check_plan(plan('cloudflare_dns_record', ['create'], None, CNAME), 'cloudflare-tunnel', adoption=True)


def rule(host, **extra):
    return dict({'hostname': host, 'service': ORIGIN, 'originRequest': {'noTLSVerify': True}}, **extra)


class FakeCloudflare:
    def __init__(self, rules, records, remote=True):
        self.rules, self.records, self.remote = rules, records, remote

    def pages(self, path, key, cloudflare):
        if path == '/zones':
            return [{'id': 'z1', 'name': 'example.com', 'account': {'id': 'acct'}},
                    {'id': 'z2', 'name': 'example.org', 'account': {'id': 'acct'}}]
        if '/cfd_tunnel' in path:
            return [{'id': TUNNEL, 'name': 'shared', 'remote_config': self.remote},
                    {'id': 'other', 'name': 'other', 'remote_config': True}]
        zone = path.split('/')[2]
        return [r for r in self.records if r['zone'] == zone]

    def get(self, path):
        return {'success': True, 'result': {'config': {'ingress': self.rules}}}


def record(rid, zone, name, **extra):
    return dict({'id': rid, 'zone': zone, 'name': name, 'type': 'CNAME', 'proxied': True,
                 'content': TUNNEL + '.cfargotunnel.com'}, **extra)


class TunnelDiscovery(unittest.TestCase):
    catch_all = {'service': 'http_status:404'}

    def test_rule_order_records_and_zones(self):
        api = FakeCloudflare([rule('b.example.com'), rule('example.org'), rule('new.example.com'), self.catch_all],
                             [record('r1', 'z1', 'b.example.com', comment='kept'), record('r2', 'z2', 'example.org'),
                              record('r3', 'z1', 'stale.example.com'),
                              dict(record('r4', 'z1', 'b.example.com'), content='192.0.2.1', type='A')])
        data, odd, orphans = tunnel_inventory(api, 'shared')
        self.assertEqual([h['hostname'] for h in data['hosts']], ['b.example.com', 'example.org', 'new.example.com'])
        self.assertEqual(data['hosts'][0], {'hostname': 'b.example.com', 'record_id': 'r1', 'comment': 'kept'})
        self.assertNotIn('record_id', data['hosts'][2])
        self.assertEqual(data['zones'], {'example.com': 'z1', 'example.org': 'z2'})
        self.assertEqual((data['account_id'], data['tunnel_id']), ('acct', TUNNEL))
        self.assertEqual((odd, orphans), ([], ['stale.example.com']))

    def test_non_uniform_rules_are_reported(self):
        api = FakeCloudflare([rule('a.example.com', path='/api'), rule('b.example.com', service='http://x:80'),
                              rule('c.example.com', originRequest={'noTLSVerify': True, 'httpHostHeader': 'h'}),
                              rule('d.example.com', originRequest={'noTLSVerify': True, 'http2Origin': False}),
                              self.catch_all],
                             [record('r5', 'z1', 'd.example.com', proxied=False)])
        _, odd, _ = tunnel_inventory(api, 'shared')
        self.assertEqual(odd, ['a.example.com', 'b.example.com', 'c.example.com', 'd.example.com (record not proxied)'])

    def test_refusals(self):
        cases = [FakeCloudflare([rule('a.example.com')], []),                        # no catch-all
                 FakeCloudflare([rule('a.other.net'), self.catch_all], []),           # zone not visible
                 FakeCloudflare([rule('a.example.com'), self.catch_all], [], remote=False),
                 FakeCloudflare([rule('a.example.com'), self.catch_all],
                                [record('r1', 'z1', 'a.example.com'), record('r2', 'z1', 'a.example.com')])]
        for api in cases:
            with self.subTest(api=api), self.assertRaises(ValueError):
                tunnel_inventory(api, 'shared')
        with self.assertRaises(ValueError):
            tunnel_inventory(FakeCloudflare([self.catch_all], []), 'missing')


class HostsCrossCheck(unittest.TestCase):
    def test_both_directions_and_served_elsewhere(self):
        inputs = {'hosts': [{'hostname': 'a.example.com'}, {'hostname': 'gone.example.com'},
                            {'hostname': 'both.example.net'}],
                  'served_elsewhere': ['own-tunnel.example.net', 'both.example.net']}
        ingress = {'a.example.com', 'new.example.com', 'own-tunnel.example.net', 'both.example.net'}
        self.assertEqual(drift.tunnel_hosts(inputs, ingress), [
            {'address': 'new.example.com', 'action': 'has an Ingress but no tunnel rule (404 at the edge)'},
            {'address': 'gone.example.com', 'action': 'is on the tunnel but no Ingress serves it (Traefik 404)'},
            {'address': 'both.example.net', 'action': 'is in served_elsewhere and on the tunnel'}])
        self.assertEqual(drift.tunnel_hosts({'hosts': [{'hostname': 'a.example.com'}]}, {'a.example.com'}), [])

    def test_production_inputs_are_consistent(self):
        path = ROOT / 'cloudflare-tunnel' / 'production.json'
        if not path.exists():
            self.skipTest('not adopted yet')
        inputs = json.loads(path.read_text())
        names = [h['hostname'] for h in inputs['hosts']]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(inputs['origin'], ORIGIN)
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(sum(name == z or name.endswith('.' + z) for z in inputs['zones']), 1)


if __name__ == '__main__':
    unittest.main()
