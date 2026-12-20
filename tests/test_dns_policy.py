import unittest

from generate_raw_nodes import MIHOMO_CONFIG
from node_io import load_yaml


class DnsPolicyTests(unittest.TestCase):
    def test_vps_domains_are_exempt_from_fake_ip(self):
        dns = load_yaml(MIHOMO_CONFIG)["dns"]
        self.assertEqual(dns["fake-ip-filter-mode"], "blacklist")
        for domain in ("+.aitacoo.com", "+.yzznode.com"):
            with self.subTest(domain=domain):
                self.assertIn(domain, dns["fake-ip-filter"])
