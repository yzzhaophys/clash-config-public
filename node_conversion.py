"""Explicit server-to-client mappings. Unknown client requirements fail closed.

Already-client-side Clash inventories are copied by the generator instead of
being passed through these server configuration converters.
"""

import base64
import copy
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit


def mapping(value: Any, field: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f'{field} 必须是映射')
    if any(not isinstance(key, str) for key in value):
        raise ValueError(f'{field} 的字段名必须是字符串')
    return value


def audit_fields(data: dict, converted: set, server_only: set, field: str,
                 audit: dict) -> None:
    unknown = set(data) - converted - server_only
    if unknown:
        raise ValueError(
            f'{field}: 暂不支持转换字段 {", ".join(sorted(unknown))}；'
            '请通过客户端 inventory 提供完整 Clash 参数'
        )
    audit['converted'].extend(f'{field}.{k}' for k in sorted(set(data) & converted))
    audit['server-only'].extend(f'{field}.{k}' for k in sorted(set(data) & server_only))


def copy_fields(source: dict, target: dict, names: dict) -> None:
    for key, renamed in names.items():
        if key in source:
            target[renamed] = copy.deepcopy(source[key])


def string(value: Any, field: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value) or '\n' in value or '\r' in value:
        raise ValueError(f'{field} 必须是有效字符串')
    return value


def domain_name(value: Any, field: str) -> str:
    """Require an ASCII DNS name, rejecting IP literals and malformed labels."""
    value = string(value, field)
    pattern = (r'(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+'
               r'[A-Za-z](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?')
    if len(value) > 253 or re.fullmatch(pattern, value) is None:
        raise ValueError(f'{field} 必须是 DNS 域名，不能使用 IP 地址')
    return value


def reality_public_key(value: Any, field: str) -> str:
    value = string(value, field)
    try:
        if re.fullmatch(r'[A-Za-z0-9_-]{43}', value) is None:
            raise ValueError
        raw = base64.urlsafe_b64decode(value + '=')
        if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode().rstrip('=') != value:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError(f'{field} 必须是规范的 32 字节 Reality 公钥') from None
    return value


def reality_short_id(value: Any, field: str) -> str:
    value = string(value, field)
    if re.fullmatch(r'(?:[0-9a-f]{2}){1,8}', value) is None:
        raise ValueError(f'{field} 必须是 1–8 字节的小写十六进制 short ID')
    return value


def validate_vless_client_parameters(proxy: dict, field: str) -> None:
    """Reject incomplete Reality client settings and IP-valued SNI before export."""
    for key in ('servername', 'sni'):
        if key in proxy:
            domain_name(proxy[key], f'{field}.{key}')
    if 'servername' in proxy and 'sni' in proxy and proxy['servername'] != proxy['sni']:
        raise ValueError(f'{field}: sni 与 servername 不一致')
    if 'reality-opts' not in proxy:
        return
    reality = mapping(proxy['reality-opts'], f'{field}.reality-opts')
    if proxy.get('tls') is not True:
        raise ValueError(f'{field}: Reality 节点必须显式启用 tls')
    reality_public_key(reality.get('public-key'), f'{field}.reality-opts.public-key')
    reality_short_id(reality.get('short-id'), f'{field}.reality-opts.short-id')
    if 'servername' not in proxy:
        raise ValueError(f'{field}: Reality 节点缺少 servername DNS 域名')


def validate_fields(data: dict, field: str, *, strings=(), lists=(),
                    booleans=(), integers=()) -> None:
    """Validate present mapped fields without defaults, coercion or value disclosure."""
    for key in strings:
        if key in data:
            string(data[key], f'{field}.{key}', empty=True)
    for key in lists:
        if key in data:
            if not isinstance(data[key], list):
                raise ValueError(f'{field}.{key} 必须是字符串列表')
            for value in data[key]:
                string(value, f'{field}.{key}[]', empty=True)
    for key in booleans:
        if key in data and not isinstance(data[key], bool):
            raise ValueError(f'{field}.{key} 必须是布尔值')
    for key in integers:
        if key in data and (type(data[key]) is not int or data[key] < 0):
            raise ValueError(f'{field}.{key} 必须是非负整数')


def shadowsocks_options(inbound: dict, field: str) -> dict:
    """Convert native Shadowsocks only; other transports require inventory."""
    audit = {'converted': [], 'server-only': [], 'derived': []}
    audit_fields(inbound, {'protocol', 'port', 'settings', 'streamSettings'},
                 {'tag', 'listen', 'sniffing', 'allocate'}, field, audit)
    settings = mapping(inbound.get('settings'), f'{field}.settings')
    audit_fields(settings, {'method', 'password', 'network'}, {'level', 'ivCheck'},
                 f'{field}.settings', audit)
    validate_fields(settings, f'{field}.settings', integers=('level',), booleans=('ivCheck',))
    network = settings.get('network', 'tcp')
    if not isinstance(network, str) or network not in {'tcp', 'udp', 'tcp,udp', 'udp,tcp'}:
        raise ValueError(f'{field}.settings.network 必须是 tcp、udp 或 tcp,udp')
    out = {'cipher': string(settings.get('method'), f'{field}.settings.method'),
           'password': string(settings.get('password'), f'{field}.settings.password'),
           'udp': 'udp' in network.split(',')}
    audit['derived'].append('udp from settings.network (Xray default: tcp when absent)')
    if 'streamSettings' in inbound:
        stream = mapping(inbound['streamSettings'], f'{field}.streamSettings')
        audit_fields(stream, {'network', 'security'}, {'sockopt'},
                     f'{field}.streamSettings', audit)
        if 'network' in stream and stream['network'] not in ('tcp', 'raw'):
            raise ValueError(f'{field}.streamSettings.network 需要完整客户端 inventory')
        if 'security' in stream and stream['security'] not in ('none', ''):
            raise ValueError(f'{field}.streamSettings.security 需要完整客户端 inventory')
        if 'sockopt' in stream:
            mapping(stream['sockopt'], f'{field}.streamSettings.sockopt')
        audit['derived'].append('native Shadowsocks from TCP/raw transport without stream TLS')
    out['_conversion-audit'] = audit
    return out


def xray_options(inbound: dict, client: dict, field: str, *, standard_vps: bool = False) -> dict:
    audit = {'converted': [], 'server-only': [], 'derived': []}
    audit_fields(inbound, {'protocol', 'port', 'settings', 'streamSettings'},
                 {'tag', 'listen', 'sniffing', 'allocate'}, field, audit)
    settings = mapping(inbound.get('settings', {}), f'{field}.settings')
    audit_fields(settings, {'clients', 'decryption'}, {'fallbacks'}, f'{field}.settings', audit)
    if settings.get('decryption') not in (None, '', 'none'):
        raise ValueError(f'{field}.settings.decryption: 加密客户端参数需由 inventory 明确提供')
    audit_fields(client, {'id', 'flow', 'encryption'}, {'email', 'level'}, f'{field}.client', audit)
    validate_fields(client, f'{field}.client', strings=('flow', 'encryption'))
    out = {}
    copy_fields(client, out, {'flow': 'flow', 'encryption': 'encryption'})
    stream = mapping(inbound.get('streamSettings', {}), f'{field}.streamSettings')
    audit_fields(stream, {'network', 'security', 'tlsSettings', 'realitySettings',
                         'tcpSettings', 'rawSettings', 'wsSettings', 'grpcSettings', 'httpSettings'},
                 {'sockopt'}, f'{field}.streamSettings', audit)
    raw_network = stream.get('network', 'tcp')
    if not isinstance(raw_network, str):
        raise ValueError(f'{field}.network 必须是字符串')
    network = {'raw': 'tcp', 'websocket': 'ws', 'http': 'h2'}.get(raw_network.lower(), raw_network.lower())
    if network not in {'tcp', 'ws', 'grpc', 'h2'}:
        raise ValueError(f'{field}.network 暂不支持转换；请使用客户端 inventory')
    if 'network' in stream:
        out['network'] = network
    expected_settings = {'tcp': {'tcpSettings', 'rawSettings'}, 'ws': {'wsSettings'},
                         'grpc': {'grpcSettings'}, 'h2': {'httpSettings'}}[network]
    for key in {'tcpSettings', 'rawSettings', 'wsSettings', 'grpcSettings', 'httpSettings'} & set(stream):
        if key not in expected_settings:
            raise ValueError(f'{field}.{key} 与 network 不一致，不能静默忽略')

    if network == 'tcp':
        for key in expected_settings & set(stream):
            opts = mapping(stream[key], f'{field}.{key}')
            audit_fields(opts, {'header', 'acceptProxyProtocol'}, set(), f'{field}.{key}', audit)
            if opts.get('acceptProxyProtocol', False) is not False:
                raise ValueError(f'{field}.{key}.acceptProxyProtocol 需要显式客户端 inventory')
            if 'header' in opts:
                header = mapping(opts['header'], f'{field}.{key}.header')
                if set(header) - {'type'} or header.get('type', 'none') != 'none':
                    raise ValueError(f'{field}.{key}.header 暂不支持转换；请使用客户端 inventory')
    elif network == 'ws':
        ws = mapping(stream.get('wsSettings', {}), f'{field}.wsSettings')
        audit_fields(ws, {'path', 'headers', 'host', 'maxEarlyData', 'earlyDataHeaderName', 'acceptProxyProtocol'},
                     set(), f'{field}.wsSettings', audit)
        if ws.get('acceptProxyProtocol', False) is not False:
            raise ValueError(f'{field}.wsSettings.acceptProxyProtocol 需要显式客户端 inventory')
        opts = {}
        validate_fields(ws, f'{field}.wsSettings',
                        strings=('path', 'host', 'earlyDataHeaderName'),
                        integers=('maxEarlyData',))
        copy_fields(ws, opts, {'path': 'path', 'headers': 'headers',
                              'maxEarlyData': 'max-early-data', 'earlyDataHeaderName': 'early-data-header-name'})
        if 'headers' in opts:
            mapping(opts['headers'], f'{field}.wsSettings.headers')
            for value in opts['headers'].values():
                string(value, f'{field}.wsSettings.headers value', empty=True)
        if 'host' in ws:
            headers = opts.setdefault('headers', {})
            existing = next((v for k, v in headers.items() if k.lower() == 'host'), None)
            if existing is not None and existing != ws['host']:
                raise ValueError(f'{field}.wsSettings.host 与 headers.Host 冲突')
            for k in list(headers):
                if k.lower() == 'host':
                    del headers[k]
            headers['Host'] = copy.deepcopy(ws['host'])
        if 'path' in opts:
            path = string(opts['path'], f'{field}.wsSettings.path', empty=True)
            parsed = urlsplit(path)
            query = parse_qsl(parsed.query, keep_blank_values=True)
            early = [v for k, v in query if k == 'ed']
            if early:
                if len(early) != 1 or not early[0].isdigit():
                    raise ValueError(f'{field}.wsSettings.path 的 ed 参数无效')
                value = int(early[0])
                if 'max-early-data' in opts and opts['max-early-data'] != value:
                    raise ValueError(f'{field}.wsSettings 的 early-data 参数冲突')
                opts['max-early-data'] = value
                if value:
                    opts.setdefault('early-data-header-name', 'Sec-WebSocket-Protocol')
                    audit['derived'].append('ws early-data header from Xray ed protocol')
                # Preserve the spelling/encoding of unrelated query parameters.
                remaining = [part for part in parsed.query.split('&')
                             if not any(k == 'ed' for k, _ in parse_qsl(part, keep_blank_values=True))]
                opts['path'] = urlunsplit(parsed._replace(query='&'.join(remaining)))
        if opts or 'wsSettings' in stream:
            out['ws-opts'] = opts
    elif network == 'grpc':
        grpc = mapping(stream.get('grpcSettings', {}), f'{field}.grpcSettings')
        audit_fields(grpc, {'serviceName'}, set(), f'{field}.grpcSettings', audit)
        validate_fields(grpc, f'{field}.grpcSettings', strings=('serviceName',))
        opts = {}
        copy_fields(grpc, opts, {'serviceName': 'grpc-service-name'})
        if opts or 'grpcSettings' in stream:
            out['grpc-opts'] = opts
    elif network == 'h2':
        http = mapping(stream.get('httpSettings', {}), f'{field}.httpSettings')
        audit_fields(http, {'host', 'path'}, set(), f'{field}.httpSettings', audit)
        validate_fields(http, f'{field}.httpSettings', strings=('path',), lists=('host',))
        opts = {}
        copy_fields(http, opts, {'host': 'host', 'path': 'path'})
        if opts or 'httpSettings' in stream:
            out['h2-opts'] = opts

    security = stream.get('security', 'none')
    if not isinstance(security, str) or security not in {'none', 'tls', 'reality', ''}:
        raise ValueError(f'{field}.security 暂不支持转换；请使用客户端 inventory')
    for key, expected in [('tlsSettings', 'tls'), ('realitySettings', 'reality')]:
        if key in stream and security != expected:
            raise ValueError(f'{field}.{key} 与 security 不一致，不能静默忽略')
    if 'security' in stream:
        out['tls'] = security in {'tls', 'reality'}
    if (standard_vps and out.get('network') == 'tcp' and security == 'tls'
            and settings.get('decryption') == 'none' and not client.get('flow')):
        out['udp'] = True
        audit['derived'].append('udp: true (standard_vps Xray VLESS TCP/TLS, decryption none, no flow)')
    if security == 'tls':
        tls = mapping(stream.get('tlsSettings', {}), f'{field}.tlsSettings')
        audit_fields(tls, {'serverName', 'alpn', 'allowInsecure', 'fingerprint'},
                     {'certificates', 'rejectUnknownSni'}, f'{field}.tlsSettings', audit)
        validate_fields(tls, f'{field}.tlsSettings', strings=('serverName', 'fingerprint'),
                        lists=('alpn',), booleans=('allowInsecure',))
        if 'serverName' in tls:
            domain_name(tls['serverName'], f'{field}.tlsSettings.serverName')
        copy_fields(tls, out, {'serverName': 'servername', 'alpn': 'alpn',
                              'allowInsecure': 'skip-cert-verify', 'fingerprint': 'client-fingerprint'})
    elif security == 'reality':
        reality = mapping(stream.get('realitySettings', {}), f'{field}.realitySettings')
        audit_fields(reality, {'publicKey', 'shortIds', 'serverNames', 'fingerprint'},
                     {'privateKey', 'show', 'dest', 'target', 'xver', 'minClientVer',
                      'maxClientVer', 'maxTimeDiff', 'limitFallbackUpload', 'limitFallbackDownload'},
                     f'{field}.realitySettings', audit)
        public = reality_public_key(
            reality.get('publicKey'),
            f'{field}.realitySettings.publicKey 缺失；请提供客户端 inventory，私钥不会导出',
        )
        opts = {'public-key': public}
        validate_fields(reality, f'{field}.realitySettings', strings=('fingerprint',),
                        lists=('shortIds', 'serverNames'))
        short_ids = reality.get('shortIds')
        server_names = reality.get('serverNames')
        if not isinstance(short_ids, list) or not short_ids:
            raise ValueError(f'{field}.realitySettings.shortIds 必须是非空列表')
        if not isinstance(server_names, list) or not server_names:
            raise ValueError(f'{field}.realitySettings.serverNames 必须是非空 DNS 域名列表')
        for index, value in enumerate(short_ids):
            reality_short_id(value, f'{field}.realitySettings.shortIds[{index}]')
        for index, value in enumerate(server_names):
            domain_name(value, f'{field}.realitySettings.serverNames[{index}]')
        # A client sends one accepted ID/SNI, not the server's whole list.
        opts['short-id'] = short_ids[0]
        out['servername'] = server_names[0]
        audit['derived'].append(f'reality shortIds: first accepted value of {len(short_ids)}')
        audit['derived'].append(f'reality serverNames: first accepted value of {len(server_names)}')
        out['reality-opts'] = opts
        copy_fields(reality, out, {'fingerprint': 'client-fingerprint'})
    out['_conversion-audit'] = audit
    return out


def hysteria_options(data: dict, field: str) -> dict:
    audit = {'converted': [], 'server-only': [], 'derived': []}
    audit_fields(data, {'listen', 'tls', 'auth', 'obfs'},
                 {'acme', 'masquerade', 'quic', 'bandwidth', 'ignoreClientBandwidth',
                  'disableUDP', 'udpIdleTimeout', 'resolver', 'acl', 'outbounds',
                  'trafficStats', 'speedTest'}, field, audit)
    auth = mapping(data.get('auth', {}), f'{field}.auth')
    audit_fields(auth, {'type', 'password'}, set(), f'{field}.auth', audit)
    if auth.get('type', 'password') != 'password':
        raise ValueError(f'{field}.auth 认证方式需由客户端 inventory 提供对应凭据')
    out = {'password': string(auth.get('password'), f'{field}.auth.password')}
    tls = mapping(data.get('tls', {}), f'{field}.tls')
    audit_fields(tls, {'sni'}, {'cert', 'key', 'sniGuard'}, f'{field}.tls', audit)
    validate_fields(tls, f'{field}.tls', strings=('sni',))
    copy_fields(tls, out, {'sni': 'sni'})
    if 'obfs' in data:
        obfs = mapping(data['obfs'], f'{field}.obfs')
        audit_fields(obfs, {'type', 'salamander'}, set(), f'{field}.obfs', audit)
        if obfs.get('type') != 'salamander':
            raise ValueError(f'{field}.obfs.type 暂不支持转换；请使用客户端 inventory')
        salamander = mapping(obfs.get('salamander', {}), f'{field}.obfs.salamander')
        audit_fields(salamander, {'password'}, set(), f'{field}.obfs.salamander', audit)
        out['obfs'] = 'salamander'
        out['obfs-password'] = string(salamander.get('password'), f'{field}.obfs.salamander.password')
    out['_conversion-audit'] = audit
    return out
