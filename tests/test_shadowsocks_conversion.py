import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

import generate_raw_nodes as g
from node_conversion import shadowsocks_options


def inbound():
    return {'protocol': 'shadowsocks', 'port': 443,
            'settings': {'method': 'aes-128-gcm', 'password': ' synthetic secret '}}


class ShadowsocksConversionTests(unittest.TestCase):
    def test_native_transport_and_audit_preserve_credentials(self):
        data = inbound()
        data['settings'].update(network='udp,tcp', level=0, ivCheck=False)
        data['streamSettings'] = {'network': 'raw', 'security': 'none', 'sockopt': {}}
        data['tag'] = 'server-only-tag'
        result = shadowsocks_options(data, 'fixture')
        self.assertEqual(result['password'], data['settings']['password'])
        self.assertEqual(result['cipher'], data['settings']['method'])
        self.assertIs(result['udp'], True)
        audit = result['_conversion-audit']
        self.assertIn('fixture.settings.password', audit['converted'])
        for key in ('settings.level', 'settings.ivCheck', 'streamSettings.sockopt', 'tag'):
            self.assertIn('fixture.' + key, audit['server-only'])
        self.assertNotIn('synthetic secret', json.dumps(audit))
        self.assertNotIn('server-only-tag', json.dumps(audit))

    def test_absent_optional_fields_have_explicit_udp_derivation(self):
        result = shadowsocks_options(inbound(), 'fixture')
        self.assertIs(result['udp'], False)
        self.assertNotIn('network', result)
        self.assertNotIn('tls', result)
        self.assertTrue(any('default: tcp' in item
                            for item in result['_conversion-audit']['derived']))
        for network, udp in [('tcp', False), ('udp', True), ('tcp,udp', True)]:
            data = inbound()
            data['settings']['network'] = network
            self.assertIs(shadowsocks_options(data, 'fixture')['udp'], udp)

    def test_missing_null_and_invalid_settings_are_rejected_without_values(self):
        variants = []
        data = inbound()
        del data['settings']
        variants.append(data)
        for value in (None, [], False, 'synthetic-secret'):
            variants.append(inbound() | {'settings': value})
        for key in ('method', 'password'):
            data = inbound()
            del data['settings'][key]
            variants.append(data)
            for value in (None, '', False, 0, {}, [], 'synthetic-secret\n'):
                data = inbound()
                data['settings'][key] = value
                variants.append(data)
        for key, values in {
            'network': [None, '', False, 0, [], {}, 'synthetic-secret'],
            'level': [None, False, -1, [], {}],
            'ivCheck': [None, 0, '', [], {}],
        }.items():
            for value in values:
                data = inbound()
                data['settings'][key] = value
                variants.append(data)
        for data in variants:
            with self.subTest(data=data), self.assertRaises(ValueError) as error:
                shadowsocks_options(data, 'fixture')
            self.assertNotIn('synthetic-secret', str(error.exception))

    def test_unsupported_and_malformed_transport_requires_inventory(self):
        variants = [None, False, [], '', {'network': 'ws'}, {'security': 'tls'},
                    {'network': None}, {'network': []}, {'security': None},
                    {'security': {}}, {'sockopt': None}, {'sockopt': []},
                    {'wsSettings': {'path': '/synthetic-secret'}},
                    {'tlsSettings': {'privateKey': 'synthetic-secret'}},
                    {'tcpSettings': {'header': {'type': 'http'}}}]
        for stream in variants:
            with self.subTest(stream=stream), self.assertRaises(ValueError) as error:
                shadowsocks_options(inbound() | {'streamSettings': stream}, 'fixture')
            self.assertNotIn('synthetic-secret', str(error.exception))

    def test_unknown_fields_fail_and_existing_outputs_remain_unchanged(self):
        variants = [inbound() | {'unknown': 'synthetic-secret'}]
        data = inbound()
        data['settings']['unknown'] = {'token': 'synthetic-secret'}
        variants.append(data)
        variants.append(inbound() | {'streamSettings': {
            'network': 'ws', 'security': 'tls', 'wsSettings': {'path': '/synthetic-secret'}}})
        for invalid in variants:
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                host = root / 'hosts/vps-us'
                g.secure_write(host / 'host.env', 'VPS_CLASH_REGION=us\nVPS_HOST=example.test\n')
                g.secure_write(host / 'secrets/xray-inbounds.json',
                               json.dumps({'inbounds': [inbound(), copy.deepcopy(invalid)]}))
                trusted = root / 'trusted.yaml'
                g.secure_write(trusted, 'nodes: []\n')
                outputs = [root / name for name in ('main.yaml', 'raw.yaml', 'nodes.stoverride')]
                for output in outputs:
                    g.secure_write(output, 'old output\n')
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as error:
                    g.main(['--plain', '--hosts-dir', str(root / 'hosts'),
                            '--ansible-host-vars-dir', str(root / 'vars'),
                            '--trusted-nodes-file', str(trusted), '--output', str(outputs[0]),
                            '--raw-output', str(outputs[1]), '--stash-output', str(outputs[2])])
                self.assertNotIn('synthetic-secret', str(error.exception))
                for output in outputs:
                    self.assertEqual(output.read_text(), 'old output\n')


if __name__ == '__main__':
    unittest.main()
