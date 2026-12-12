import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

import generate_raw_nodes as generator


class GeneratorTests(unittest.TestCase):
    def test_managed_xray_ss2022_supports_multiple_chain_exit_protocols(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-us"
            source = host_dir / "secrets" / "xray-inbounds.json"
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps({"inbounds": [{
                "protocol": "shadowsocks", "port": 1080,
                "settings": {"method": "2022-blake3-aes-128-gcm",
                             "password": "AAAAAAAAAAAAAAAAAAAAAA==", "network": "tcp,udp"},
            }]}))
            env = {"VPS_CLASH_REGION": "us", "VPS_HOST": "us.example",
                   "VPS_CLASH_ALLOW_RELAY": "false",
                   "VPS_CLASH_CHAIN_EXIT_PROTOCOL": "hysteria2,ss"}
            nodes = generator.xray_nodes(host_dir, env, {})
            self.assertEqual(len(nodes), 1)
            self.assertEqual(nodes[0]["type"], "ss")
            self.assertTrue(nodes[0]["udp"])
            relay = {"name": generator.node_name("jp", "hysteria2", 0, "Core"),
                     "type": "hysteria2", "_allow-relay": True,
                     "_relay-protocol": "hysteria2", "_physical-node-id": "jp-relay"}
            self.assertEqual(len(generator.chain_candidates([nodes[0], relay])), 1)

            source.write_text(json.dumps({"inbounds": [{
                "protocol": "shadowsocks", "port": 1080,
                "settings": {"method": "2022-blake3-aes-128-gcm",
                             "password": "invalid-secret", "network": "tcp,udp"},
            }]}))
            with self.assertRaisesRegex(ValueError, "SS2022 cipher") as error:
                generator.xray_nodes(host_dir, env, {})
            self.assertNotIn("invalid-secret", str(error.exception))

    def test_same_region_general_chain_can_use_a_distinct_landing(self) -> None:
        dialer = {
            "name": generator.node_name("us", "vless", 0, "Core"),
            "type": "vless",
            "_allow-relay": True,
            "_relay-protocol": "vless",
            "_physical-node-id": "vps-us-relay",
        }
        exit_proxy = {
            "name": generator.node_name("us", "vless", 1, "Exit"),
            "type": "vless",
            "_allow-chain-exit": True,
            "_chain-exit-protocol": "vless",
            "_physical-node-id": "vps-us-landing",
        }

        candidates = generator.chain_candidates([dialer, exit_proxy])

        self.assertEqual(candidates, [(exit_proxy, dialer)])
        self.assertEqual(generator.route_key(candidates[0]), ("US", "US"))
        config = generator.load_yaml(generator.MIHOMO_CONFIG)
        chain_group = next(
            group for group in config["proxy-groups"] if group["name"] == "🇺🇸.Chain-[US]"
        )
        self.assertRegex(generator.chain_name(*candidates[0]), chain_group["filter"])

    def test_homeip_route_is_case_insensitive(self) -> None:
        dialer = {
            "name": generator.node_name("jp", "vless", 0, "Core"),
            "type": "vless",
            "_allow-relay": True,
            "_relay-protocol": "vless",
            "_physical-node-id": "vps-jp",
        }
        exit_proxy = {
            "name": generator.node_name("us", "vless", 0, "HomeIP"),
            "type": "vless",
            "_allow-chain-exit": True,
            "_chain-exit-protocol": "vless",
            "_physical-node-id": "vps-us-homeip",
        }

        selected = generator.select_routes(
            [dialer, exit_proxy],
            "us.homeip<-JP",
        )

        self.assertEqual(len(selected), 1)
        self.assertEqual(generator.route_key(selected[0]), ("US.HomeIP", "JP"))

    def test_direct_exit_capability_is_encoded_in_node_name_only(self) -> None:
        name = generator.node_name(
            "us",
            "vless",
            0,
            "Core",
            allow_direct_exit=False,
        )

        self.assertIn("[Direct=false]", name)
        self.assertEqual(generator.node_meta(name)["direct"], "false")

    def test_parse_number_order_requires_a_complete_unique_permutation(self) -> None:
        self.assertEqual(generator.parse_number_order("3,1,2", 3), [2, 0, 1])
        self.assertEqual(generator.parse_number_order("", 3), [0, 1, 2])
        for value in ("1,1,2", "1,2", "1,2,4", "1,,2,3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                generator.parse_number_order(value, 3)

    def test_default_order_places_h2_before_vless_within_each_region(self) -> None:
        proxies = [
            {"name": generator.node_name("us", "vless", 0), "type": "vless"},
            {"name": generator.node_name("jp", "vless", 0), "type": "vless"},
            {"name": generator.node_name("us", "ss", 0), "type": "ss"},
            {"name": generator.node_name("us", "hysteria2", 0), "type": "hysteria2"},
            {"name": generator.node_name("jp", "hysteria2", 0), "type": "hysteria2"},
        ]

        ordered = generator.prioritize_h2_before_vless(proxies)

        self.assertEqual(
            [proxy["name"] for proxy in ordered],
            [
                proxies[3]["name"],
                proxies[4]["name"],
                proxies[2]["name"],
                proxies[0]["name"],
                proxies[1]["name"],
            ],
        )
        self.assertEqual(proxies[0]["type"], "vless")

    def test_protocol_indexes_align_by_physical_node_and_reserve_multiple_slots(self) -> None:
        def proxy(host: str, protocol: str, index: int, *, direct: bool = True):
            return {
                "name": generator.node_name(
                    "jp", protocol, index, "Core",
                    allow_direct_exit=direct,
                ),
                "type": protocol,
                "_physical-node-id": host,
            }

        proxies = [
            proxy("host-a", "vless", 0),
            proxy("host-a", "ss", 0, direct=False),
            proxy("host-a", "hysteria2", 0),
            proxy("host-b", "vless", 1),
            proxy("host-b", "hysteria2", 1),
            proxy("host-c", "vless", 2),
            proxy("host-c", "vless", 3),
            proxy("host-c", "hysteria2", 2),
            proxy("host-d", "ss", 1),
            proxy("host-d", "vless", 4),
            proxy("host-d", "hysteria2", 3),
        ]

        generator.align_node_indices_by_physical_node(proxies)
        self.assertEqual(
            [generator.node_meta(proxy["name"])["idx"] for proxy in proxies],
            ["00", "00", "00", "01", "01", "02", "03", "02", "04", "04", "04"],
        )
        host_a_ss = next(proxy for proxy in proxies if proxy["type"] == "ss")
        self.assertEqual(generator.node_meta(host_a_ss["name"])["direct"], "false")
        self.assertEqual(
            [
                generator.node_meta(proxy["name"])["idx"]
                for proxy in proxies
                if proxy["_physical-node-id"] == "host-a"
            ],
            ["00", "00", "00"],
        )
        host_a_ss["_allow-direct-exit"] = False
        host_a_ss["_allow-chain-exit"] = True
        host_b_vless = next(
            proxy for proxy in proxies
            if proxy["_physical-node-id"] == "host-b" and proxy["type"] == "vless"
        )
        host_b_vless["_allow-relay"] = True
        generator.validate_generated_against_config(
            proxies,
            [(host_a_ss, host_b_vless)],
        )

    def test_interactive_can_disable_ss_direct_exit_without_disabling_chains(self) -> None:
        ss_exit = {
            "name": generator.node_name("us", "ss", 0, "Exit"),
            "type": "ss",
            "server": "ss.example",
            "port": 443,
            "cipher": "aes-128-gcm",
            "password": "fixture-password",
            "_allow-direct-exit": True,
            "_allow-chain-exit": True,
            "_chain-exit-protocol": "ss",
            "_physical-node-id": "us-ss-exit",
        }
        relay = {
            "name": generator.node_name("jp", "vless", 0, "Core"),
            "type": "vless",
            "server": "relay.example",
            "port": 443,
            "uuid": "fixture-uuid",
            "_allow-direct-exit": True,
            "_allow-relay": True,
            "_allow-chain-exit": False,
            "_relay-protocol": "vless",
            "_physical-node-id": "jp-relay",
        }
        second_relay = {
            "name": generator.node_name("hk", "vless", 0, "Core"),
            "type": "vless",
            "server": "second-relay.example",
            "port": 443,
            "uuid": "fixture-uuid-2",
            "_allow-direct-exit": True,
            "_allow-relay": True,
            "_allow-chain-exit": False,
            "_relay-protocol": "vless",
            "_physical-node-id": "hk-relay",
        }

        with mock.patch(
            "builtins.input",
            side_effect=["", "n", "2", "1", "3,2,1", "2,1"],
        ):
            proxies, output_format, chains = generator.interactive_selection(
                [ss_exit, relay, second_relay]
            )

        self.assertEqual(output_format, "template")
        self.assertEqual(proxies, [second_relay, relay, ss_exit])
        self.assertFalse(ss_exit["_allow-direct-exit"])
        self.assertIn("[Direct=false]", ss_exit["name"])
        self.assertTrue(relay["_allow-direct-exit"])
        self.assertNotIn("Direct=false", relay["name"])
        self.assertEqual(
            chains,
            [(ss_exit, second_relay), (ss_exit, relay)],
        )

        groups = generator.load_mihomo_proxy_groups(generator.MIHOMO_CONFIG)
        self.assertFalse(
            generator._group_matches_proxy(
                groups["🇺🇸.DirectExit-[US]"], ss_exit["name"]
            )
        )
        self.assertTrue(
            generator._group_matches_proxy(
                groups["🇯🇵.DirectExit-[JP]"], relay["name"]
            )
        )
        generator.validate_generated_against_config(proxies, chains)

    def test_interactive_ss_direct_exit_defaults_to_node_capabilities(self) -> None:
        ss_proxy = {
            "name": generator.node_name(
                "us", "ss", 0, "Exit", allow_direct_exit=False
            ),
            "type": "ss",
            "_allow-direct-exit": False,
        }
        with mock.patch("builtins.input", return_value=""):
            result = generator.interactive_ss_direct_exit([ss_proxy])

        self.assertIs(result[0], ss_proxy)
        self.assertFalse(ss_proxy["_allow-direct-exit"])
        self.assertEqual(generator.node_meta(ss_proxy["name"])["direct"], "false")


    def test_trusted_nodes_are_loaded_with_explicit_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "trusted-nodes.yaml"
            source.write_text(
                yaml.safe_dump(
                    {
                        "nodes": [
                            {
                                "id": "trusted-us-01",
                                "name": "US NAT VLESS 01",
                                "region": "US",
                                "allow-relay": False,
                                "allow-chain-exit": False,
                                "allow-direct-exit": True,
                                "proxy": {
                                    "type": "vless",
                                    "server": "trusted.example",
                                    "port": 443,
                                    "uuid": "trusted-uuid",
                                },
                            }
                        ]
                    }
                )
            )

            nodes = generator.load_trusted_nodes(source, {})

        self.assertEqual(len(nodes), 1)
        meta = generator.node_meta(nodes[0]["name"])
        self.assertEqual(meta["region"], "US")
        self.assertEqual(meta["role"], "Exit")
        self.assertEqual(meta["proto"], "VLESS")
        self.assertIsNone(meta["trusted"])
        self.assertEqual(nodes[0]["name"], "VPS-[US.Exit]-VLESS-00-(美国出口节点)")
        self.assertFalse(nodes[0]["_allow-relay"])
        self.assertTrue(nodes[0]["_allow-direct-exit"])
        self.assertFalse(nodes[0]["_allow-chain-exit"])
        self.assertNotIn("_allow-download", nodes[0])
        self.assertNotIn("_allow-showip", nodes[0])

    def test_removed_trusted_capability_fields_do_not_affect_generated_nodes(self) -> None:
        source = {
            "id": "trusted-us-legacy",
            "region": "US",
            "allow-chain-exit": True,
            "allow-showip": True,
            "allow-download": True,
            "proxy": {
                "type": "vless",
                "server": "trusted.example",
                "port": 443,
                "uuid": "trusted-uuid",
            },
        }

        node = generator.normalize_trusted_nodes(
            [source], {}, Path("trusted-nodes.yaml")
        )[0]

        self.assertTrue(node["_allow-chain-exit"])
        self.assertNotIn("_allow-showip", node)
        self.assertNotIn("_allow-download", node)
        self.assertNotIn("[ShowIP=true]", node["name"])
        self.assertNotIn("[Download=true]", node["name"])

    def test_generated_names_match_current_mihomo_filters(self) -> None:
        exit_proxy = {
            "name": generator.node_name(
                "us", "vless", 0, "HomeIP"
            ),
            "_allow-direct-exit": True,
            "_allow-chain-exit": True,
            "_chain-exit-protocol": "vless",
            "_physical-node-id": "vps-us-homeip",
        }
        dialer = {
            "name": generator.node_name("jp", "vless", 0, "Core"),
            "_allow-relay": True,
            "_relay-protocol": "vless",
            "_physical-node-id": "vps-jp-core",
        }
        groups = generator.load_mihomo_proxy_groups()
        homeip_direct = groups["🇺🇸.DirectExit-[US.HomeIP]"]
        homeip_chain = groups["🇺🇸.Chain-[US.HomeIP]"]
        chain = generator.chain_name(exit_proxy, dialer)
        self.assertTrue(generator._group_matches_proxy(homeip_direct, exit_proxy["name"]))
        self.assertTrue(generator._group_matches_proxy(homeip_chain, chain))
        self.assertFalse(any("ShowIP" in name or "Download" in name for name in groups))
        generator.validate_generated_against_config(
            [exit_proxy, dialer], [(exit_proxy, dialer)]
        )

    def test_generated_chain_is_rejected_when_mihomo_filter_changes(self) -> None:
        exit_proxy = {
            "name": generator.node_name("us", "vless", 0, "Exit"),
            "_allow-chain-exit": True,
            "_chain-exit-protocol": "vless",
            "_physical-node-id": "vps-us-exit",
        }
        dialer = {
            "name": generator.node_name("jp", "vless", 0, "Core"),
            "_allow-relay": True,
            "_relay-protocol": "vless",
            "_physical-node-id": "vps-jp-core",
        }
        with tempfile.TemporaryDirectory() as directory:
            template = Path(directory) / "home.yaml"
            source = generator.load_yaml(generator.MIHOMO_CONFIG)
            group = next(
                group
                for group in source["proxy-groups"]
                if group["name"].endswith(".Chain-[US]")
            )
            group["filter"] = r"(?i)^NO_MATCH$"
            template.touch(mode=0o600)
            template.write_text(
                yaml.safe_dump(source, allow_unicode=True), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "未命中 Mihomo 配置筛选"):
                generator.validate_generated_against_config(
                    [exit_proxy, dialer], [(exit_proxy, dialer)], template
                )

    def test_mihomo_config_failure_keeps_existing_template_output(self) -> None:
        proxy = {
            "name": generator.node_name("us", "vless", 0, "Exit"),
            "type": "vless",
            "server": "edge.example",
            "port": 443,
            "uuid": "uuid",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = root / "home.yaml"
            source = generator.load_yaml(generator.MIHOMO_CONFIG)
            group = next(
                group
                for group in source["proxy-groups"]
                if group["name"].endswith(".DirectExit-[US]")
            )
            group["filter"] = r"(?i)^NO_MATCH$"
            template.touch(mode=0o600)
            template.write_text(
                yaml.safe_dump(source, allow_unicode=True), encoding="utf-8"
            )
            output = root / "generated.yaml"
            output.write_text("old output\n", encoding="utf-8")
            with (
                mock.patch.object(generator, "collect_proxies", return_value=[proxy]),
                mock.patch.object(generator, "load_trusted_nodes", return_value=[]),
                self.assertRaisesRegex(SystemExit, "Mihomo 配置"),
            ):
                generator.main(
                    [
                        "--template",
                        "--mihomo-config",
                        str(template),
                        "--output",
                        str(output),
                    ]
                )
            self.assertEqual(output.read_text(encoding="utf-8"), "old output\n")

    def test_trusted_homeip_can_relay_when_enabled(self) -> None:
        source = {
            "id": "trusted-jp-homeip",
            "region": "JP",
            "exit-type": "homeip",
            "allow-relay": True,
            "allow-chain-exit": True,
            "proxy": {
                "type": "vless",
                "server": "trusted.example",
                "port": 443,
                "uuid": "trusted-uuid",
            },
        }
        node = generator.normalize_trusted_nodes(
            [source], {}, Path("trusted-nodes.yaml")
        )[0]

        self.assertEqual(generator.node_meta(node["name"])["role"], "HomeIP")
        self.assertTrue(node["_allow-relay"])
        self.assertNotIn("[ShowIP=true]", node["name"])

        config = generator.load_yaml(generator.MIHOMO_CONFIG)
        homeip_group = next(
            group
            for group in config["proxy-groups"]
            if group["name"] == "🇯🇵.DirectExit-[JP.HomeIP]"
        )
        self.assertRegex(node["name"], homeip_group["filter"])
        self.assertFalse(any(
            "ShowIP" in group["name"] or "Download" in group["name"]
            for group in config["proxy-groups"]
        ))

        landing_source = {
            "id": "trusted-us-landing",
            "region": "US",
            "exit-type": "general",
            "allow-chain-exit": True,
            "proxy": {
                "type": "vless",
                "server": "landing.example",
                "port": 443,
                "uuid": "landing-uuid",
            },
        }
        landing = generator.normalize_trusted_nodes(
            [landing_source], {}, Path("trusted-nodes.yaml")
        )[0]
        candidates = generator.chain_candidates([node, landing])
        self.assertEqual(candidates, [(landing, node)])
        generator.validate_generated_against_config([node, landing], candidates)

    def test_self_hosted_homeip_can_relay_when_enabled(self) -> None:
        capabilities = generator.host_capabilities(
            Path("vps-jp-homeip"),
            {
                "VPS_CLASH_REGION": "jp",
                "VPS_CLASH_EXIT_TYPE": "homeip",
                "VPS_CLASH_ALLOW_RELAY": "true",
                "VPS_CLASH_ALLOW_DIRECT_EXIT": "false",
                "VPS_CLASH_ALLOW_CHAIN_EXIT": "false",
            },
        )

        self.assertTrue(capabilities["allow_relay"])
        self.assertEqual(generator.capability_role(capabilities), "HomeIP")

    def test_trusted_socks5_is_supported_with_authentication(self) -> None:
        nodes = generator.normalize_trusted_nodes(
            [
                {
                    "id": "trusted-us-01",
                    "region": "US",
                    "proxy": {
                        "type": "socks5",
                        "server": "nat.example",
                        "port": 1080,
                        "username": "nat-user",
                        "password": "nat-password",
                        "udp": True,
                    },
                }
            ],
            {},
            Path("trusted-nodes.yaml"),
        )

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nodes.yaml"
            generator.write_template(nodes, [], output)
            rendered = yaml.safe_load(output.read_text())["proxies"][0]

        self.assertEqual(rendered["type"], "socks5")
        self.assertEqual(rendered["name"], "VPS-[US.Exit]-SOCKS5-00-(美国出口节点)")
        self.assertEqual(rendered["username"], "nat-user")
        self.assertFalse(nodes[0]["_allow-relay"])
        self.assertFalse(nodes[0]["_allow-chain-exit"])

    def test_trusted_socks5_rejects_anonymous_authentication(self) -> None:
        with self.assertRaisesRegex(ValueError, "不能使用匿名认证"):
            generator.normalize_trusted_nodes(
                [
                    {
                        "id": "trusted-us-01",
                        "region": "US",
                        "proxy": {
                            "type": "socks5",
                            "server": "nat.example",
                            "port": 1080,
                        },
                    }
                ],
                {},
                Path("trusted-nodes.yaml"),
            )


    def test_trusted_file_rejects_false_list_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "trusted-nodes.yaml"
            source.write_text("nodes: false\n")
            with self.assertRaisesRegex(ValueError, "nodes 必须是列表"):
                generator.load_trusted_nodes(source, {})

            source.write_text("false\n")
            with self.assertRaisesRegex(ValueError, "顶层必须是映射"):
                generator.load_trusted_nodes(source, {})

    def test_trusted_nodes_use_host_var_naming(self) -> None:
        nodes = generator.normalize_trusted_nodes(
            [
                {
                    "id": "trusted-us",
                    "name": "VPS-[US.Core]-source",
                    "region": "US",
                    "proxy": {
                        "type": "vless",
                        "server": "trusted.example",
                        "port": 443,
                        "uuid": "trusted-uuid",
                    },
                }
            ],
            {},
            Path("trusted-nodes.yaml"),
        )

        self.assertEqual(nodes[0]["name"], "VPS-[US.Exit]-VLESS-00-(美国出口节点)")
        self.assertIsNone(generator.node_meta(nodes[0]["name"])["trusted"])

    def test_trusted_nodes_require_scalar_identity_server_and_credentials(self) -> None:
        invalid_nodes = (
            (
                {
                    "id": None,
                    "region": "US",
                    "proxy": {
                        "type": "vless",
                        "server": "trusted.example",
                        "port": 443,
                        "uuid": "uuid",
                    },
                },
                "id",
            ),
            (
                {
                    "id": "trusted-us",
                    "region": "US",
                    "proxy": {
                        "type": "vless",
                        "server": {"host": "trusted.example"},
                        "port": 443,
                        "uuid": "uuid",
                    },
                },
                "server",
            ),
            (
                {
                    "id": "trusted-us",
                    "region": "US",
                    "proxy": {
                        "type": "vless",
                        "server": "trusted.example",
                        "port": 443,
                    },
                },
                "uuid",
            ),
            (
                {
                    "id": "trusted-us",
                    "region": "US",
                    "proxy": {
                        "type": "hysteria2",
                        "server": "trusted.example",
                        "port": 443,
                    },
                },
                "password",
            ),
        )
        for source, message in invalid_nodes:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    generator.normalize_trusted_nodes(
                        [source],
                        {},
                        Path("trusted-nodes.yaml"),
                    )

    def test_trusted_nodes_show_trust_file_as_interactive_source(self) -> None:
        proxy = {
            "name": "VPS-[US.Exit]-VLESS-00-(美国出口节点)",
            "_physical-node-id": "trusted:trusted-us",
        }

        self.assertEqual(
            generator.interactive_proxy_label(proxy),
            "VPS-[US.Exit]-VLESS-00-(美国出口节点)（来源文件: trusted-nodes.yaml）",
        )

    def test_direct_source_region_rejects_virtual_codes(self) -> None:
        with self.assertRaisesRegex(ValueError, "两位国家代码"):
            generator.normalize_trusted_nodes(
                [
                    {
                        "id": "unknown",
                        "region": "XX",
                        "proxy": {
                            "type": "vless",
                            "server": "trusted.example",
                            "port": 443,
                        },
                    }
                ],
                {},
                Path("trusted-nodes.yaml"),
            )

    def test_trusted_file_rejects_proxies_format(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "trusted-nodes.yaml"
            source.write_text("proxies: []\n")

            with self.assertRaisesRegex(ValueError, "只支持 nodes"):
                generator.load_trusted_nodes(source, {})

    def test_duplicate_anchor_is_rejected(self) -> None:
        name = generator.node_name("us", "vless", 0, "Exit")
        with self.assertRaisesRegex(ValueError, "anchor 重复"):
            generator.ensure_unique_anchors([{"name": name}, {"name": name}])

    def test_template_quotes_imported_mapping_keys(self) -> None:
        injected_key = "x : 1 }\ninjected: true #"
        proxy = {
            "name": generator.node_name("us", "vless", 0, "Exit"),
            "type": "vless",
            "server": "edge.example",
            "port": 443,
            "uuid": "uuid",
            injected_key: "kept-as-data",
            "ws-opts": {"headers": {injected_key: "nested-data"}},
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "template.yaml"
            generator.write_template([proxy], [], output)
            parsed = yaml.safe_load(output.read_text())

        self.assertNotIn("injected", parsed)
        self.assertEqual(parsed["proxies"][0][injected_key], "kept-as-data")
        self.assertEqual(
            parsed["proxies"][0]["ws-opts"]["headers"][injected_key],
            "nested-data",
        )

    def test_outputs_reject_non_string_proxy_keys_cleanly(self) -> None:
        proxy = {
            "name": generator.node_name("us", "vless", 0, "Exit"),
            "type": "vless",
            "server": "edge.example",
            "port": 443,
            "uuid": "uuid",
            1: "invalid-key",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for writer, filename in (
                (lambda path: generator.write_template([proxy], [], path), "template.yaml"),
                (lambda path: generator.write_plain([proxy], path), "plain.yaml"),
            ):
                with self.subTest(filename=filename):
                    with self.assertRaisesRegex(ValueError, "字段名必须是字符串"):
                        writer(root / filename)

    def test_reality_flow_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-us"
            source = host_dir / "secrets" / "xray-inbounds.json"
            source.parent.mkdir(parents=True)
            source.write_text(
                json.dumps(
                    {
                        "inbounds": [
                            {
                                "protocol": "vless",
                                "port": 443,
                                "settings": {
                                    "clients": [
                                        {
                                            "id": "reality-uuid",
                                            "flow": "xtls-rprx-vision",
                                            "encryption": "none",
                                        }
                                    ]
                                },
                                "streamSettings": {
                                    "network": "tcp",
                                    "security": "reality",
                                    "realitySettings": {
                                        "serverNames": ["edge.example"],
                                        "publicKey": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
                                        "shortIds": ["01"],
                                        "fingerprint": "firefox",
                                    },
                                },
                            }
                        ]
                    }
                )
            )

            nodes = generator.xray_nodes(
                host_dir,
                {"VPS_CLASH_REGION": "us", "VPS_HOST": "edge.example"},
                {},
            )

        self.assertEqual(nodes[0]["flow"], "xtls-rprx-vision")
        self.assertEqual(nodes[0]["reality-opts"]["public-key"],
                         "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8")

    def test_tls_xray_node_requires_explicit_connection_host(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-us"
            source = host_dir / "secrets" / "xray-inbounds.json"
            source.parent.mkdir(parents=True)
            source.write_text(
                json.dumps(
                    {
                        "inbounds": [
                            {
                                "protocol": "vless",
                                "port": 443,
                                "settings": {"clients": [{"id": "uuid"}]},
                                "streamSettings": {
                                    "security": "tls",
                                    "tlsSettings": {},
                                },
                            }
                        ]
                    }
                )
            )

            with self.assertRaisesRegex(ValueError, "VPS_HOST"):
                generator.xray_nodes(
                    host_dir,
                    {"VPS_CLASH_REGION": "us"},
                    {},
                )

    def test_invalid_xray_json_is_not_silently_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-us"
            source = host_dir / "secrets" / "xray-inbounds.json"
            source.parent.mkdir(parents=True)
            source.write_text("not-json")

            with self.assertRaisesRegex(ValueError, "有效的 Xray JSON"):
                generator.xray_nodes(
                    host_dir,
                    {"VPS_CLASH_REGION": "us"},
                    {},
                )

    def test_client_inventory_is_authoritative_and_validated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-nat"
            inventory = host_dir / "client" / "clash-nodes.yaml"
            inventory.parent.mkdir(parents=True)
            env = {"VPS_CLASH_REGION": "jp"}

            inventory.write_text("- not-a-mapping\n")
            with self.assertRaisesRegex(ValueError, "顶层必须是映射"):
                generator.client_inventory_nodes(host_dir, env, {})

            inventory.write_text(
                yaml.safe_dump(
                    {
                        "proxies": [
                            {
                                "type": "vless",
                                "server": "public.example",
                                "port": 70000,
                                "uuid": "uuid",
                            }
                        ]
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "1-65535"):
                generator.client_inventory_nodes(host_dir, env, {})

            inventory.write_text("proxies: false\n")
            with self.assertRaisesRegex(ValueError, "proxies 必须是列表"):
                generator.client_inventory_nodes(host_dir, env, {})

            inventory.write_text("proxies: []\n")
            self.assertEqual(generator.client_inventory_nodes(host_dir, env, {}), [])

    def test_client_inventory_rejects_chains_and_missing_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-nat"
            inventory = host_dir / "client" / "clash-nodes.yaml"
            inventory.parent.mkdir(parents=True)
            env = {"VPS_CLASH_REGION": "jp"}

            inventory.write_text(
                yaml.safe_dump(
                    {
                        "proxies": [
                            {
                                "type": "vless",
                                "server": "public.example",
                                "port": 443,
                                "uuid": "uuid",
                                "dialer-proxy": "already-chained",
                            }
                        ]
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "dialer-proxy"):
                generator.client_inventory_nodes(host_dir, env, {})

            inventory.write_text(
                yaml.safe_dump(
                    {
                        "proxies": [
                            {
                                "type": "hysteria2",
                                "server": "public.example",
                                "port": 443,
                            }
                        ]
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "password"):
                generator.client_inventory_nodes(host_dir, env, {})

    def test_client_inventory_accepts_authenticated_socks5(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_dir = Path(directory) / "vps-nat"
            inventory = host_dir / "client" / "clash-nodes.yaml"
            inventory.parent.mkdir(parents=True)
            inventory.write_text(
                yaml.safe_dump(
                    {
                        "proxies": [
                            {
                                "type": "socks5",
                                "server": "public.example",
                                "port": 1080,
                                "username": "nat-user",
                                "password": "nat-password",
                            }
                        ]
                    }
                )
            )

            nodes = generator.client_inventory_nodes(
                host_dir,
                {"VPS_CLASH_REGION": "us"},
                {},
            )

        self.assertEqual(nodes[0]["type"], "socks5")
        self.assertEqual(nodes[0]["name"], "VPS-[US.Exit]-SOCKS5-00-(美国出口节点)")

    def test_default_hosts_dir_requires_an_active_host_env(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            preferred = home / ".config" / "infra" / "hosts"
            legacy = home / "servers" / "hosts"
            (preferred / "vps-retired").mkdir(parents=True)
            active = legacy / "vps-active"
            active.mkdir(parents=True)
            (active / "host.env").write_text("VPS_CLASH_REGION=us\n")

            with (
                mock.patch.object(generator.Path, "home", return_value=home),
                mock.patch.object(generator, "SCRIPT_DIR", root / "repo"),
            ):
                self.assertEqual(generator.default_hosts_dir(), legacy)

    def test_collect_proxies_ignores_vps_template_before_sorting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            hosts_dir = Path(directory)
            template = hosts_dir / "vps-template"
            template.mkdir()
            (template / "host.env").write_text("VPS_CLASH_ORDER=invalid\n")

            self.assertEqual(generator.collect_proxies(hosts_dir), [])

    def test_invalid_host_order_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            hosts_dir = Path(directory)
            host_dir = hosts_dir / "vps-one"
            host_dir.mkdir()
            (host_dir / "host.env").write_text(
                "VPS_CLASH_REGION=jp\nVPS_CLASH_ORDER=not-an-integer\n"
            )

            with self.assertRaisesRegex(ValueError, "VPS_CLASH_ORDER 必须是整数"):
                generator.collect_proxies(hosts_dir)

    def test_host_region_must_be_an_actual_two_letter_code(self) -> None:
        with self.assertRaisesRegex(ValueError, "VPS_CLASH_REGION"):
            generator.host_capabilities(Path("vps-missing-region"), {})
        with self.assertRaisesRegex(ValueError, "VPS_CLASH_REGION"):
            generator.host_capabilities(
                Path("vps-virtual-region"), {"VPS_CLASH_REGION": "EUR"}
            )

    def test_removed_host_vars_showip_and_download_fields_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            host_vars = Path(directory) / "vps-test.yml"
            host_vars.write_text(
                "vps_clash_region: jp\n"
                "vps_clash_allow_showip: true\n"
                "vps_clash_allow_download: true\n",
                encoding="utf-8",
            )

            mapped = generator.load_ansible_clash_vars(host_vars)

        self.assertEqual(mapped, {"VPS_CLASH_REGION": "jp"})

    def test_self_hosted_nodes_ignore_legacy_showip_and_download_env(self) -> None:
        capabilities = generator.host_capabilities(
            Path("vps-test"),
            {
                "VPS_CLASH_REGION": "jp",
                "VPS_CLASH_ALLOW_SHOWIP": "true",
                "VPS_CLASH_ALLOW_DOWNLOAD": "true",
            },
        )

        self.assertNotIn("allow_showip", capabilities)
        self.assertNotIn("allow_download", capabilities)
        name = generator.node_name(
            "jp",
            "vless",
            0,
            generator.capability_role(capabilities),
        )
        self.assertNotIn("[ShowIP=true]", name)
        self.assertNotIn("[Download=true]", name)

    def test_listen_port_supports_single_ports_and_ranges(self) -> None:
        self.assertEqual(generator.port_from_listen(":443", 20002), 443)
        self.assertEqual(generator.port_from_listen(":443-500", 20002), 443)
        self.assertEqual(generator.port_from_listen("443", 20002), 443)
        with self.assertRaisesRegex(ValueError, "listen"):
            generator.port_from_listen("definitely-invalid", 20002)


    def test_number_prompt_exits_cleanly_on_eof(self) -> None:
        with mock.patch("builtins.input", side_effect=EOFError):
            with self.assertRaisesRegex(SystemExit, "输入已结束"):
                generator.prompt_number_selection(3)


    def test_output_path_collision_is_rejected(self) -> None:
        with self.assertRaisesRegex(SystemExit, "输出路径冲突"):
            generator.validate_output_paths(
                [("主输出", Path("output.yaml")), ("raw-output", Path("./output.yaml"))]
            )

    def test_conflicting_cli_modes_are_rejected(self) -> None:
        combinations = (
            ["--plain", "--routes", "US<-JP"],
            ["--routes", "US<-JP", "--chains", "none"],
            ["--interactive", "--exclude-node", "US"],
        )
        for arguments in combinations:
            with self.subTest(arguments=arguments):
                with mock.patch("sys.stderr", new=io.StringIO()):
                    with self.assertRaises(SystemExit):
                        generator.parse_args(arguments)


    def test_airport_cli_is_removed(self) -> None:
        with mock.patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit):
                generator.parse_args(["--airport-dir", "/unused"])
        self.assertFalse(hasattr(generator, "interactive_airport_import"))
        self.assertFalse(hasattr(generator, "normalize_airport_nodes"))

    def test_trusted_default_uses_clash_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with mock.patch.object(generator.Path, "home", return_value=root), \
                    mock.patch.dict(generator.os.environ, {"CLASH_AIRPORT_DIR": str(root / "ignored"),
                                                           "CLASH_HOSTS_DIR": str(root / "hosts")}, clear=True):
                legacy = root / ".config/clash/airport"
                legacy.mkdir(parents=True)
                self.assertEqual(generator.default_trusted_nodes_file(),
                                 root / ".config/clash/trusted-nodes.yaml")
            with mock.patch.dict(generator.os.environ, {"CLASH_TRUSTED_NODES_FILE": str(root / "explicit.yaml")}):
                self.assertEqual(generator.default_trusted_nodes_file(), root / "explicit.yaml")

    def test_secure_write_is_private_and_atomic_on_replace_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nodes.yaml"
            generator.secure_write(output, "old\n")
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)

            with mock.patch.object(generator.os, "replace", side_effect=OSError("boom")):
                with self.assertRaisesRegex(OSError, "boom"):
                    generator.secure_write(output, "new\n")

            self.assertEqual(output.read_text(), "old\n")
            self.assertEqual(list(Path(directory).glob(".nodes.yaml.*.tmp")), [])

    def test_main_reports_output_os_errors_without_traceback(self) -> None:
        proxy = {
            "name": generator.node_name("us", "vless", 0, "Exit"),
            "type": "vless",
            "server": "edge.example",
            "port": 443,
            "uuid": "uuid",
        }
        with (
            mock.patch.object(generator, "collect_proxies", return_value=[proxy]),
            mock.patch.object(generator, "load_trusted_nodes", return_value=[]),
            mock.patch.object(
                generator,
                "write_plain",
                side_effect=PermissionError("permission denied"),
            ),
        ):
            with self.assertRaisesRegex(SystemExit, "无法写入主输出"):
                generator.main(
                    ["--plain", "--output", "/tmp/test-output.yaml"]
                )

    def test_main_applies_default_h2_order_to_noninteractive_output(self) -> None:
        proxies = [
            {
                "name": generator.node_name("jp", "vless", 0, "Exit"),
                "type": "vless",
                "server": "vless.example",
                "port": 443,
                "uuid": "fixture-uuid",
                "_physical-node-id": "jp-azure-fixture",
            },
            {
                "name": generator.node_name("jp", "hysteria2", 0, "Exit"),
                "type": "hysteria2",
                "server": "h2.example",
                "port": 443,
                "password": "fixture-password",
                "_physical-node-id": "jp-azure-fixture",
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nodes.yaml"
            with (
                mock.patch.object(generator, "collect_proxies", return_value=proxies),
                mock.patch.object(generator, "load_trusted_nodes", return_value=[]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                generator.main([
                    "--plain", "--no-stash", "--output", str(output),
                ])

            rendered = yaml.safe_load(output.read_text())

        self.assertEqual(
            [proxy["type"] for proxy in rendered["proxies"]],
            ["hysteria2", "vless"],
        )
        self.assertEqual(
            [generator.node_meta(proxy["name"])["idx"]
             for proxy in rendered["proxies"]],
            ["00", "00"],
        )

    def test_interactive_template_contains_only_real_nodes(self) -> None:
        proxy = {
            "name": generator.node_name("us", "vless", 0, "Exit"),
            "type": "vless",
            "server": "edge.example",
            "port": 443,
            "uuid": "uuid",
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "generated.yaml"
            with (
                mock.patch.object(generator, "collect_proxies", return_value=[proxy]),
                mock.patch.object(generator, "load_trusted_nodes", return_value=[]),
                mock.patch.object(
                    generator,
                    "interactive_selection",
                    return_value=([proxy], "template", []),
                ),
                mock.patch("builtins.input", side_effect=AssertionError("unexpected prompt")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                generator.main(
                    ["--interactive", "--output", str(output)]
                )

            rendered = yaml.safe_load(output.read_text())

        self.assertEqual(rendered["proxies"], [proxy])


if __name__ == "__main__":
    unittest.main()
