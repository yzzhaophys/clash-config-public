#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import copy
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from node_io import load_yaml
from node_conversion import (hysteria_options, shadowsocks_options, validate_vless_client_parameters,
                             xray_options)


SCRIPT_DIR = Path(__file__).resolve().parent
OUT = SCRIPT_DIR / "nodes.yaml"
STASH_OUT = SCRIPT_DIR / "stash-nodes.generated.stoverride"
MIHOMO_CONFIG = SCRIPT_DIR / "home.yaml"
PROXY_GROUP_BUILTINS = {"DIRECT", "REJECT", "REJECT-DROP", "PASS"}

REGION_CN = {
    "hk": "香港",
    "us": "美国",
    "jp": "日本",
    "uk": "英国",
    "au": "澳洲",
    "tw": "台湾",
    "sg": "新加坡",
    "nl": "荷兰",
    "de": "德国",
}

REGION_CODE = {key: key.upper() for key in REGION_CN}
REGION_ALIASES = {
    "hong kong": "hk",
    "hongkong": "hk",
    "japan": "jp",
    "united states": "us",
    "united states of america": "us",
    "usa": "us",
    "united kingdom": "uk",
    "great britain": "uk",
    "england": "uk",
    "gb": "uk",
    "australia": "au",
    "taiwan": "tw",
    "singapore": "sg",
    "malaysia": "my",
    "netherlands": "nl",
    "the netherlands": "nl",
    "germany": "de",
    "france": "fr",
    "canada": "ca",
}
DEFAULT_CORE_REGIONS = {"hk", "jp", "sg"}


def load_env(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


CLASH_HOST_VAR_MAP = {
    "vps_profile": "VPS_PROFILE",
    "vps_clash_region": "VPS_CLASH_REGION",
    "vps_clash_order": "VPS_CLASH_ORDER",
    "vps_clash_allow_relay": "VPS_CLASH_ALLOW_RELAY",
    "vps_clash_allow_direct_exit": "VPS_CLASH_ALLOW_DIRECT_EXIT",
    "vps_clash_allow_chain_exit": "VPS_CLASH_ALLOW_CHAIN_EXIT",
    "vps_clash_exit_type": "VPS_CLASH_EXIT_TYPE",
    "vps_clash_relay_protocol": "VPS_CLASH_RELAY_PROTOCOL",
    "vps_clash_chain_exit_protocol": "VPS_CLASH_CHAIN_EXIT_PROTOCOL",
}


def load_ansible_clash_vars(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = load_yaml(path) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: Ansible host_vars 不是有效 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: Ansible host_vars 必须是映射")
    result: dict[str, str] = {}
    for source_key, target_key in CLASH_HOST_VAR_MAP.items():
        if source_key not in data:
            continue
        value = data[source_key]
        if isinstance(value, bool):
            result[target_key] = "true" if value else "false"
        else:
            result[target_key] = str(value)
    return result


def cert_domain(path: str) -> str | None:
    match = re.search(r"/live/([^/]+)/", path)
    return match.group(1) if match else None


def parse_port(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是 1-65535 的整数")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field} 必须是 1-65535 的整数")
    if isinstance(value, str) and not value.strip().isdigit():
        raise ValueError(f"{field} 必须是 1-65535 的整数")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须是 1-65535 的整数") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"{field} 必须是 1-65535 的整数")
    return port


def port_from_listen(value: Any, default: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, (int, str)) and str(value).strip().isdigit():
        return parse_port(value, "listen")
    text = str(value).strip()
    match = re.search(r":(\d+)(?:-\d+)?$", text)
    if not match:
        raise ValueError(f"listen 必须包含有效端口，当前值为 {value!r}")
    return parse_port(match.group(1), "listen")


def normalize_region(region: str) -> str:
    normalized = re.sub(r"[_-]+", " ", str(region or "").strip().lower())
    normalized = re.sub(r"\s+", " ", normalized)
    return REGION_ALIASES.get(normalized, normalized)


def env_bool(env: dict[str, str], key: str, default: bool) -> bool:
    value = env.get(key)
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError(f"{key} 必须是 true 或 false，当前值为 {value!r}")


def yaml_bool(value: Any, field: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    raise ValueError(f"{field} 必须是 true 或 false，当前值为 {value!r}")


def require_nonempty_string(
    value: Any,
    field: str,
    *,
    trim: bool = True,
) -> str:
    """Return a validated scalar string without coercing YAML null/containers."""
    if not isinstance(value, str) or not (value.strip() if trim else value):
        raise ValueError(f"{field} 必须是非空字符串")
    if "\n" in value or "\r" in value:
        raise ValueError(f"{field} 不能包含换行")
    return value.strip() if trim else value


def require_socks5_credentials(proxy: dict[str, Any], field: str) -> None:
    """Require credentials for optional SOCKS5 nodes instead of open proxies."""
    for key in ("username", "password"):
        try:
            value = require_nonempty_string(proxy.get(key), f"{field}.{key}", trim=False)
        except ValueError as exc:
            raise ValueError(
                f"{field}.{key} 必须填写；SOCKS5 节点不能使用匿名认证"
            ) from exc
        proxy[key] = value


def require_proxy_credentials(
    proxy: dict[str, Any],
    protocol: str,
    field: str,
    *,
    authenticated_socks5: bool = False,
) -> None:
    """Validate credentials required to produce a usable client node."""
    if protocol in {"vless", "vmess"}:
        proxy["uuid"] = require_nonempty_string(proxy.get("uuid"), f"{field}.uuid", trim=False)
        if protocol == "vless":
            validate_vless_client_parameters(proxy, field)
    elif protocol in {"hysteria2", "trojan", "ss"}:
        proxy["password"] = require_nonempty_string(
            proxy.get("password"),
            f"{field}.password",
            trim=False,
        )
        if protocol == "ss":
            proxy["cipher"] = require_nonempty_string(
                proxy.get("cipher"), f"{field}.cipher", trim=False,
            )
            if proxy["cipher"].startswith("2022-"):
                sizes = {"2022-blake3-aes-128-gcm": 16, "2022-blake3-aes-256-gcm": 32,
                         "2022-blake3-chacha20-poly1305": 32}
                try:
                    raw = base64.b64decode(proxy["password"], validate=True)
                    if len(raw) != sizes.get(proxy["cipher"]) or base64.b64encode(raw).decode() != proxy["password"]:
                        raise ValueError
                except (ValueError, TypeError):
                    raise ValueError(f"{field}: SS2022 cipher 或 Base64 密钥长度无效") from None
    elif protocol == "socks5" and authenticated_socks5:
        require_socks5_credentials(proxy, field)


def host_capabilities(host_dir: Path, env: dict[str, str]) -> dict[str, Any]:
    raw_region = env.get("VPS_CLASH_REGION", env.get("VPS_REGION", ""))
    region = normalize_region(raw_region)
    if region == "xx" or not re.fullmatch(r"[a-z]{2}", region):
        raise ValueError(
            "VPS_CLASH_REGION 必须是两位地区代码或已知地区名称，"
            f"当前值为 {raw_region!r}"
        )
    exit_type = env.get("VPS_CLASH_EXIT_TYPE", "general").strip().lower() or "general"
    if exit_type not in {"general", "homeip"}:
        raise ValueError(
            "VPS_CLASH_EXIT_TYPE 必须是 general 或 homeip，"
            f"当前值为 {exit_type!r}"
        )
    allow_relay = env_bool(
        env,
        "VPS_CLASH_ALLOW_RELAY",
        exit_type == "general" and region in DEFAULT_CORE_REGIONS,
    )
    relay_protocol = env.get("VPS_CLASH_RELAY_PROTOCOL", "vless").strip().lower()
    chain_exit_protocol = env.get("VPS_CLASH_CHAIN_EXIT_PROTOCOL", "vless").strip().lower()
    allowed_protocols = {"vless", "hysteria2"}
    if relay_protocol not in allowed_protocols:
        raise ValueError("VPS_CLASH_RELAY_PROTOCOL 必须是 vless 或 hysteria2")
    chain_exit_protocols = [part.strip() for part in chain_exit_protocol.split(",")]
    if (not chain_exit_protocols or any(part not in allowed_protocols | {"ss"} for part in chain_exit_protocols)
            or len(chain_exit_protocols) != len(set(chain_exit_protocols))):
        raise ValueError("VPS_CLASH_CHAIN_EXIT_PROTOCOL 必须是互不重复的 vless、hysteria2 或 ss")
    chain_exit_protocol = ",".join(chain_exit_protocols)
    return {
        "region": region,
        "allow_relay": allow_relay,
        "allow_direct_exit": env_bool(env, "VPS_CLASH_ALLOW_DIRECT_EXIT", True),
        "allow_chain_exit": env_bool(env, "VPS_CLASH_ALLOW_CHAIN_EXIT", True),
        "exit_type": exit_type,
        "physical_node_id": managed_host_id(host_dir.name) or host_dir.name,
        "relay_protocol": relay_protocol,
        "chain_exit_protocol": chain_exit_protocol,
    }


def capability_role(capabilities: dict[str, Any]) -> str:
    if capabilities["exit_type"] == "homeip":
        return "HomeIP"
    return "Core" if capabilities["allow_relay"] else "Exit"


def attach_capabilities(proxy: dict[str, Any], capabilities: dict[str, Any]) -> dict[str, Any]:
    proxy["_allow-relay"] = capabilities["allow_relay"]
    proxy["_allow-direct-exit"] = capabilities["allow_direct_exit"]
    proxy["_allow-chain-exit"] = capabilities["allow_chain_exit"]
    proxy["_exit-type"] = capabilities["exit_type"]
    proxy["_physical-node-id"] = capabilities["physical_node_id"]
    proxy["_relay-protocol"] = capabilities["relay_protocol"]
    proxy["_chain-exit-protocol"] = capabilities["chain_exit_protocol"]
    return proxy


def capability_name_suffix(allow_direct_exit: bool) -> str:
    suffix = ""
    if not allow_direct_exit:
        suffix += "-[Direct=false]"
    return suffix


def node_name(
    region: str,
    protocol: str,
    index: int,
    role: str = "Exit",
    *,
    allow_direct_exit: bool = True,
) -> str:
    region = normalize_region(region)
    code = REGION_CODE.get(region, region.upper())
    cn = REGION_CN.get(region, code)
    proto = {
        "vless": "VLESS",
        "hysteria2": "H2",
        "socks5": "SOCKS5",
        "ss": "SS",
    }.get(protocol, protocol.upper() or "NODE")
    descriptions = {
        "Core": f"{cn}核心节点",
        "Exit": f"{cn}出口节点",
        "HomeIP": f"{cn}住宅节点",
    }
    description = descriptions.get(role, cn + "节点")
    return (
        f"VPS-[{code}.{role}]-{proto}-{index:02d}-({description})"
        + capability_name_suffix(allow_direct_exit)
    )


def node_meta(name: str) -> dict[str, Any]:
    match = re.match(
        r"^VPS-\[(?P<region>[A-Z]+)\.(?P<role>[A-Za-z]+)\]-(?P<proto>[A-Z0-9]+)-(?P<idx>\d+)-\((?P<desc>[^)]+)\)(?:-\[Source=(?P<source>[^]]+)\])?(?:-\[Special=(?P<special>[^]]+)\])?(?:-\[Direct=(?P<direct>[^]]+)\])?(?:-\[Trusted=(?P<trusted>[^]]+)\])?$",
        name,
    )
    if not match:
        return {}
    return match.groupdict()


def load_mihomo_proxy_groups(path: Path = MIHOMO_CONFIG) -> dict[str, dict[str, Any]]:
    """Load and validate proxy groups from the active Mihomo configuration."""

    try:
        source = load_yaml(path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: 无法读取 Mihomo 配置") from exc
    if not isinstance(source, dict):
        raise ValueError(f"{path}: Mihomo 配置顶层必须是映射")
    groups = source.get("proxy-groups")
    if not isinstance(groups, list):
        raise ValueError(f"{path}: Mihomo 配置的 proxy-groups 必须是列表")

    by_name: dict[str, dict[str, Any]] = {}
    references: dict[str, list[str]] = {}
    for index, group in enumerate(groups):
        if not isinstance(group, dict):
            raise ValueError(f"{path}: proxy-groups[{index}] 必须是映射")
        name = group.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{path}: proxy-groups[{index}].name 必须是非空字符串")
        if name in by_name:
            raise ValueError(f"{path}: proxy-groups 存在重复名称 {name}")
        by_name[name] = group

        for field in ("filter", "exclude-filter"):
            if field not in group:
                continue
            value = group[field]
            if not isinstance(value, str):
                raise ValueError(f"{path}: 代理组 {name} 的 {field} 必须是字符串")
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"{path}: 代理组 {name} 的 {field} 不是有效正则") from exc

        candidates = group.get("proxies", [])
        if not isinstance(candidates, list):
            raise ValueError(f"{path}: 代理组 {name} 的 proxies 必须是列表")
        if any(not isinstance(candidate, str) or not candidate for candidate in candidates):
            raise ValueError(f"{path}: 代理组 {name} 的 proxies 必须只包含非空字符串")
        references[name] = candidates

    for name, candidates in references.items():
        for candidate in candidates:
            if candidate not in by_name and candidate not in PROXY_GROUP_BUILTINS:
                raise ValueError(f"{path}: 代理组 {name} 引用了不存在的代理组 {candidate}")

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        if name in visiting:
            raise ValueError(f"{path}: 代理组存在循环引用 {name}")
        visiting.add(name)
        for candidate in references[name]:
            if candidate in by_name:
                visit(candidate)
        visiting.remove(name)
        visited.add(name)

    for name in by_name:
        visit(name)
    return by_name


def _group_matches_proxy(group: dict[str, Any], proxy_name: str) -> bool:
    expression = group.get("filter")
    if not isinstance(expression, str) or re.search(expression, proxy_name) is None:
        return False
    excluded = group.get("exclude-filter")
    return not isinstance(excluded, str) or re.search(excluded, proxy_name) is None


def _group_with_suffix(
    groups: dict[str, dict[str, Any]], suffix: str
) -> dict[str, Any] | None:
    # Older templates prefix the group name with an icon and a dot.
    matches = [
        group for name, group in groups.items()
        if name == suffix or name.endswith("." + suffix)
    ]
    if len(matches) > 1:
        names = ", ".join(str(group.get("name")) for group in matches)
        raise ValueError(f"Mihomo 配置中存在重复的组后缀 {suffix}: {names}")
    return matches[0] if matches else None


def _check_optional_group_match(
    groups: dict[str, dict[str, Any]],
    suffix: str,
    proxy_name: str,
    *,
    expected: bool,
    label: str,
) -> None:
    group = _group_with_suffix(groups, suffix)
    if group is None or "filter" not in group:
        return
    actual = _group_matches_proxy(group, proxy_name)
    if actual != expected:
        raise ValueError(
            f"生成节点 {proxy_name} 与 Mihomo 配置的 {label} 筛选不一致: {group['name']}"
        )


def validate_generated_against_config(
    proxies: list[dict[str, Any]],
    chains: list[tuple[dict[str, Any], dict[str, Any]]],
    mihomo_config: Path = MIHOMO_CONFIG,
) -> None:
    """Check generated names against the active Mihomo config filters and groups."""

    groups = load_mihomo_proxy_groups(mihomo_config)
    for proxy in proxies:
        name = proxy.get("name")
        if not isinstance(name, str) or not node_meta(name):
            raise ValueError("生成节点名称无法按 Mihomo 配置解析")
        meta = node_meta(name)
        region = meta["region"]
        role = meta["role"]
        direct_tag = f"{region}.HomeIP" if role == "HomeIP" else region
        _check_optional_group_match(
            groups,
            f"DirectExit-[{direct_tag}]",
            name,
            expected=bool(proxy.get("_allow-direct-exit", True)),
            label="DirectExit",
        )
    for candidate in chains:
        if not isinstance(candidate, tuple) or len(candidate) != 2:
            raise ValueError("生成代理链候选项格式无效")
        exit_proxy, dialer = candidate
        exit_name = exit_proxy.get("name")
        dialer_name = dialer.get("name")
        exit_meta = node_meta(exit_name) if isinstance(exit_name, str) else {}
        if not exit_meta or not isinstance(dialer_name, str) or not node_meta(dialer_name):
            raise ValueError("生成代理链包含无法按 Mihomo 配置解析的节点")
        chain = chain_name(exit_proxy, dialer)
        exit_tag = exit_meta["region"]
        if exit_meta["role"] == "HomeIP":
            exit_tag += ".HomeIP"
        chain_group = _group_with_suffix(groups, f"Chain-[{exit_tag}]")
        if chain_group is None or "filter" not in chain_group:
            raise ValueError(f"Mihomo 配置缺少代理链组: Chain-[{exit_tag}]")
        if not _group_matches_proxy(chain_group, chain):
            raise ValueError(
                f"生成代理链 {chain} 未命中 Mihomo 配置筛选: {chain_group['name']}"
            )
def anchor_name(name: str) -> str:
    meta = node_meta(name)
    if not meta:
        return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")
    base = f"VPS_{meta['region']}_{meta['role']}_{meta['proto']}_{meta['idx']}"
    # Nodes from different sources can intentionally reuse a base
    # region/protocol/index. Include their source marker so YAML anchors stay
    # unique even when a future caller does not share counters.
    markers: list[str] = []
    for field in ("source", "special", "trusted"):
        value = meta.get(field)
        if not value:
            continue
        token = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_") or "value"
        markers.append(f"{field.title()}_{token}")
    return base + ("_" + "_".join(markers) if markers else "")


def ensure_unique_anchors(proxies: list[dict[str, Any]]) -> None:
    seen: dict[str, str] = {}
    for proxy in proxies:
        name = str(proxy.get("name", "<unnamed>"))
        anchor = anchor_name(name)
        previous = seen.get(anchor)
        if previous is not None:
            raise ValueError(
                f"节点 YAML anchor 重复：{anchor}（{previous!r} 与 {name!r}）；"
                "请检查节点来源和编号"
            )
        seen[anchor] = name


def yaml_scalar(value: Any) -> str:
    if isinstance(value, str):
        # JSON strings are valid YAML scalars and correctly escape controls,
        # quotes, and newlines from client inventory data.
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float):
        # Use YAML's float spelling, including exponents and non-finite values.
        # Python's str(1e-7) is read as a string by our YAML 1.1 loader.
        return yaml.safe_dump(value, default_flow_style=True).splitlines()[0]
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[ " + " , ".join(yaml_scalar(item) for item in value) + " ]"
    if isinstance(value, dict):
        return (
            "{ "
            + " , ".join(
                f"{yaml_mapping_key(key)} : {yaml_scalar(item)}"
                for key, item in value.items()
            )
            + " }"
        )
    if isinstance(value, date):
        return '!!timestamp ' + json.dumps(value.isoformat())
    if isinstance(value, bytes):
        return '!!binary ' + json.dumps(base64.b64encode(value).decode('ascii'))
    if isinstance(value, set):
        return '!!set { ' + ' , '.join(f'{yaml_scalar(item)} : null' for item in value) + ' }'
    raise ValueError(f'不支持导出 YAML 参数类型：{type(value).__name__}')


def yaml_mapping_key(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"YAML 映射键必须是字符串，当前值为 {value!r}")
    return yaml_scalar(value)


def flow_map(items: list[tuple[str, Any]], anchor: str | None = None) -> str:
    prefix = f"&{anchor} " if anchor else ""
    return (
        prefix
        + "{ "
        + " , ".join(
            f"{yaml_mapping_key(key)} : {yaml_scalar(value)}" for key, value in items
        )
        + " }"
    )


def ordered_items(proxy: dict[str, Any]) -> list[tuple[str, Any]]:
    order = [
        "name",
        "server",
        "port",
        "type",
        "uuid",
        "flow",
        "password",
        "encryption",
        "tls",
        "udp",
        "network",
        "skip-cert-verify",
        "alpn",
        "servername",
        "sni",
        "client-fingerprint",
        "reality-opts",
    ]
    for key in proxy:
        if not isinstance(key, str):
            raise ValueError(f"节点字段名必须是字符串，当前值为 {key!r}")
    items = [(key, proxy[key]) for key in order if key in proxy]
    items.extend(
        (key, proxy[key])
        for key in proxy
        if key not in order and not key.startswith("_")
    )
    return items


def xray_nodes(host_dir: Path, env: dict[str, str], counters: dict[tuple[str, str], int]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    capabilities = host_capabilities(host_dir, env)
    region = capabilities["region"]
    role = capability_role(capabilities)
    private_source = host_dir / "secrets" / "xray-inbounds.json"
    xray_files = (
        [private_source]
        if private_source.exists()
        else sorted((host_dir / "config" / "xray").glob("*.json"))
    )
    for file in xray_files:
        try:
            data = json.loads(file.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{file}: 无法读取有效的 Xray JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{file}: Xray 配置顶层必须是映射")
        inbounds = data.get("inbounds", []) or []
        if not isinstance(inbounds, list):
            raise ValueError(f"{file}: inbounds 必须是列表")
        for inbound_index, inbound in enumerate(inbounds):
            if not isinstance(inbound, dict):
                raise ValueError(f"{file}: inbounds[{inbound_index}] 必须是映射")
            if inbound.get("protocol") == "shadowsocks":
                field = f"{file}: inbounds[{inbound_index}]"
                config = {
                    "type": "ss",
                    "server": require_nonempty_string(env.get("VPS_HOST"), f"{field}.VPS_HOST"),
                    "port": parse_port(inbound.get("port"), f"{field}.port"),
                    **shadowsocks_options(inbound, field),
                }
                require_proxy_credentials(config, "ss", field)
                key = (region, "ss")
                idx = counters.get(key, 0)
                counters[key] = idx + 1
                out.append(attach_capabilities({
                    "name": node_name(region, "ss", idx, role,
                                      allow_direct_exit=capabilities["allow_direct_exit"]),
                    **config,
                }, capabilities))
                continue
            if inbound.get("protocol") != "vless":
                continue
            settings = inbound.get("settings", {})
            if not isinstance(settings, dict):
                raise ValueError(f"{file}: inbounds[{inbound_index}].settings 必须是映射")
            clients = settings.get("clients")
            if not isinstance(clients, list):
                raise ValueError(
                    f"{file}: inbounds[{inbound_index}].settings.clients 必须是非空列表，提供客户端凭据"
                )
            if not clients:
                raise ValueError(
                    f"{file}: inbounds[{inbound_index}].settings.clients 不能为空，缺少客户端凭据"
                )
            client = clients[0]
            if not isinstance(client, dict):
                raise ValueError(
                    f"{file}: inbounds[{inbound_index}].settings.clients[0] 必须是映射"
                )
            uuid = client.get("id")
            uuid = require_nonempty_string(
                uuid,
                f"{file}: inbounds[{inbound_index}].settings.clients[0].id",
                trim=False,
            )

            field = f'{file}: inbounds[{inbound_index}]'
            config: dict[str, Any] = {
                "type": "vless",
                "server": require_nonempty_string(env.get('VPS_HOST'), f'{field}.VPS_HOST'),
                "port": parse_port(
                    inbound.get("port"),
                    f"{file}: inbounds[{inbound_index}].port",
                ),
                "uuid": uuid,
                **xray_options(
                    inbound, client, field,
                    standard_vps=file == private_source and env.get("VPS_PROFILE") == "standard_vps",
                ),
            }
            config['_conversion-audit']['derived'].append(
                f'client credential: first accepted entry of {len(clients)}'
            )

            key = (region, "vless")
            idx = counters.get(key, 0)
            counters[key] = idx + 1
            out.append(
                attach_capabilities(
                    {
                        "name": node_name(
                            region,
                            "vless",
                            idx,
                            role,
                            allow_direct_exit=capabilities["allow_direct_exit"],
                        ),
                        **config,
                    },
                    capabilities,
                )
            )
    return out


def hy2_node(host_dir: Path, env: dict[str, str], counters: dict[tuple[str, str], int]) -> dict[str, Any] | None:
    private_source = host_dir / "secrets" / "hysteria.yaml"
    path = (
        private_source
        if private_source.exists()
        else host_dir / "config" / "hysteria" / "config.yaml"
    )
    if not path.exists():
        return None
    try:
        data = load_yaml(path) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: Hysteria 配置不是有效 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: Hysteria 配置顶层必须是映射")
    options = hysteria_options(data, str(path))
    server = require_nonempty_string(env.get('VPS_HOST'), f'{path}: VPS_HOST')
    certificate_name = cert_domain(str((data.get('tls') or {}).get('cert', '')))
    if 'sni' not in options and certificate_name:
        options['sni'] = certificate_name
        options['_conversion-audit']['derived'].append('sni from tls.cert live certificate directory')
    if 'listen' not in data or data['listen'] in (None, ''):
        raise ValueError(f'{path}: listen 缺失，请在客户端 inventory 中明确端口')
    capabilities = host_capabilities(host_dir, env)
    region = capabilities["region"]
    role = capability_role(capabilities)
    key = (region, "hysteria2")
    idx = counters.get(key, 0)
    counters[key] = idx + 1
    return attach_capabilities({
        "name": node_name(
            region,
            "hysteria2",
            idx,
            role,
            allow_direct_exit=capabilities["allow_direct_exit"],
        ),
        "type": "hysteria2",
        "server": server,
        "port": port_from_listen(data['listen'], 443),
        **options,
    }, capabilities)


def client_inventory_nodes(
    host_dir: Path,
    env: dict[str, str],
    counters: dict[tuple[str, str], int],
) -> list[dict[str, Any]] | None:
    """Read an optional client-facing inventory for non-standard/NAT hosts.

    The inventory is authoritative for that host. It describes public client
    addresses and ports, which may differ from the service's internal listen
    ports. These remain self-hosted nodes and can
    participate in proxy chains.
    """
    private_source = host_dir / "secrets" / "client" / "clash-nodes.yaml"
    path = (
        private_source
        if private_source.exists()
        else host_dir / "client" / "clash-nodes.yaml"
    )
    if not path.exists():
        return None
    try:
        data = load_yaml(path)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: 客户端节点 inventory 不是有效 YAML：{exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: 顶层必须是映射，并包含 proxies 列表")
    raw_source_nodes = data.get("proxies")
    source_nodes = [] if raw_source_nodes is None else raw_source_nodes
    if not isinstance(source_nodes, list):
        raise ValueError(f"{path}: proxies 必须是列表")

    capabilities = host_capabilities(host_dir, env)
    region = capabilities["region"]
    role = capability_role(capabilities)
    out: list[dict[str, Any]] = []
    for source_index, source in enumerate(source_nodes):
        if not isinstance(source, dict):
            raise ValueError(f"{path}: proxies 条目必须是映射")
        if "dialer-proxy" in source or "<<" in source:
            raise ValueError(
                f"{path}: proxies[{source_index}] 必须是基础节点，"
                "不能包含 dialer-proxy 或 <<"
            )
        protocol = str(source.get("type", "")).lower()
        if protocol not in {"vless", "hysteria2", "socks5"}:
            raise ValueError(f"{path}: 不支持的自建节点协议 {protocol or '<empty>'}")
        server = require_nonempty_string(
            source.get("server"),
            f"{path}: proxies[{source_index}].server",
        )
        port = parse_port(source.get("port"), f"{path}: {protocol}.port")

        key = (region, protocol)
        idx = counters.get(key, 0)
        counters[key] = idx + 1
        proxy = copy.deepcopy(source)
        proxy["server"] = server
        proxy["port"] = port
        proxy["type"] = protocol
        require_proxy_credentials(
            proxy,
            protocol,
            f"{path}: proxies[{source_index}]",
            authenticated_socks5=True,
        )
        proxy["name"] = node_name(
            region,
            protocol,
            idx,
            role,
            allow_direct_exit=capabilities["allow_direct_exit"],
        )
        out.append(attach_capabilities(proxy, capabilities))
    return out


def normalize_trusted_nodes(
    source_nodes: list[dict[str, Any]],
    counters: dict[tuple[str, str], int],
    source_path: Path,
) -> list[dict[str, Any]]:
    """Normalize explicitly trusted, client-side nodes.

    A trusted node may relay, become a chain landing, or be classified as HomeIP
    only when the private file says so explicitly. Trusted entries are
    unmanaged self-hosted/client nodes, so the generator preserves their
    explicit capability declarations but does not infer them.  SOCKS5 entries
    are supported as optional, authenticated client-facing nodes for
    special/NAT hosts.
    """
    allowed_protocols = {"vless", "hysteria2", "socks5", "ss"}
    seen: set[tuple[str, str]] = set()
    normalized: list[dict[str, Any]] = []

    for index, source in enumerate(source_nodes):
        field = f"{source_path}: nodes[{index}]"
        if not isinstance(source, dict):
            raise ValueError(f"{field} 必须是映射")

        node_id = require_nonempty_string(source.get("id"), f"{field}.id")

        region_value = source.get("region")
        if region_value is None:
            raise ValueError(f"{field}.region 必须填写实际国家代码，例如 DE 或 NL")
        region = normalize_region(str(region_value))
        if region == "gb":
            region = "uk"
        if region == "xx" or not re.fullmatch(r"[a-z]{2}", region):
            raise ValueError(
                f"{field}.region 必须是两位国家代码（例如 DE、NL），当前值为 {region_value!r}"
            )

        raw_proxy = source.get("proxy")
        if not isinstance(raw_proxy, dict):
            raise ValueError(f"{field}.proxy 必须是 Clash 节点映射")
        proxy = copy.deepcopy(raw_proxy)
        protocol = str(proxy.get("type", "")).strip().lower()
        if protocol not in allowed_protocols:
            raise ValueError(
                f"{field}.proxy.type 只支持 vless、hysteria2、socks5 或 ss，"
                f"当前值为 {protocol or '<empty>'}"
            )
        server = require_nonempty_string(
            proxy.get("server"),
            f"{field}.proxy.server",
        )
        proxy["server"] = server
        if "dialer-proxy" in proxy or "<<" in proxy:
            raise ValueError(f"{field}.proxy 只能是基础节点，不能包含 dialer-proxy 或 <<")
        port = parse_port(proxy.get("port"), f"{field}.proxy.port")
        proxy["type"] = protocol
        proxy["port"] = port
        require_proxy_credentials(
            proxy,
            protocol,
            f"{field}.proxy",
            authenticated_socks5=True,
        )

        identity = (node_id, protocol)
        if identity in seen:
            raise ValueError(f"{field}: id={node_id!r} 的 {protocol} 节点重复")
        seen.add(identity)

        exit_type = str(source.get("exit-type", "general")).strip().lower() or "general"
        if exit_type not in {"general", "homeip"}:
            raise ValueError(
                f"{field}.exit-type 必须是 general 或 homeip，当前值为 {exit_type!r}"
            )
        allow_relay = yaml_bool(source.get("allow-relay"), f"{field}.allow-relay", False)
        allow_chain_exit = yaml_bool(
            source.get("allow-chain-exit"), f"{field}.allow-chain-exit", False
        )
        allow_direct_exit = yaml_bool(
            source.get("allow-direct-exit"), f"{field}.allow-direct-exit", True
        )
        relay_protocol = str(source.get("relay-protocol", protocol)).strip().lower()
        chain_exit_protocol = str(
            source.get("chain-exit-protocol", protocol)
        ).strip().lower()
        if relay_protocol not in allowed_protocols:
            raise ValueError(
                f"{field}.relay-protocol 必须是 vless、hysteria2、socks5 或 ss"
            )
        if chain_exit_protocol not in allowed_protocols:
            raise ValueError(
                f"{field}.chain-exit-protocol 必须是 vless、hysteria2、socks5 或 ss"
            )
        if allow_relay and relay_protocol != protocol:
            raise ValueError(
                f"{field}.relay-protocol 必须与 proxy.type 相同，才能作为 Relay"
            )
        if allow_chain_exit and chain_exit_protocol != protocol:
            raise ValueError(
                f"{field}.chain-exit-protocol 必须与 proxy.type 相同，才能作为 Chain 落地"
            )

        capabilities = {
            "region": region,
            "allow_relay": allow_relay,
            "allow_direct_exit": allow_direct_exit,
            "allow_chain_exit": allow_chain_exit,
            "exit_type": exit_type,
            "physical_node_id": f"trusted:{node_id}",
            "relay_protocol": relay_protocol,
            "chain_exit_protocol": chain_exit_protocol,
        }
        role = capability_role(capabilities)
        key = (region, protocol)
        node_index = counters.get(key, 0)
        counters[key] = node_index + 1
        proxy["name"] = (
            node_name(
                region,
                protocol,
                node_index,
                role,
                allow_direct_exit=allow_direct_exit,
            )
        )
        normalized.append(attach_capabilities(proxy, capabilities))
    return normalized


def load_trusted_nodes(
    path: Path,
    counters: dict[tuple[str, str], int],
) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = load_yaml(path)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: trusted-nodes.yaml 不是有效 YAML：{exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: 顶层必须是映射，并包含 nodes 列表")
    if "proxies" in data:
        raise ValueError(
            f"{path}: trusted-nodes.yaml 只支持 nodes 列表；"
            "请将节点改为高级 nodes 格式"
        )
    if "nodes" not in data:
        if data:
            raise ValueError(f"{path}: 顶层必须包含 nodes 列表")
        return []
    raw_nodes = data.get("nodes")
    source_nodes = [] if raw_nodes is None else raw_nodes
    if not isinstance(source_nodes, list):
        raise ValueError(f"{path}: nodes 必须是列表")
    return normalize_trusted_nodes(source_nodes, counters, path)


def managed_host_id(name: str) -> str | None:
    """Read new managed IDs and project legacy directories; leave special inputs alone."""
    host = name.removeprefix("vps-")
    if name == "vps-template" or host in {"localhost", "all", "ungrouped"}:
        return None
    if re.match(r"(?:debian|alpine)-(?:relay|landing)-", host):
        return None
    return host if re.fullmatch(r"[a-z0-9][a-z0-9-]*", host) else None


def managed_host_directories(root: Path) -> list[Path]:
    directories: dict[str, Path] = {}
    for path in sorted(root.glob("*")):
        host = managed_host_id(path.name)
        if host is None or not path.is_dir() or not (path / "host.env").is_file():
            continue
        if host in directories:
            raise ValueError(f"{host}: 新旧受管来源同时存在，拒绝重复生成")
        directories[host] = path
    return list(directories.values())


def managed_host_vars_path(root: Path, name: str) -> Path:
    host = managed_host_id(name)
    if host is None:
        raise ValueError("非法受管主机来源")
    current, legacy = root / f"{host}.yml", root / f"vps-{host}.yml"
    if current.exists() and legacy.exists():
        raise ValueError(f"{host}: 新旧公共声明同时存在")
    return legacy if legacy.exists() else current


def default_hosts_dir() -> Path:
    """优先使用显式环境变量和标准私有目录，并兼容旧目录结构。"""
    configured = os.environ.get("CLASH_HOSTS_DIR")
    if configured:
        return Path(configured).expanduser()
    for candidate in (
        Path.home() / ".config" / "infra" / "hosts",
        Path.home() / "servers" / "hosts",
        SCRIPT_DIR,
        SCRIPT_DIR.parent,
    ):
        if managed_host_directories(candidate):
            return candidate
    return SCRIPT_DIR


def default_trusted_nodes_file() -> Path:
    """Use the shared private inventory path, unless explicitly overridden."""
    configured = os.environ.get("CLASH_TRUSTED_NODES_FILE")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".config" / "clash" / "trusted-nodes.yaml"


def default_ansible_host_vars_dir() -> Path | None:
    configured = os.environ.get("CLASH_ANSIBLE_HOST_VARS_DIR")
    if configured:
        return Path(configured).expanduser()
    candidate = SCRIPT_DIR.parent / "infra" / "ansible" / "host_vars"
    return candidate if candidate.is_dir() else None


def collect_proxies(
    hosts_dir: Path,
    ansible_host_vars_dir: Path | None = None,
    counters: dict[tuple[str, str], int] | None = None,
) -> list[dict[str, Any]]:
    counters = counters if counters is not None else {}
    proxies: list[dict[str, Any]] = []
    # Retained directories only participate when their active host.env exists.
    host_dirs = managed_host_directories(hosts_dir)

    def clash_env(host_dir: Path) -> dict[str, str]:
        env = load_env(host_dir / "host.env")
        # Only Ansible host_vars identifies the managed deployment profile.
        env.pop("VPS_PROFILE", None)
        if ansible_host_vars_dir:
            env.update(
                load_ansible_clash_vars(
                    managed_host_vars_path(ansible_host_vars_dir, host_dir.name)
                )
            )
        return env

    def host_order(host_dir: Path) -> int:
        env = clash_env(host_dir)
        raw_order = env.get("VPS_CLASH_ORDER", "0").strip() or "0"
        try:
            return int(raw_order)
        except ValueError as exc:
            raise ValueError(
                f"{host_dir}: VPS_CLASH_ORDER 必须是整数，当前值为 {raw_order!r}"
            ) from exc

    host_dirs.sort(
        key=lambda path: (
            host_order(path),
            managed_host_id(path.name),
        )
    )
    for host_dir in host_dirs:
        env = clash_env(host_dir)
        if not env:
            continue
        inventory = client_inventory_nodes(host_dir, env, counters)
        if inventory is not None:
            proxies.extend(inventory)
            continue
        proxies.extend(xray_nodes(host_dir, env, counters))
        hy = hy2_node(host_dir, env, counters)
        if hy:
            proxies.append(hy)
    return proxies


def secure_write(output: Path, content: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        dir=output.parent,
        prefix=f".{output.name}.",
        suffix=".tmp",
        text=True,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, output)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def clean_proxy(proxy: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in proxy.items():
        if not isinstance(key, str):
            raise ValueError(f"节点字段名必须是字符串，当前值为 {key!r}")
        if not key.startswith("_"):
            cleaned[key] = copy.deepcopy(value)
    return cleaned


def write_plain(proxies: list[dict[str, Any]], output: Path) -> None:
    secure_write(
        output,
        yaml.safe_dump(
            {"proxies": [clean_proxy(proxy) for proxy in proxies]},
            allow_unicode=True,
            sort_keys=False,
        ),
    )


def chain_name(exit_proxy: dict[str, Any], dialer: dict[str, Any]) -> str:
    exit_meta = node_meta(exit_proxy["name"])
    dialer_meta = node_meta(dialer["name"])
    exit_tag = exit_meta["region"]
    if exit_meta["role"] == "HomeIP":
        exit_tag += f".{exit_meta['role']}"
    name = (
        f"PrxChain-[{exit_tag}]-{exit_meta['proto']}-{exit_meta['idx']}"
        f"--<<-{dialer_meta['region']}.{dialer_meta['role']}.{dialer_meta['proto']}.{dialer_meta['idx']}"
        f"-(代理链=={exit_meta['desc']}<-{dialer_meta['desc']})"
    )
    return name


def proxy_source_directory(proxy: dict[str, Any]) -> str | None:
    source = str(proxy.get("_physical-node-id", "")).strip()
    return source if managed_host_id(source) is not None else None


def interactive_proxy_source(proxy: dict[str, Any], prefix: str = "") -> str | None:
    source = proxy_source_directory(proxy)
    if source:
        return f"{prefix}目录: {source}" if prefix else f"来源目录: {source}"

    physical_node_id = str(proxy.get("_physical-node-id", "")).strip()
    if physical_node_id.startswith("trusted:"):
        return f"{prefix}来源文件: trusted-nodes.yaml"
    return None


def interactive_proxy_label(proxy: dict[str, Any]) -> str:
    name = str(proxy.get("name", "<unnamed>"))
    source_label = interactive_proxy_source(proxy)
    if not source_label:
        return name
    return f"{name}（{source_label}）"


def mark_direct_exit_disabled(proxy: dict[str, Any]) -> None:
    name = proxy.get("name")
    meta = node_meta(name) if isinstance(name, str) else {}
    if not meta:
        raise ValueError("SS 节点名称无法按生成器格式解析")

    name = re.sub(r"-\[Direct=[^]]+\]", "", name)
    trusted_suffix = (
        f"-[Trusted={meta['trusted']}]" if meta.get("trusted") is not None else ""
    )
    if trusted_suffix and not name.endswith(trusted_suffix):
        raise ValueError("SS 节点名称的 Trusted 标记位置无效")
    insert_at = len(name) - len(trusted_suffix)
    proxy["name"] = name[:insert_at] + "-[Direct=false]" + name[insert_at:]
    proxy["_allow-direct-exit"] = False


def set_node_name_index(proxy: dict[str, Any], index: int) -> None:
    name = proxy.get("name")
    if not isinstance(name, str) or not node_meta(name):
        raise ValueError("生成节点名称无法按编号格式解析")
    match = re.match(
        r"^(VPS-\[[A-Z]+\.[A-Za-z]+\]-[A-Z0-9]+-)(\d+)(?=-\()",
        name,
    )
    if match is None:
        raise ValueError("生成节点名称无法按编号格式更新")
    proxy["name"] = f"{match.group(1)}{index:02d}{name[match.end(2):]}"


def align_node_indices_by_physical_node(
    proxies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Give one physical node the same regional index across its protocols."""
    by_region: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = {}
    for position, proxy in enumerate(proxies):
        name = proxy.get("name")
        meta = node_meta(name) if isinstance(name, str) else {}
        if not meta:
            raise ValueError("生成节点名称无法按编号格式解析")
        physical_id = proxy.get("_physical-node-id")
        if not isinstance(physical_id, str) or not physical_id:
            physical_id = f"__node_{position}"
        protocols = by_region.setdefault(meta["region"], {}).setdefault(
            physical_id, {}
        )
        protocols.setdefault(meta["proto"], []).append(proxy)

    for physical_nodes in by_region.values():
        next_index = 0
        for protocols in physical_nodes.values():
            block_size = max(len(nodes) for nodes in protocols.values())
            for nodes in protocols.values():
                for local_index, proxy in enumerate(nodes):
                    set_node_name_index(proxy, next_index + local_index)
            next_index += block_size
    return proxies


def interactive_ss_direct_exit(proxies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ss_nodes = [
        proxy for proxy in proxies
        if isinstance(proxy.get("type"), str) and proxy["type"].lower() == "ss"
    ]
    if not ss_nodes:
        return proxies

    while True:
        try:
            choice = input(
                "允许 SS 节点作为单节点代理出口？[Y/n，默认允许]："
            ).strip().lower()
        except EOFError as exc:
            raise SystemExit("输入已结束，已取消选择") from exc
        if choice in {"", "y", "yes", "是", "允许"}:
            return proxies
        if choice in {"n", "no", "否", "禁止"}:
            for proxy in ss_nodes:
                mark_direct_exit_disabled(proxy)
            print(f"已将 {len(ss_nodes)} 个 SS 节点标记为 [Direct=false]。")
            return proxies
        print("输入无效，请输入 y 或 n。")


def prioritize_h2_before_vless(proxies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = list(proxies)
    positions_by_region: dict[str, list[int]] = {}
    for index, proxy in enumerate(proxies):
        name = proxy.get("name")
        if not isinstance(name, str):
            continue
        meta = node_meta(name)
        if meta.get("proto") not in {"H2", "VLESS"}:
            continue
        positions_by_region.setdefault(meta["region"], []).append(index)

    for positions in positions_by_region.values():
        regional_nodes = sorted(
            (proxies[index] for index in positions),
            key=lambda proxy: node_meta(proxy["name"])["proto"] != "H2",
        )
        for index, proxy in zip(positions, regional_nodes):
            ordered[index] = proxy
    return ordered


def interactive_manual_order(
    items: list[Any],
    labels: list[str],
    item_kind: str,
    prompt_kind: str,
) -> list[Any]:
    if len(items) < 2:
        return items

    print(f"\n本次生成的{item_kind}及当前顺序：")
    for index, label in enumerate(labels, 1):
        print(f"  {index:>2}. {label}")
    while True:
        try:
            raw = input(
                f"输入完整{prompt_kind}顺序（如 3,1,2；直接回车保持当前顺序）："
            )
            order = parse_number_order(raw, len(items))
        except ValueError as exc:
            print(f"输入无效：{exc}")
            continue
        except EOFError as exc:
            raise SystemExit("输入已结束，已取消选择") from exc
        if order != list(range(len(items))):
            print(f"已按指定顺序排列{item_kind}。")
        return [items[index] for index in order]


def interactive_node_order(proxies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return interactive_manual_order(
        proxies,
        [interactive_proxy_label(proxy) for proxy in proxies],
        "基础节点",
        "节点",
    )


def interactive_chain_label(
    candidate: tuple[dict[str, Any], dict[str, Any]],
) -> str:
    exit_proxy, dialer = candidate
    name = chain_name(exit_proxy, dialer)
    exit_source = interactive_proxy_source(exit_proxy, "出口")
    dialer_source = interactive_proxy_source(dialer, "入口")
    labels: list[str] = []
    if exit_source:
        labels.append(exit_source)
    if dialer_source:
        labels.append(dialer_source)
    return f"{name}（{'；'.join(labels)}）" if labels else name


def interactive_chain_order(
    chains: list[tuple[dict[str, Any], dict[str, Any]]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return interactive_manual_order(
        chains,
        [interactive_chain_label(candidate) for candidate in chains],
        "代理链",
        "代理链",
    )


def chain_candidates(proxies: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for exit_proxy in proxies:
        exit_meta = node_meta(exit_proxy["name"])
        if not exit_meta:
            continue
        if not exit_proxy.get("_allow-chain-exit", True):
            continue
        declared_exit_protocols = exit_proxy.get("_chain-exit-protocol")
        if (declared_exit_protocols is not None
                and str(exit_proxy.get("type", "")).lower() not in str(declared_exit_protocols).split(",")):
            continue
        for dialer in proxies:
            dialer_meta = node_meta(dialer["name"])
            if (
                not dialer_meta
                or not dialer.get("_allow-relay", dialer_meta["role"] in {"Core", "Relay"})
                or dialer.get("_relay-protocol") not in {None, str(dialer.get("type", "")).lower()}
            ):
                continue
            exit_identity = exit_proxy.get("_physical-node-id")
            dialer_identity = dialer.get("_physical-node-id")
            if exit_identity and dialer_identity and exit_identity == dialer_identity:
                continue
            candidates.append((exit_proxy, dialer))
    return candidates


def route_key(candidate: tuple[dict[str, Any], dict[str, Any]]) -> tuple[str, str]:
    exit_proxy, dialer = candidate
    exit_meta = node_meta(exit_proxy["name"])
    exit_tag = exit_meta["region"]
    if exit_meta["role"] == "HomeIP":
        exit_tag += f".{exit_meta['role']}"
    return normalize_route_region(exit_tag), normalize_route_region(node_meta(dialer["name"])["region"])


def normalize_route_region(value: str) -> str:
    text = value.strip().upper()
    if text.endswith(".HOMEIP"):
        region = text[: -len(".HOMEIP")]
        if not re.fullmatch(r"[A-Z]{2}", region):
            raise ValueError(f"无效地区代码 {value!r}")
        return f"{region}.HomeIP"
    if not re.fullmatch(r"[A-Z]{2}", text):
        raise ValueError(f"无效地区代码 {value!r}")
    return text


def parse_number_selection(raw: str, maximum: int) -> set[int]:
    value = raw.strip().lower()
    if value in {"all", "a", "全部"}:
        return set(range(maximum))
    if value in {"none", "n", "无", "不生成"}:
        return set()

    selected: set[int] = set()
    for part in value.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            start_text, end_text = token.split("-", 1)
            start, end = int(start_text), int(end_text)
            if start > end:
                start, end = end, start
            numbers = range(start, end + 1)
        else:
            numbers = [int(token)]
        for number in numbers:
            if number < 1 or number > maximum:
                raise ValueError(f"编号 {number} 超出范围 1-{maximum}")
            selected.add(number - 1)
    return selected


def parse_number_order(raw: str, maximum: int) -> list[int]:
    value = raw.strip()
    if not value:
        return list(range(maximum))

    parts = [part.strip() for part in value.split(",")]
    if any(not re.fullmatch(r"\d+", part) for part in parts):
        raise ValueError("请用逗号分隔输入节点编号")

    selected: list[int] = []
    seen: set[int] = set()
    for part in parts:
        number = int(part)
        if number < 1 or number > maximum:
            raise ValueError(f"节点编号必须在 1-{maximum} 范围内")
        if number in seen:
            raise ValueError(f"节点编号 {number} 重复")
        seen.add(number)
        selected.append(number - 1)
    if len(selected) != maximum:
        raise ValueError(f"必须恰好输入全部 {maximum} 个节点编号")
    return selected


def prompt_number_selection(maximum: int) -> set[int]:
    while True:
        try:
            return parse_number_selection(input("请输入编号（如 1,3-5；all=全部；none=不选）："), maximum)
        except ValueError as exc:
            print(f"输入无效：{exc}")
        except EOFError as exc:
            raise SystemExit("输入已结束，已取消选择") from exc


def exclude_by_patterns(proxies: list[dict[str, Any]], patterns: list[str]) -> list[dict[str, Any]]:
    if not patterns:
        return proxies
    try:
        compiled = [re.compile(pattern, re.IGNORECASE) for pattern in patterns]
    except re.error as exc:
        raise SystemExit(f"无效的 --exclude-node 正则表达式：{exc}") from exc
    kept = [proxy for proxy in proxies if not any(pattern.search(proxy["name"]) for pattern in compiled)]
    if not kept:
        raise SystemExit("过滤后没有剩余节点")
    return kept


def interactive_exclude_nodes(proxies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    print(f"\n发现 {len(proxies)} 个基础节点：")
    for index, proxy in enumerate(proxies, 1):
        print(f"  {index:>2}. {interactive_proxy_label(proxy)}")
    while True:
        try:
            raw = input(
                "要剔除哪些基础节点？输入编号/范围（如 2,5-6）；直接回车或 none 表示不剔除："
            )
            excluded = parse_number_selection(raw or "none", len(proxies))
        except ValueError as exc:
            print(f"输入无效：{exc}")
            continue
        kept = [proxy for index, proxy in enumerate(proxies) if index not in excluded]
        if not kept:
            print("不能剔除全部基础节点，请重新选择。")
            continue
        if excluded:
            print(f"已剔除 {len(excluded)} 个节点，剩余 {len(kept)} 个；相关代理链也不会生成。")
        return kept


def interactive_selection(
    proxies: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    str,
    list[tuple[dict[str, Any], dict[str, Any]]],
]:
    proxies = interactive_exclude_nodes(proxies)
    proxies = interactive_ss_direct_exit(proxies)
    print("\n输出格式：")
    print("  1. Clash Verge Rev 扩展配置（proxies 覆写，推荐）")
    print("  2. 主配置 proxies 模板（可直接写入主配置）")
    print("  3. 仅基础节点 YAML（不生成代理链）")
    while True:
        choice = input("请选择 [1-3，默认 1]：").strip() or "1"
        if choice in {"1", "2", "3"}:
            break
        print("输入无效，请选择 1、2 或 3。")
    output_format = {"1": "merge", "2": "template", "3": "plain"}[choice]
    chains: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if output_format != "plain":
        candidates = chain_candidates(proxies)

        print(f"\n可生成 {len(candidates)} 条代理链：")
        print("  1. 全部生成")
        print("  2. 按出口地区 <- 入口地区选择")
        print("  3. 逐条选择")
        print("  4. 不生成代理链")
        while True:
            choice = input("请选择 [1-4，默认 2]：").strip() or "2"
            if choice in {"1", "2", "3", "4"}:
                break
            print("输入无效，请选择 1、2、3 或 4。")

        if choice == "1":
            chains = candidates
        elif choice == "2":
            routes: list[tuple[str, str]] = []
            counts: dict[tuple[str, str], int] = {}
            for candidate in candidates:
                key = route_key(candidate)
                if key not in counts:
                    routes.append(key)
                    counts[key] = 0
                counts[key] += 1
            print("\n代理链方向（出口 <- 入口）：")
            for index, key in enumerate(routes, 1):
                print(f"  {index:>2}. {key[0]} <- {key[1]}（{counts[key]} 条）")
            selected_routes = {
                routes[index] for index in prompt_number_selection(len(routes))
            }
            chains = [
                candidate for candidate in candidates
                if route_key(candidate) in selected_routes
            ]
        elif choice == "3":
            print("\n具体代理链：")
            for index, candidate in enumerate(candidates, 1):
                print(f"  {index:>2}. {interactive_chain_label(candidate)}")
            selected = prompt_number_selection(len(candidates))
            chains = [
                candidate for index, candidate in enumerate(candidates)
                if index in selected
            ]

    proxies = interactive_node_order(proxies)
    chains = interactive_chain_order(chains)
    return proxies, output_format, chains


def select_routes(
    proxies: list[dict[str, Any]], route_spec: str
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    candidates = chain_candidates(proxies)
    available = {route_key(candidate) for candidate in candidates}
    requested: set[tuple[str, str]] = set()
    for raw in route_spec.split(","):
        token = raw.strip().replace(" ", "")
        if not token:
            continue
        separator = "<-" if "<-" in token else ":"
        if separator not in token:
            raise SystemExit(f"无效方向 {raw!r}；请使用 'HK<-JP,US<-HK' 或 'HK:JP,US:HK'")
        raw_exit_region, raw_dialer_region = token.split(separator, 1)
        try:
            exit_region = normalize_route_region(raw_exit_region)
            dialer_region = normalize_route_region(raw_dialer_region)
        except ValueError as exc:
            raise SystemExit(f"无效方向 {raw!r}：{exc}") from exc
        key = (exit_region, dialer_region)
        if key not in available:
            raise SystemExit(f"没有可用的代理链方向：{exit_region} <- {dialer_region}")
        requested.add(key)
    return [candidate for candidate in candidates if route_key(candidate) in requested]


def render_template(
    proxies: list[dict[str, Any]],
    chains: list[tuple[dict[str, Any], dict[str, Any]]],
) -> str:
    # Clash Verge Rev 1.7+ 的 YAML 扩展配置使用字段覆写；
    # prepend/append 已移到订阅的可视化编辑功能，不再输出旧式 prepend-proxies。
    ensure_unique_anchors(proxies)
    lines: list[str] = ["proxies:"]
    current_region = None

    for proxy in proxies:
        meta = node_meta(proxy["name"])
        region = meta.get("region", "XX")
        if region != current_region:
            lines.extend(
                [
                    "",
                    "  ###  --------------------------------------------------------------------",
                    f"  ###  {region} - VPS nodes",
                    "  ###  --------------------------------------------------------------------",
                    "",
                ]
            )
            current_region = region
        lines.append(f"    - {flow_map(ordered_items(proxy), anchor_name(proxy['name']))}")

    lines.extend(["", "", "###### START ClashMeta_Only proxy chains", ""])

    selected_names = {chain_name(*candidate) for candidate in chains}
    for exit_proxy in proxies:
        exit_meta = node_meta(exit_proxy["name"])
        if not exit_meta:
            continue
        exit_chains = [
            candidate
            for candidate in chains
            if candidate[0]["name"] == exit_proxy["name"] and chain_name(*candidate) in selected_names
        ]
        if not exit_chains:
            continue
        lines.extend(
            [
                f"  ###  {exit_meta['region']}.{exit_meta['role']} {exit_meta['proto']}-{exit_meta['idx']} exit",
                "",
            ]
        )
        for _, dialer in exit_chains:
            lines.append(
                "    - "
                + "{ "
                + f"name : {yaml_scalar(chain_name(exit_proxy, dialer))} , "
                + f"<< : *{anchor_name(exit_proxy['name'])} , "
                + f"dialer-proxy : {yaml_scalar(dialer['name'])}"
                + " }"
            )
        lines.append("")

    lines.append("###### END ClashMeta_Only proxy chains")
    return "\n".join(lines).rstrip() + "\n"


def write_template(
    proxies: list[dict[str, Any]],
    chains: list[tuple[dict[str, Any], dict[str, Any]]],
    output: Path,
) -> None:
    secure_write(output, render_template(proxies, chains))


def _replace_flow_members(line: str, members: list[str]) -> str:
    match = re.search(r"\bproxies\s*:\s*\[", line)
    if match is None:
        raise ValueError("Mihomo 策略组缺少可编辑的 proxies 列表")
    quoted: str | None = None
    escaped = False
    end = None
    for index in range(match.end(), len(line)):
        char = line[index]
        if escaped:
            escaped = False
        elif char == "\\" and quoted:
            escaped = True
        elif char == quoted:
            quoted = None
        elif char in {"'", '"'} and quoted is None:
            quoted = char
        elif char == "]" and quoted is None:
            end = index
            break
    if end is None:
        raise ValueError("Mihomo 策略组的 proxies 列表未闭合")
    return line[:match.end()] + " " + " , ".join(yaml_scalar(item) for item in members) + " " + line[end:]


def render_stash_override(
    proxies: list[dict[str, Any]],
    chains: list[tuple[dict[str, Any], dict[str, Any]]],
    mihomo_config: Path = MIHOMO_CONFIG,
) -> str:
    """Render a Stash override with only populated node and route groups."""
    groups = load_mihomo_proxy_groups(mihomo_config)
    names = [proxy["name"] for proxy in proxies]
    names.extend(chain_name(*candidate) for candidate in chains)
    members: dict[str, list[str]] = {}

    def available(name: str) -> bool:
        if name in members:
            return bool(members[name])
        group = groups[name]
        if group.get("include-all"):
            candidates = [item for item in names if _group_matches_proxy(group, item)]
        else:
            candidates = [item for item in group.get("proxies", [])
                          if item in PROXY_GROUP_BUILTINS or available(item)]
        members[name] = list(dict.fromkeys(candidates))
        return bool(members[name])

    for name in groups:
        available(name)

    source = mihomo_config.read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(source) if line == "proxy-groups:"), None)
    if start is None:
        raise ValueError("Mihomo 配置缺少 proxy-groups 段")
    end = next((i for i in range(start + 1, len(source))
                if source[i] and not source[i][0].isspace()
                and (not source[i].startswith("#")
                     or source[i].startswith("# ==="))), len(source))
    section = source[start + 1:end]
    group_lines = [line for line in section if line.lstrip().startswith("- {")]
    if len(group_lines) != len(groups):
        raise ValueError("Mihomo 策略组须为逐行 flow 映射，才能保留 Stash 格式")
    output_lines: list[str] = []
    group_iter = iter(groups)
    for line in section:
        if not line.lstrip().startswith("- {"):
            output_lines.append(line)
            continue
        name = next(group_iter)
        if not members[name]:
            continue
        group = groups[name]
        # Filter matches determine availability only. Keep explicit fallbacks
        # such as REJECT alongside include-all, without duplicating nodes.
        if not group.get("include-all") and members[name] != group.get("proxies", []):
            line = _replace_flow_members(line, members[name])
        output_lines.append(line)
    while output_lines and not output_lines[-1].strip():
        output_lines.pop()
    proxy_text = render_template(proxies, chains)
    return "name: stash-nodes.generated\ncategory: System\n" + proxy_text + "\n# ── 策略组 ──\nproxy-groups: #!replace\n" + "\n".join(output_lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="从各 VPS 本地配置生成 Mihomo 节点和代理链")
    parser.add_argument(
        "--mihomo-config",
        type=Path,
        default=MIHOMO_CONFIG,
        help=f"用于校验节点筛选和生成 Stash 策略组的 Mihomo 配置（默认 {MIHOMO_CONFIG.name}）",
    )
    parser.add_argument(
        "--hosts-dir",
        type=Path,
        default=default_hosts_dir(),
        help="包含受管主机 ID 私有配置目录（兼容旧 vps-*）（默认 CLASH_HOSTS_DIR 或 ~/.config/infra/hosts）",
    )
    parser.add_argument(
        "--trusted-nodes-file",
        type=Path,
        help=(
            "私有可信节点 YAML（默认 CLASH_TRUSTED_NODES_FILE 或 "
            "~/.config/clash/trusted-nodes.yaml）"
        ),
    )
    parser.add_argument(
        "--ansible-host-vars-dir",
        type=Path,
        default=default_ansible_host_vars_dir(),
        help=(
            "Ansible host_vars 目录；其中 vps_clash_* 公共角色字段优先于 "
            "host.env（默认 CLASH_ANSIBLE_HOST_VARS_DIR 或相邻 infra 仓库）"
        ),
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help="输出文件（plain 默认 nodes.yaml，其余格式默认 clash-vps.generated.yaml）",
    )
    parser.add_argument("--raw-output", type=Path, help="额外输出仅含基础节点的 proxies YAML")
    parser.add_argument("--stash-output", type=Path,
                        help="额外输出 Stash override（默认与主输出同目录）")
    parser.add_argument("--no-stash", action="store_true", help="不生成 Stash override")
    parser.add_argument('--audit', action='store_true', help='显示参数转换审计（仅字段名，不显示凭据值）')
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--plain", action="store_true", help="仅输出基础节点")
    formats.add_argument(
        "--template",
        action="store_true",
        help="输出 proxies 模板和代理链（与 --merge 同义）",
    )
    formats.add_argument(
        "--merge",
        action="store_true",
        help="输出 Clash Verge Rev 扩展配置（与 --template 同义）",
    )
    parser.add_argument("--interactive", "-i", action="store_true", help="交互选择输出格式和代理链")
    parser.add_argument(
        "--chains",
        choices=("all", "none"),
        default=None,
        help="非交互模式生成全部或不生成代理链；指定后默认使用模板格式",
    )
    parser.add_argument(
        "--exclude-node",
        action="append",
        default=[],
        metavar="REGEX",
        help="按节点名称正则剔除基础节点，可重复使用；相关代理链也会被剔除",
    )
    parser.add_argument(
        "--routes",
        help="仅生成指定方向，例如 'HK<-JP,US<-HK'；也可写成 'HK:JP,US:HK'",
    )
    args = parser.parse_args(argv)
    if args.no_stash and args.stash_output is not None:
        parser.error("--no-stash 不能与 --stash-output 同时使用")
    if args.interactive and any(
        (
            args.plain,
            args.template,
            args.merge,
            args.chains is not None,
            args.routes is not None,
            bool(args.exclude_node),
        )
    ):
        parser.error(
            "--interactive 不能与 --plain/--template/--merge/--chains/"
            "--routes/--exclude-node 同时使用"
        )
    if args.plain and (args.chains is not None or args.routes is not None):
        parser.error("--plain 不能与 --chains 或 --routes 同时使用")
    if args.routes is not None and args.chains is not None:
        parser.error("--routes 不能与 --chains 同时使用")
    return args


def apply_default_invocation(args: argparse.Namespace, invoked_without_args: bool) -> None:
    if not invoked_without_args:
        return
    args.interactive = True
    args.output = SCRIPT_DIR / "clash-vps.generated.yaml"
    args.raw_output = SCRIPT_DIR / "nodes.yaml"


def validate_output_paths(
    paths: list[tuple[str, Path | None]],
    inputs: list[Path] | None = None,
) -> None:
    seen: dict[Path, str] = {}
    inodes: dict[tuple[int, int], str] = {}
    protected = {path.expanduser().resolve() for path in inputs or []}
    protected_inodes = {
        (p.stat().st_dev, p.stat().st_ino) for p in protected if p.is_file()
    }
    for label, path in paths:
        if path is None:
            continue
        resolved = path.expanduser().resolve()
        if resolved.exists() and not resolved.is_file():
            raise SystemExit(f"输出路径无效：{label} 必须是普通文件 {path}")
        for parent in resolved.parents:
            if parent.exists() and not parent.is_dir():
                raise SystemExit(f"输出路径无效：{label} 的父路径不是目录 {parent}")
        for previous_path, previous_label in seen.items():
            if previous_path in resolved.parents or resolved in previous_path.parents:
                raise SystemExit(f"输出路径冲突：{previous_label} 和 {label} 不能互为父路径")
        identity = None
        if resolved.is_file():
            status = resolved.stat()
            identity = (status.st_dev, status.st_ino)
        if resolved in protected or identity in protected_inodes:
            raise SystemExit(f"输出路径冲突：{label} 会覆盖输入文件 {path}")
        previous = seen.get(resolved)
        if identity is not None:
            previous = previous or inodes.get(identity)
            inodes[identity] = label
        if previous is not None:
            raise SystemExit(
                f"输出路径冲突：{previous} 和 {label} 都是 {resolved}；"
                "请显式指定不同文件"
            )
        seen[resolved] = label


def input_paths(hosts_dir: Path, trusted_file: Path,
                ansible_dir: Path | None) -> list[Path]:
    paths = [trusted_file]
    for host in managed_host_directories(hosts_dir):
        if host.name == 'vps-template' or not (host / 'host.env').is_file():
            continue
        paths.extend(host / relative for relative in (
            'host.env', 'secrets/client/clash-nodes.yaml', 'client/clash-nodes.yaml',
            'secrets/xray-inbounds.json', 'secrets/hysteria.yaml',
            'config/hysteria/config.yaml',
        ))
        paths.extend((host / 'config/xray').glob('*.json'))
        if ansible_dir:
            managed_host_vars_path(ansible_dir, host.name)
            host_id = managed_host_id(host.name)
            paths.extend((ansible_dir / f'{host_id}.yml', ansible_dir / f'vps-{host_id}.yml'))
    return paths


def main(argv: list[str] | None = None) -> int:
    invoked_without_args = len(sys.argv) == 1 if argv is None else len(argv) == 0
    args = parse_args(argv)
    apply_default_invocation(args, invoked_without_args)
    hosts_dir = args.hosts_dir.expanduser().resolve()
    trusted_nodes_file = (
        args.trusted_nodes_file or default_trusted_nodes_file()
    ).expanduser().resolve()
    explicit_trusted = args.trusted_nodes_file is not None or bool(os.environ.get('CLASH_TRUSTED_NODES_FILE'))
    if explicit_trusted and not trusted_nodes_file.is_file():
        raise SystemExit('显式指定的 trusted-nodes 文件不存在或不是普通文件')
    ansible_host_vars_dir = (
        args.ansible_host_vars_dir.expanduser().resolve()
        if args.ansible_host_vars_dir
        else None
    )
    counters: dict[tuple[str, str], int] = {}
    protected_inputs = input_paths(hosts_dir, trusted_nodes_file,
                                   ansible_host_vars_dir)
    mihomo_config = args.mihomo_config.expanduser().resolve()
    protected_inputs.append(mihomo_config)
    validate_output_paths([
        ('主输出', args.output), ('raw-output', args.raw_output),
        ('stash-output', args.stash_output),
    ], protected_inputs)
    try:
        proxies = collect_proxies(hosts_dir, ansible_host_vars_dir, counters)
        trusted_nodes = load_trusted_nodes(trusted_nodes_file, counters)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    if trusted_nodes:
        proxies.extend(trusted_nodes)
        print(
            f"已导入 {len(trusted_nodes)} 个 trusted-nodes.yaml 节点；"
            "nodes 格式按显式能力处理。"
        )
    if not proxies:
        raise SystemExit(
            f"没有在 {hosts_dir} 或 {trusted_nodes_file} 找到节点；"
            "请检查受管主机 host.env 或 trusted-nodes.yaml"
        )
    try:
        proxies = align_node_indices_by_physical_node(proxies)
    except ValueError as exc:
        raise SystemExit(f"无法统一节点编号：{exc}") from exc
    proxies = prioritize_h2_before_vless(proxies)
    if args.audit:
        for proxy in proxies:
            audit = proxy.get('_conversion-audit')
            if audit:
                print(json.dumps({'node': proxy['name'], **audit}, ensure_ascii=False))

    if args.interactive:
        proxies, output_format, chains = interactive_selection(proxies)
    else:
        before = len(proxies)
        proxies = exclude_by_patterns(proxies, args.exclude_node)
        if len(proxies) != before:
            print(f"excluded {before - len(proxies)} base nodes, {len(proxies)} remaining")
        if args.plain:
            output_format = "plain"
        elif args.merge:
            output_format = "merge"
        elif args.template or args.routes or args.chains is not None:
            output_format = "template"
        else:
            output_format = "plain"
        if output_format == "plain" or args.chains == "none":
            chains = []
        elif args.routes:
            chains = select_routes(proxies, args.routes)
        else:
            chains = chain_candidates(proxies)

    default_output = OUT if output_format == "plain" else SCRIPT_DIR / "clash-vps.generated.yaml"
    output = (args.output or default_output).expanduser()
    stash_output = None if args.no_stash else (
        args.stash_output.expanduser() if args.stash_output
        else output.parent / STASH_OUT.name
    )
    raw_output = args.raw_output.expanduser() if args.raw_output else None
    validate_output_paths(
        [
            ("主输出", output),
            ("raw-output", raw_output),
            ("stash-output", stash_output),
        ],
        protected_inputs,
    )

    if output_format != "plain" or stash_output:
        try:
            validate_generated_against_config(proxies, chains, mihomo_config)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise SystemExit(f"生成结果与 Mihomo 配置不一致：{exc}") from exc

    # Render every requested format before replacing any user output. Staging
    # files contain credentials and live only in a private temporary directory.
    rendered: list[tuple[Path, str]] = []
    with tempfile.TemporaryDirectory(prefix='clash-node-render-') as staging:
        stage = Path(staging)
        label, destination = '主输出', output
        try:
            primary = stage / 'main.yaml'
            if output_format == 'plain':
                write_plain(proxies, primary)
            else:
                write_template(proxies, chains, primary)
            load_yaml(primary)
            rendered.append((output, primary.read_text(encoding='utf-8')))
            if raw_output:
                label, destination = 'raw-output', raw_output
                raw = stage / 'raw.yaml'
                write_plain(proxies, raw)
                load_yaml(raw)
                rendered.append((raw_output, raw.read_text(encoding='utf-8')))
            if stash_output:
                label, destination = 'Stash 输出', stash_output
                stash = stage / 'stash.stoverride'
                secure_write(stash, render_stash_override(proxies, chains, mihomo_config))
                load_yaml(stash)
                rendered.append((stash_output, stash.read_text(encoding='utf-8')))
        except (OSError, ValueError) as exc:
            raise SystemExit(f'无法写入{label} {destination}：{exc}') from exc
    validate_output_paths([('主输出', output), ('raw-output', raw_output),
                           ('stash-output', stash_output)], protected_inputs)
    for destination, content in rendered:
        try:
            secure_write(destination, content)
        except OSError as exc:
            raise SystemExit(f'无法写入输出 {destination}：{exc}') from exc
    print(
        f"wrote {output} ({len(proxies)} base nodes, {len(chains)} chains, "
        f"format={output_format})"
    )
    if raw_output:
        print(f"wrote {raw_output} ({len(proxies)} nodes, raw=True)")
    if stash_output:
        print(f"wrote {stash_output} ({len(proxies)} base nodes, {len(chains)} chains, format=stash)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
