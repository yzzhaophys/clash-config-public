"""Canonical managed IDs preserve protocol data and special input boundaries."""
import json
from pathlib import Path
import tempfile
import unittest

import generate_raw_nodes as generator


class ManagedHostIDsTests(unittest.TestCase):
    def test_legacy_and_renamed_source_generate_identical_nodes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "hosts" / "vps-test"
            client = source / "secrets" / "client"
            client.mkdir(parents=True)
            (source / "host.env").write_text("VPS_CLASH_REGION=us\n")
            (client / "clash-nodes.yaml").write_text(json.dumps({"proxies": [
                {"type": "socks5", "server": "test.invalid", "port": 1080,
                 "username": "fixture", "password": " test value ", "udp": False}
            ]}))
            public = root / "public"
            public.mkdir()
            (public / "test.yml").write_text("vps_clash_region: jp\nvps_clash_allow_relay: false\n")
            old = generator.collect_proxies(source.parent, public)
            self.assertIn("JP", old[0]["name"])
            self.assertEqual(old[0]["_physical-node-id"], "test")
            self.assertEqual(old[0]["password"], " test value ")
            self.assertIs(old[0]["udp"], False)
            source.rename(source.parent / "test")
            new = generator.collect_proxies(source.parent, public)
            self.assertEqual(old, new)
            inputs = generator.input_paths(source.parent, root / "trusted.yaml", public)
            self.assertIn(public / "test.yml", inputs)
            self.assertEqual(generator.proxy_source_directory(new[0]), "test")

    def test_duplicate_active_ids_and_public_declarations_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("vps-test", "test"):
                path = root / name
                path.mkdir()
                (path / "host.env").write_text("VPS_CLASH_REGION=jp\n")
            with self.assertRaises(ValueError):
                generator.managed_host_directories(root)
            (root / "test.yml").write_text("{}")
            (root / "vps-test.yml").write_text("{}")
            with self.assertRaises(ValueError):
                generator.managed_host_vars_path(root, "test")

    def test_special_sources_stay_outside_managed_discovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("debian-landing-jp-01", "alpine-relay-us-01", "vps-template"):
                path = root / name
                path.mkdir()
                (path / "host.env").write_text("VPS_CLASH_ORDER=invalid\n")
            self.assertEqual(generator.collect_proxies(root), [])

    def test_udp_derivation_requires_managed_private_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            host = root / "hosts" / "test"
            source = host / "secrets" / "xray-inbounds.json"
            source.parent.mkdir(parents=True)
            (host / "host.env").write_text(
                "VPS_HOST=test.invalid\nVPS_CLASH_REGION=jp\nVPS_PROFILE=standard_vps\n"
            )
            source.write_text(json.dumps({"inbounds": [{
                "protocol": "vless", "port": 443,
                "settings": {"clients": [{"id": "fixture"}], "decryption": "none"},
                "streamSettings": {"network": "tcp", "security": "tls",
                                   "tlsSettings": {"alpn": ["http/1.1"]}},
            }]}))

            def collect():
                node, = generator.collect_proxies(host.parent, root)
                return node

            self.assertNotIn("udp", collect())
            profile = root / "test.yml"
            profile.write_text("vps_profile: standard_vps\n")
            node = collect()
            self.assertIs(node["udp"], True)
            self.assertNotIn("packet-encoding", node)
            self.assertEqual(node["alpn"], ["http/1.1"])
            self.assertTrue(any("udp: true" in s for s in node["_conversion-audit"]["derived"]))
            inventory = host / "secrets/client/clash-nodes.yaml"
            inventory.parent.mkdir()
            for options in ({}, {"udp": False, "packet-encoding": "xudp"}):
                inventory.write_text(json.dumps({"proxies": [{
                    "type": "vless", "server": "test.invalid", "port": 443,
                    "uuid": "fixture", "network": "tcp", "tls": True, **options,
                }]}))
                result = collect()
                self.assertEqual({k: result[k] for k in ("udp", "packet-encoding") if k in result},
                                 options)
            inventory.unlink()
            legacy = host / "config/xray/test.json"
            legacy.parent.mkdir(parents=True)
            source.rename(legacy)
            self.assertNotIn("udp", collect())

    def test_udp_requires_explicit_tcp_tls_and_no_flow(self):
        def convert(stream, client, settings):
            return generator.xray_options(
                {"protocol": "vless", "settings": settings, "streamSettings": stream},
                client, "fixture", standard_vps=True,
            )

        tls = {"network": "tcp", "security": "tls"}
        plain = {"decryption": "none"}
        for stream, client, settings in (
            ({"security": "tls"}, {}, plain), ({"network": "tcp"}, {}, plain),
            ({**tls, "network": "ws"}, {}, plain), (tls, {"flow": "xtls-rprx-vision"}, plain),
            (tls, {}, {}), (tls, {}, {"decryption": None}),
        ):
            with self.subTest(stream=stream, client=client, settings=settings):
                self.assertNotIn("udp", convert(stream, client, settings))
        result = convert(tls, {"flow": ""}, plain)
        self.assertIs(result["udp"], True)
        self.assertEqual(result["flow"], "")
        for invalid in (None, False, [], 0):
            with self.assertRaises(ValueError):
                convert(tls, {"flow": invalid}, plain)
