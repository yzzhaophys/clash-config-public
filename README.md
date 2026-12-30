# Clash Verge Rev / Stash 配置与节点生成

可复用的 Mihomo/Clash Verge Rev 配置模板，以及用于生成自建节点和代理链的脚本。

## 文件职责

| 文件 | 来源与作用 | 是否含凭据、是否提交 |
| --- | --- | --- |
| `home.yaml` | 当前唯一维护的 Mihomo/Clash Verge 配置；定义 DNS、规则集、策略组、节点筛选和分流，`proxies` 为空 | 公开配置，不含节点凭据，提交 |
| `clash-vps.generated.yaml` | `generate_raw_nodes.py` 输出的 `proxies` 片段，包含基础节点及按本次选择生成的代理链；供 Clash Verge 扩展配置使用 | 含凭据，忽略、不提交 |
| `nodes.yaml` | 同一节点生成器输出的纯基础节点 `proxies` 列表，不含代理链 | 含凭据，忽略、不提交 |
| `stash-nodes.generated.stoverride` | Stash override，含基础节点、选中的代理链和裁剪后的策略组 | 含凭据，忽略、不提交 |
| `trusted-nodes.yaml` | `manage_trusted_nodes.py` 管理的私有 trusted inventory；也是节点生成器的输入，不是客户端配置 | 含凭据，忽略、不提交 |

| 脚本或目录 | 职责 |
| --- | --- |
| `generate_raw_nodes.py` | 读取自建 VPS 和 trusted inventory，生成 Clash/Mihomo 节点及 Stash override，并按 `home.yaml` 校验筛选 |
| `manage_trusted_nodes.py` | 查看、预览或应用 trusted inventory 的导入、删除、恢复；只改清单，不自动重新生成客户端文件 |
| `node_io.py` | 脚本共用的严格 YAML 读取，拒绝显式重复键 |
| `node_conversion.py` | 服务端 Xray/Hysteria 参数到客户端节点字段的转换与审计辅助函数 |
| `tests/test_generate_raw_nodes.py`、`tests/test_manage_trusted_nodes.py` | 节点生成及 trusted inventory 管理回归测试 |
| `tests/test_node_parameter_safety.py`、`tests/test_trusted_launch.py` | 参数保留、文件安全、trusted 节点导入及输出测试 |
| `tests/test_proxy_group_policy.py` | `home.yaml` 策略组与筛选关系测试 |
| `.gitignore` | 阻止私有输入、含凭据生成文件和缓存进入 Git |
| `AGENTS.md` | 仓库协作、安全和交付约束 |

私有输入通常在仓库外：受管主机 ID 目录（兼容旧 `vps-*`）、Ansible `host_vars`，以及 trusted inventory。生成器负责
生成基础节点和可选代理链；`home.yaml` 是唯一维护的 Mihomo 配置，并通过节点名称标记筛选节点。

受管主机来源支持去掉 `vps-` 的 ID。旧目录可搭配新名 Ansible 公共声明，最终目录迁移后继续使用
同一读取流程；新旧 active 目录或公共声明同时存在时拒绝生成。目录排序和物理节点 ID 按去前缀
后的值确定，保留所有协议参数和节点能力；`debian/alpine-relay/landing` 仍只通过 trusted inventory
处理，不扫描为受管来源。`--hosts-dir`、输入路径冲突检查及交互来源提示使用同一发现规则。

## 配置生产流程

```text
manage_trusted_nodes.py → ~/.config/clash/trusted-nodes.yaml
                                    ↓
自建 VPS + trusted inventory → generate_raw_nodes.py
                              ├─ clash-vps.generated.yaml：基础节点与选中的代理链
                              ├─ nodes.yaml：纯基础节点
                              └─ stash-nodes.generated.stoverride：同一份节点与代理链及裁剪后的策略组
```

Clash Verge 使用 `home.yaml` 和节点生成器输出的 `proxies` 片段；生成器读取配置中的策略组
校验节点筛选；Stash 输出复用相同节点和代理链，并按实际节点和链裁剪策略组。脚本不会自动合并或重载客户端生效配置。

## 要求

- Python 3.10+
- PyYAML：`python3 -m pip install -r requirements.txt`
- 节点管理脚本使用 `fcntl` 文件锁，在 Linux、macOS 或 WSL 中运行。

## 快速使用

以下命令从仓库目录执行；两个节点脚本均可用 `./脚本名.py` 或 `python3 脚本名.py` 运行。
生成器无参数运行时进入交互模式：

```bash
./generate_raw_nodes.py
```

也可以显式指定私有输入：

```bash
./generate_raw_nodes.py \
  --hosts-dir /path/to/private/hosts \
  --trusted-nodes-file /path/to/private/trusted-nodes.yaml \
  --interactive
```

常用选项：

- `--plain`：只输出基础节点，不生成代理链。
- `--template` / `--merge`：输出 `proxies` 模板和代理链；两个选项当前同义，保留两个名称兼容既有调用。
- `--chains all|none`：非交互模式下生成或跳过代理链；指定该选项时默认使用模板格式。
- `--routes 'HK<-JP,US<-HK'`：只生成指定的“最终出口 <- 中转入口”方向，并默认使用模板格式；HomeIP 可写成 `US.HomeIP<-JP`，大小写不敏感。
- `--exclude-node REGEX`：按节点名称排除基础节点，相关代理链也会被排除。
- `--mihomo-config PATH`：指定节点筛选校验及 Stash 策略组生成所用的 Mihomo 配置，默认 `home.yaml`。
- `--raw-output PATH`：额外输出仅含基础节点的 YAML。
- `--stash-output PATH` / `--no-stash`：指定 Stash override 路径，或关闭该输出；默认在主输出同目录生成 `stash-nodes.generated.stoverride`。

### 本地文件清理

`__pycache__/` 和 `tests/__pycache__/` 是可重新生成的 Python 缓存，可以清理。
`clash-vps.generated.yaml`、`nodes.yaml`、`*.stoverride`、`trusted-nodes.yaml`
以及历史客户端配置和设备导出文件
属于被 Git 忽略的私有输入或导出产物；不要把它们当作
垃圾删除，也不要提交。

默认目录和环境变量：

- 自建节点：`~/.config/infra/hosts`，可用 `CLASH_HOSTS_DIR` 覆盖。
- 可信节点文件：可用 `CLASH_TRUSTED_NODES_FILE` 或 `--trusted-nodes-file` 指定；默认 `~/.config/clash/trusted-nodes.yaml`。
- Ansible 角色配置：相邻 `infra/ansible/host_vars`，可用
  `CLASH_ANSIBLE_HOST_VARS_DIR` 或 `--ansible-host-vars-dir` 覆盖。

只有包含有效 `host.env` 的受管主机目录（兼容旧 `vps-*`）会被读取。Ansible `host_vars` 中的
`vps_clash_*` 值优先于 `host.env`；后者只是兼容旧配置。NAT 或非标准主机可用
`<主机 ID>/secrets/client/clash-nodes.yaml` 声明面向客户端的地址和端口，该文件存在时
作为该主机唯一来源（即使其中 `proxies: []` 也不会回退到服务端配置）。
`VPS_CLASH_ORDER` 可用于稳定多个主机的排序和节点编号，必须是整数。

## 两种节点来源

| 来源 | 私有输入 | 导入时机 | 命名与标记 | 默认链路能力 |
| --- | --- | --- | --- | --- |
| 自建 VPS | `<主机 ID>/host.env` 及 Xray/Hysteria 配置；NAT 主机可用 `<主机 ID>/secrets/client/clash-nodes.yaml` | 每次运行自动导入 | `VPS-[US.Core]-...`、`VPS-[US.Exit]-...` 或 `VPS-[US.HomeIP]-...` | 直出和 Chain 落地默认开启；HK、JP、SG 的普通节点默认可 Relay，可由 `host_vars` 覆盖 |
| Trusted（未纳入主机管理的自建/客户端节点） | `trusted-nodes.yaml` (`nodes` 格式) | 每次运行自动导入 | `VPS-[US.Core|Exit|HomeIP]-...`；交互时显示来源文件 | 按 `exit-type` 和 `allow-*` 字段决定，默认仅允许直出 |

节点编号按地区和物理节点顺序分配：自建 VPS 按 `VPS_CLASH_ORDER`、主机 ID 排序，Trusted
按 inventory 顺序追加。同一物理节点的不同协议共用编号；同一协议有多个节点时按源顺序
分配连续编号，并为该物理节点预留足够编号，避免与后续节点冲突。物理节点身份分别由 VPS
目录名、Trusted 的稳定 `id` 确定，用于防止同一物理节点自连。

## 节点与代理链规则

### 能力开关

自建节点在 Ansible `host_vars/<hostname>.yml` 中配置；`vps_clash_region` 使用实际两位
地区代码，不要填写 `EUR` 等虚拟分组：

```yaml
vps_clash_region: jp
vps_clash_exit_type: general       # general 或 homeip
vps_clash_allow_relay: true        # 能否作为代理链第一跳/中转
vps_clash_allow_direct_exit: true  # 能否作为单节点最终出口
vps_clash_allow_chain_exit: true   # 能否作为代理链最终落地节点
vps_clash_relay_protocol: vless
vps_clash_chain_exit_protocol: vless
```

`vps_clash_chain_exit_protocol` 可用逗号同时声明多个实际入站协议：`vless`、
`hysteria2`、`ss`。例如 US 同时提供 HY2 与 SS2022 时写为 `hysteria2,ss`；
生成器分别选用对应协议的节点作为链出口。受管 Xray 的 Shadowsocks 入站会导出为 SS 节点，
SS2022 密钥和 UDP 参数按实际入站保留。

`host_vars` 和 trusted inventory 都不再配置 ShowIP、Download 能力；生成器不再读取
这两个字段，也不会为节点或代理链生成 `[ShowIP=true]` / `[Download=true]` 标记。

这些能力相互独立：

- `allow_direct_exit: false`：节点名增加 `[Direct=false]`，不会进入 `DirectExit` 组，
  但不影响它参与代理链。
- `allow_relay: true`：节点可以作为第一跳/中转节点。
- `allow_chain_exit: true`：节点可以作为第二跳/最终出口。

默认值：自建节点的 `allow_direct_exit` 和 `allow_chain_exit` 为 `true`。未提供
`VPS_CLASH_ALLOW_RELAY` 时，HK、JP、SG 的 `general` 节点默认开启中转，其他节点默认关闭；
显式设置 `VPS_CLASH_ALLOW_RELAY` 后，该参数对 `general` 和 `homeip` 都独立生效。

`exit_type` 决定自建 VPS 和 Trusted 节点的角色：

- `homeip` → `HomeIP`；它可以依据 `allow_relay` 同时作为中转；
- `general` 且 `allow_relay: true` → `Core`；
- `general` 且 `allow_relay: false` → `Exit`。

因此，`Core` 不等于只能中转；只要 `allow_direct_exit: true`，它也可以单节点直出。

这里的“直出/直连”是指“客户端只经过一个代理节点并由它作为最终出口”，不是
Clash 的 `DIRECT`（完全不经过代理）。

### 代理链生成

代理链的路径是：

```text
客户端 → Relay/中转节点 → Chain Exit/最终落地节点
```

只有同时满足以下条件才会生成：

- 最终落地节点允许 `allow_chain_exit`；
- 中转节点允许 `allow_relay`；
- 节点实际协议与相应的 relay/chain-exit 协议一致；自建节点的链路协议默认是 VLESS，
  可信节点未显式配置时默认使用其 `proxy.type`；
- 两个节点不能来自同一个物理节点；
- 普通 Core/Exit 和 HomeIP 都允许使用不同物理节点生成同地区代理链。

`allow_direct_exit` 不参与代理链资格判断。因此带 `[Direct=false]` 的节点仍可能是
代理链的中转节点或最终落地节点。

### 可信节点

可信节点必须放在私有 `trusted-nodes.yaml` 的 `nodes` 列表中。每个节点都需要
显式指定稳定 `id`、实际两位国家代码和 `proxy`；`exit-type` 和能力由文件中的
字段控制，默认只允许单节点直出。Trusted 是未纳入主机管理的自建/客户端节点，
生成名称与自建 VPS 保持一致，
使用 `VPS-[地区.角色]-协议-编号-(地区节点)` 格式，
并在交互选择时显示“来源文件: trusted-nodes.yaml”。脚本不再接受顶层
`proxies:`。

```yaml
nodes:
  - id: provider-us-01
    name: Provider US NAT 01
    region: US
    exit-type: general       # general 或 homeip
    allow-relay: false
    allow-chain-exit: false
    allow-direct-exit: true
    proxy:
      type: vless
      server: example.com
      port: 443
      uuid: replace-with-private-uuid
```

需要让 Trusted 节点参与 Relay 或 Chain 时，在同一个 `nodes` 条目中将
`allow-relay` 或 `allow-chain-exit` 设为 `true`，并让对应的协议字段与
`proxy.type` 一致：

```yaml
nodes:
  - id: provider-jp-01
    name: Provider JP Relay 01
    region: JP
    allow-relay: true
    allow-chain-exit: true
    allow-direct-exit: true
    proxy:
      type: vless
      server: example.com
      port: 443
      uuid: replace-with-private-uuid
      encryption: none
      tls: true
      network: ws
      servername: example.com
```

如果 Trusted 只作为代理链的最终落地节点，不作为中转或单节点直出，可使用：

```yaml
exit-type: general
allow-relay: false
allow-chain-exit: true
allow-direct-exit: false
```

可信节点的 `allow-relay` 和 `allow-chain-exit` 默认是 `false`，
`allow-direct-exit` 默认是 `true`。`exit-type` 可设为 `general`
或 `homeip`；`allow-relay` 独立控制是否可作为中转，HomeIP 也可设置为 `true`。必须填写稳定的 `id`
和实际两位国家代码，且不能包含已有 `dialer-proxy` 链。稳定的 `id` 也用于禁止同一
物理节点自连。

多台 NAT 节点应合并到同一个 `trusted-nodes.yaml`，不要直接覆盖已有文件。使用仓库内的
`manage_trusted_nodes.py` 先预览、再按 `id + proxy.type` 应用：同一物理节点可以分别登记
VLESS、Hysteria2、SOCKS5 和 Shadowsocks（ss）；新组合会追加，已有组合原位更新，其他节点保留。应用时会创建 0600
时间戳备份并进行锁定和原子替换。判断节点是否变化时递归比较值及类型，
嵌套参数的 `false` → `0` 或整数 → 浮点数也算更新。
`.gitignore` 同时保护 YAML inventory 的 `.bak-*` 备份、锁和临时文件（含自定义 YAML 目标）。
自定义无扩展名目标或其他私有文件仍应放在仓库外，或单独添加忽略规则。
目标文件和包含凭据的临时源文件都必须禁止 group/other 访问；
源文件与目标文件不能指向同一个文件，包括硬链接别名。
SS2022 trusted 节点使用 `proxy.type: ss`，保留 `cipher`、`password` 和显式 `udp`。
AES-128/256-GCM 分别校验 16/32 字节规范 Base64 密钥；2022 ChaCha20 使用 32 字节。
不接受普通口令代替 SS2022 密钥。Mihomo/Stash 输出保留完整方法名及 UDP 字段，
客户端须支持该方法；配置生成不代表真实网络或整条代理链已验收。
自建 Xray Shadowsocks 仅自动转换原生 TCP/raw、无额外流 TLS 的节点；未声明
`settings.network` 时按服务端默认 TCP 推导 `udp: false`，依据记入 `--audit`。
`level`、`ivCheck` 和 `sockopt` 记录为仅服务端字段。其他传输、安全设置或未知字段会报错，
须通过客户端 inventory 提供完整参数，不能静默丢弃。
导入仍先预览再加 `--apply`，删除可用 `remove --id <id> --protocol ss` 先预览再确认；
失败保持原 inventory，恢复按下方已有备份流程，不自动重载客户端。

日常维护运行：

```bash
./manage_trusted_nodes.py
```

菜单顶部显示实际管理的 inventory 路径。`--target` 可省略：优先使用
`CLASH_TRUSTED_NODES_FILE`；显式 `--target` 优先。两个脚本使用相同的默认路径：
inventory 为 `~/.config/clash/trusted-nodes.yaml`，与自建 VPS 目录无关。
管理器默认固定扫描 `~/.config/clash/`，不随 `--target` 或
`CLASH_TRUSTED_NODES_FILE` 改变；可用 `--import-dir` 或
`CLASH_TRUSTED_IMPORT_DIR` 覆盖。需要其他 inventory 位置时显式指定可信节点文件。

| 选项 | 操作 |
| --- | --- |
| `1` 查看节点 | 显示编号、稳定 ID、地区、协议和能力，不显示地址或凭据 |
| `2` 删除节点 | 按编号选择；同 ID 有多个协议时，选择所选协议或全部协议 |
| `3` 导入节点 | 按编号选源 YAML，也可直接输入路径；预览新增、更新节点及变化字段 |
| `4` 恢复备份 | 按编号选择备份，预览新增、删除和更新，再完整恢复文档 |
| `0` 退出 | 退出菜单；各操作也可回车取消 |

写入前输入 `y` 确认。新增、更新通过完整的 `nodes:` YAML 导入，文件名不限，例如
`landing-jp-node.yaml`。相同 ID + 协议会用源条目完整替换，源文件中没有提到的节点保留；
不能选择目标文件自身，也不接受普通订阅的 `proxies:` 格式。

选项 `3` 只扫描当前导入目录第一层的 `.yaml`、`.yml` 文件，不递归扫描。
当前目标 inventory 本身及其硬链接别名、符号链接不会列为候选；目录为空时仍可输入源路径。
导入会检查源文件权限，节点 YAML 应设置为 `0600`。
预览只显示 ID、协议和变化字段名（如 `proxy.password`、`proxy.ws-opts`），
不显示字段值或嵌套字典键。导入使用私有临时快照，退出后自动清理。

选项 `4` 列出目标同目录的 `文件名.bak-*` 备份及修改时间（UTC）。
恢复前会另存当前 inventory；目标不存在时直接恢复。备份必须通过权限、严格 YAML
和节点校验，原备份不会修改。删除、导入和恢复在确认及写入期间持有目标锁。
操作只修改 inventory，不会自动生成节点或重新加载客户端。

已有节点按 `id + proxy.type` 更新时保留位置；删除后重新导入会追加到末尾，
可能改变同地区节点编号；同一物理节点的协议编号会一起调整。通过 Route / Line 等组使用时，重新生成会同步
更新组成员和代理链引用，筛选归属不受编号变化影响；具体节点的已保存选择或
自动组候选顺序可能变化。稳定 `id` 是 inventory 身份，生成名称不是持久身份。

```bash
# 指定其他主清单，或指定存放待导入文件的目录
./manage_trusted_nodes.py --target /path/to/trusted-nodes.yaml
./manage_trusted_nodes.py --import-dir /path/to/private/landing-nodes

# 命令行模式：list 只读，merge/remove 默认预览，追加 --apply 才写入
./manage_trusted_nodes.py list
chmod 600 /path/to/landing-jp-node.yaml
./manage_trusted_nodes.py merge --source /path/to/landing-jp-node.yaml
./manage_trusted_nodes.py merge --source /path/to/landing-jp-node.yaml --apply
./manage_trusted_nodes.py remove --id provider-us-01
./manage_trusted_nodes.py remove --id provider-us-01 --apply
```

命令行 `remove` 省略 `--protocol` 会删除该 ID 的全部协议；
指定 `--protocol vless|hysteria2|socks5|ss` 时只删除一个协议。
所有命令均可用 `--target` 指定主清单。

应用导入、删除或恢复后，使用所需选项重新运行生成器，校验候选配置后再加载客户端；
要重写三份输出，请显式提供输出路径；带参数的交互调用不会自动补充 `--raw-output`：

```bash
./generate_raw_nodes.py \
  --trusted-nodes-file ~/.config/clash/trusted-nodes.yaml \
  --output clash-vps.generated.yaml \
  --raw-output nodes.yaml \
  --interactive
```

退役后先在 `trusted-nodes.yaml` 中确认稳定 `id` 已删除。稳定 `id` 不会导出到
`nodes.yaml`、`clash-vps.generated.yaml` 或 Stash override，不能靠搜索它检查生成产物。
应在私有环境中使用退役前记录的协议、连接地址、端口及凭据组合核对三份重新生成的输出，
同时检查基础节点和代理链；不要仅凭可能重新编号的名称或共享地址判定。
若其他事实源仍提供同一节点，需同步退役。另行确认客户端实际加载了新配置，
检查完备份后再按控制端保留策略处置临时源文件和过期备份；核对过程不得输出凭据。

SOCKS5 使用 `proxy.type: socks5`，必须配置 `username` 和 `password`，默认只作为直出节点；
它会进入 Clash/Mihomo 和 Stash 输出，保留已有 TLS、SNI、证书校验和 UDP 参数。

### 自建 VPS 的 DNS 和 SSH

`home.yaml` 在 `fake-ip-filter` 中为 `aitacoo.com`、`yzznode.com` 及其子域名保留真实 IP。
首条分流规则优先直连 `yzznode.com` 及其子域名的目标端口 22，其他端口继续按后续规则匹配。
该规则依赖 Mihomo 识别域名。直接使用 IP 或缺少 DNS 映射时，不能保证命中。

### IPv6 分流

在拦截、内网和连通性检测规则之后，`home.yaml` 对所有应用发往 `R-cn-ipv6` 所含地址的连接
优先直连，拒绝其余 IPv6 目标。该规则集由 `mihomo-rules` 从同次构建的 `geoip-cn` 提取 IPv6 网段。
IPv4 继续按后续规则分流。两条规则均使用 `no-resolve`，
不会为匹配目标 IP 额外发起 DNS 查询。`dns.ipv6` 保持关闭。

### 远程规则集

`home.yaml` 从 [yzzhaophys/mihomo-rules](https://github.com/yzzhaophys/mihomo-rules) 的
`meta/geo/` 读取 210 个 MRS 规则集，另外 71 个继续直接引用
[MetaCubeX/meta-rules-dat](https://github.com/MetaCubeX/meta-rules-dat)。秋风广告规则（AWAvenue）使用自建仓库的 `awavenue.mrs`，命中 `R-ads` 时执行 `REJECT-DROP`。
国内 HTTPDNS 请求命中 `R-httpdns-cn` 时执行 `REJECT`。

规则仓库的 [build 工作流](https://github.com/yzzhaophys/mihomo-rules/actions/workflows/build.yml)
计划每天北京时间 07:30 拉取上游数据并编译，成功后覆盖 `meta` 分支。
这一步不会同步原作者对规则源码或脚本的修改。合并上游源码前应审核差异，
构建后检查规则文件，再更新客户端。客户端按 86400 秒的间隔检查规则更新。

[规则检查](https://github.com/yzzhaophys/clash-config-public/actions/workflows/validate-rules.yml)
计划每天北京时间 09:30 运行，推送到 main 修改 home.yaml 时也会运行，可手动触发。
检查从公开模板读取当前清单，验证规则引用、策略组、远端文件哈希和 Mihomo 解码。
非暂停状态下超过 48 小时未发布会报错。失败请查看 Actions 日志并检查
[规则仓库](https://github.com/yzzhaophys/mihomo-rules/actions)，通知取决于 GitHub 账号设置。
本地验证需已登录的 gh、仓库根目录的 ./mihomo 和 Python 依赖，运行
`python3 -m scripts.validate_rules`。不需要私有节点。

Actions 的 `cleanup` 每周日北京时间 08:00 按最后更新时间清理已结束的运行记录。
成功保留 14 天，取消保留 7 天，失败、超时、启动失败和全部回滚工作流记录保留 90 天。
其他状态跳过。手动运行默认仅预览，取消勾选 `dry_run` 才会删除。此操作不清理 Release。

### 策略组图标

策略组名称使用纯英文。业务组、Route 和 Line 的 `icon` 引用本仓库
[icons/](icons/) 下的 PNG，Chain 和 DirectExit 不设置图标。Stash override 保留所选组的图标地址。
客户端通过 GitHub Raw 读取 `main` 上的文件，首次加载需要网络。分叉仓库时如需自行托管，
请同步修改 `home.yaml` 和图标测试中的地址前缀。图标来源及许可见 [图标说明](icons/README.md)。

从带图标前缀的旧版迁移时，请重新生成 Stash override，检查自定义规则中的旧组名，
并在客户端确认已保存的选择。改名可能使旧选择失效。

### 策略组筛选与故障切换

`home.yaml` 是唯一维护的 Mihomo 配置，生成器会读取它的 `proxy-groups`，
校验节点名称与实际筛选表达式；Stash 输出沿用这些筛选条件。

- `DirectExit-[地区]` 匹配对应地区的 Core / Exit；US、JP、SG、HK 另有
  `DirectExit-[地区.HomeIP]` 组。两类组都排除代理链和 `[Direct=false]` 节点。
- `Chain-[地区]` 匹配以该地区为最终出口的 `PrxChain`；US、JP、SG、HK 的 HomeIP 链使用独立的
  `Chain-[地区.HomeIP]` 组。其他地区当前没有 HomeIP 专用策略组。
- 各地区 Line 都使用 `fallback`，按顺序选择第一个可用成员。普通 Line 优先使用 DirectExit，
  失效时回退到 Chain。HomeIP Line 优先使用同地区 HomeIP Chain，失效时回退到 HomeIP DirectExit。
- US、JP、SG、HK 提供 HomeIP Preferred Route：先走同地区 HomeIP Line，失效时回退普通 Line。
  大区 Route 使用手动 `select`，分别列出 EastAsia（JP/HK/KR/TW）、SoutheastAsia（MY/ID/IN/SG）、
  WestAsia（AE）、Americas（US）、Oceania（AU）和 Europe（UK/DE/NL/FR）的普通 Line；
  Americas 不额外引用 HomeIP Line 或 `Route-[Final]`。该组的成员以 `home.yaml` 为准。

国外默认 DNS（`8.8.8.8`）和远程规则集更新均跟随 `Final`。
默认选择 `Route-[Final]`，按 HK → MY → JP → IN 自动切换。
手动选择 `REJECT` 会同时阻断这两类请求。

当前配置不含 ShowIP 或 Download 节点池。

Chain 和 DirectExit 节点池使用 `fallback`，默认按候选顺序选择第一个健康节点。
要优先使用 HY2，请将 HY2 节点和以 HY2 为中转的代理链分别排在对应的 VLESS 候选之前。
重新生成或导入后，检查客户端实际显示的成员顺序。优先级较高的候选恢复健康后可自动回切。

所有 `fallback` 组均使用 `https://www.gstatic.com/generate_204` 进行健康检查，
并设置 `expected-status: 204`，要求响应状态码为 204。
所有自动组均设置 `lazy: true` 和 `max-failed-times: 2`。

| 组层级 | 策略 | 当前检查参数 |
| --- | --- | --- |
| 普通 Chain 节点池 | `fallback` | 120 秒、3000 毫秒超时 |
| 普通 DirectExit 节点池 | `fallback` | 180 秒、3000 毫秒超时 |
| HomeIP Chain 节点池 | `fallback` | 60 秒、3000 毫秒超时 |
| HomeIP DirectExit 节点池 | `fallback` | 120 秒、3000 毫秒超时 |
| 普通地区 Line 和 `Route-[Final]` | `fallback` | 60 秒、3000 毫秒超时 |
| HomeIP Line 和 HomeIP Preferred Route | `fallback` | 30 秒、3000 毫秒超时 |
| 大区 Route | `select` | 手动选择地区线路，不执行周期健康检查 |
| 业务入口 | `select` | 保留手动选择，不执行周期健康检查 |

健康检查只反映探测地址的结果，不能证明目标站点、UDP 或大流量传输正常，也不能代替真实网络测试。
空节点池的 `empty-fallback: REJECT` 与“所有节点测速失败”是不同情况；没有实际候选节点时，
策略组没有可用备份。生成器不会为缺失地区创建占位节点。

更新后应先校验候选配置，再导入客户端；分别检查自动组成员、地区线路的链路顺序、Route 回退路径，
并在隔离环境实测节点或链路失效后的切换。配置加载成功不代表实际连通和灾备切换通过。

## 输出文件

默认交互运行会生成：

- `clash-vps.generated.yaml`：Clash Verge Rev YAML 扩展配置，包含基础节点和选中的代理链；
- `nodes.yaml`：选中的基础节点，不含代理链；
- `stash-nodes.generated.stoverride`：仅含 `name: stash-nodes.generated`、`category: System`、`proxies` 和 `proxy-groups: #!replace`；节点及代理链与 Clash Verge 模板输出一致，不包含分流规则或规则源；

显式 `--plain` 时主输出默认为 `nodes.yaml`；`--template`、`--merge`、`--chains` 或
`--routes` 时主输出默认为 `clash-vps.generated.yaml`。Stash 输出默认与主输出同目录；
可用 `--stash-output` 改路径或 `--no-stash` 关闭。所有输出路径不能相同。
Stash 与 Clash Verge 复用同一份基础节点和选中的代理链，按照 `--mihomo-config`（默认 `home.yaml`）递归移除空策略组及其引用。为保留格式，每个策略组需沿用模板的单行 `- { ... }` 写法。
`nodes.stoverride` 可作为本地格式参考；生成器不会自动覆盖它。
需要广告拦截时，可另建一个自定义
`.stoverride` 并与生成文件一起启用：

```yaml
name: AWAvenue-Ads-Rule
desc: AWAvenue-Ads-Rule
category: AWAvenue-Ads-Rule
version: "1.0.0"

rule-providers:
  AWAvenue-Ads-Rule:
    behavior: domain
    format: mrs
    interval: 86400
    url: https://raw.githubusercontent.com/TG-Twilight/AWAvenue-Ads-Rule/main/Filters/AWAvenue-Ads-Rule-Clash.mrs

rules:
  - RULE-SET,AWAvenue-Ads-Rule,REJECT
```

Stash 支持 `domain` 行为的 MRS 规则集。覆写中的 `rules` 默认放在现有规则前面；远程规则集按 `url` 配置即可。
交互模式可以排除基础节点、选择 SS 节点是否允许作为单节点代理出口、选择代理链方向
或逐条选择代理链，最后可以分别调整基础节点和生成代理链的顺序；被排除节点的相关代理链不会生成。
所有生成模式默认只调整同一地区内 H2 与 VLESS 的位置，让 H2 排在 VLESS 前；其他节点位置不变。
交互中可手动覆盖基础节点的默认顺序，并独立调整代理链顺序。每次按当前列表编号输入完整顺序
（如基础节点 `3,1,2`、代理链 `2,1`）；直接回车保持该列表当前顺序，重复、遗漏或越界编号
会要求重新输入。排序只调整生成文件中的排列，不修改节点名称、编号或代理链引用。
默认允许 SS 节点直出，但仍遵守各节点自身的 `allow_direct_exit` 能力；选择禁止时，本次剩余
SS 节点会标记为 `[Direct=false]`，不会进入 `DirectExit` 组，但仍可参与代理链。
该 SS 选项只影响交互生成。
日常更新时修改自建输入或 trusted inventory 后重新运行生成器，再由用户导入客户端。
修改规则或业务组时维护 `home.yaml`；手工编辑生成文件不会回写上游，下一次生成会覆盖这些编辑。

模板模式会在写入私有输出前读取 `home.yaml`，检查策略组引用没有断链，并用实际生成的
节点名和代理链名匹配 `DirectExit`、`Chain` 筛选表达式。
筛选不一致时会在替换任何输出前失败；启用 Stash 输出时 `--plain` 也会检查基础节点名与筛选表达式。

这些文件包含真实凭据，已加入 `.gitignore`。

### 参数保留与转换限制

- 客户端 Clash inventory 的节点参数按原结构保留，包括未知扩展字段、嵌套字段、
  `false`、`0` 和空值；内部能力及审计字段不写入节点配置。
- 从服务端配置转换时，只转换明确支持的客户端参数。缺失的可选参数不补造；
  缺少必要地址、端口或凭据会报错。VLESS 入站的 `settings.clients` 必须是非空列表，
  缺失、空值或非法类型会中止生成，即使还有其他有效节点也不会输出缺节点的配置。
  有值但无法可靠转换的字段也会报错，
  此时请在客户端 inventory 中提供完整 Clash 节点，不要删除参数来绕过检查。
- Ansible `host_vars` 标记为 `vps_profile: standard_vps` 的主机，从
  `secrets/xray-inbounds.json` 转换 VLESS 时，若显式使用 TCP（含 raw 别名）、
  TLS、`decryption: none` 且所选客户端的 `flow` 缺失或为空字符串，则推导
  `udp: true` 并记录到 `--audit`，不添加 `packet-encoding`。依据是该部署方式在
  Xray 26.11.9 上的隔离测试。生成器不探测线上版本或 UDP 出网能力。
  缺少该标记、旧版 Xray 路径及客户端 inventory 均不应用这项推导。
- Shadowrocket 原始节点 JSON 不属于这里的 Clash inventory；不能只套一层 `nodes`。
  转换 VLESS 时必须核对原导出的 `password` 认证值与节点记录 `uuid`，不能按同名字段猜测。
  转换前保留私密原件；结构和内核加载通过后仍需真实代理链请求验收。
- Xray 支持 TCP、WS、gRPC、H2 的显式参数映射；WS 保留 path、Host、headers
  和 early-data。REALITY 必须提供有效客户端公钥、非空 short-id 与 DNS servername；IP 地址
  不能作为 SNI，缺字段或格式无效时停止生成，不会把服务端私钥写入输出。
  每个 inbound 继续选择第一个客户端账号；多个允许的 REALITY SNI / short-id
  选择第一项，所有候选 SNI 都必须是域名。这些选择都会记录在审计中。
- Hysteria2 保留 Salamander 混淆类型与密码。连接地址来自 `VPS_HOST`，与 TLS SNI
  分开处理；未显式提供 SNI 时，可从已有证书的 `live/<域名>/` 路径推导 SNI，
  该推导会记入审计。用户名、密码的首尾空格原样保留，换行和非法类型会被拒绝。
- 添加 `--audit` 可查看转换、仅服务端使用和推导的字段记录，不输出凭据值。
  审计字段不会进入生成的 Clash 配置。
- 生成器通过 `--trusted-nodes-file` 或 `CLASH_TRUSTED_NODES_FILE` 显式指定文件时，
  该文件必须存在；路径错误会在生成前停止，
  避免把缺失的 trusted 节点误当作空列表而覆盖现有输出。
- VLESS 的 `servername` / `sni`（含 TLS 与 Reality）必须是 DNS 域名，不能填写 IP。
  Reality 客户端必须同时提供有效 `public-key`、非空 `short-id` 和 `servername`；
  生成器拒绝输出缺字段的 Reality 节点。

生成器不会为缺失地区创建占位节点，地区策略组只会匹配实际生成的节点。

## 编辑和安全

`[Direct=false]` 等标记是生成器根据源配置自动写入的，不是 Clash 节点编辑界面的
标准字段。自建 VPS 的地区和分流能力应修改 `host_vars`；Trusted 的 relay、chain-exit
和 direct-exit 能力应修改 `trusted-nodes.yaml` 后重新生成，不要只在客户端手动改节点名称。

不要提交 `vps-*`、`host.env`、私钥、Xray/Hysteria 配置、`nodes.yaml`、
`*.stoverride` 或 `clash-vps.generated.yaml`。凭据一旦泄露，应立即轮换。

`home.yaml` 的策略组格式需要保持现有的对齐风格；编辑代理组时不要重写 `dns`、
`rules` 或 `rule-providers`。

两个脚本通过 `node_io.py` 统一读取 YAML：显式重复键会报错，合法的锚点和
`<<` 合并覆盖仍可使用。生成器的输出不能与已识别的输入文件重合，也会检查符号链接
及硬链接别名。替换前拒绝目录等非普通文件目标、非目录父路径，以及互为父子路径的输出。
所有请求的输出先在私有临时目录完成渲染、YAML 校验，再逐文件原子替换；
转换失败不覆盖旧输出，但多个文件最终写入时发生磁盘错误不具有跨文件事务保证。
服务端参数映射集中在 `node_conversion.py`；移动两个脚本时需同时带上这两个辅助模块。
服务端转换对已映射的字符串、字符串列表、布尔及非负整数参数检查类型，显式空值
不会被当成缺失值补默认；合法的空字符串、空列表、`false` 和 `0` 原样保留。
VLESS UUID 与密码一样保留首尾空格，不通过裁剪来修正输入；实际可用性仍需内核及连通性验证。
普通输出与模板输出均保留嵌套扩展字段的浮点类型，包括科学计数法和非有限值；
保留 YAML 值不代表客户端支持该扩展字段或数值。
日期、带时区时间、二进制和集合等安全 YAML 类型也在普通、模板及 Stash 输出中保留；
无法表达的 Python 类型明确报错，不转成字符串。

## DNS 与迁移条件

`home.yaml` 是当前唯一维护的完整 Mihomo / Clash Verge Rev 配置，包含 DNS、规则集、
策略组和分流规则；节点生成器不导入 DNS 或规则设置，也不会自动合并或重载生效配置。
迁移到新设备时按这份配置检查 TUN、DNS、代理提供者和规则集的可达性，再按客户端流程
加入节点生成器输出。节点池依靠地区、角色和 `[Direct=false]` 等名称标记筛选；普通订阅的
原始节点名未必能匹配。首次启动还需下载配置引用的规则集及 GeoIP / GeoSite 数据。

DNS 上游、解析策略和规则集映射以 `home.yaml` 当前内容为准；迁移到跨境、受限网络
或 IPv6-only 环境时，应在目标设备验证各解析上游、TUN 路由和系统 DNS。不要沿用旧配置的
服务器地址或解析行为假设。加载配置成功不代表 DNS 分流或真实网络连通已通过测试。

配置可以部署到 Windows 上的 Mihomo 客户端；节点管理脚本依赖 `fcntl`，需在 Linux、macOS
或 WSL 中运行。迁移时应带齐共享 Python 模块并安装 PyYAML。

当前 `home.yaml` 的 `rule-providers` 直接引用上游 URL。

## 维护与验证

GitHub Actions 的 `Tests` 工作流在推送、Pull Request 和手动触发时，使用 Python
3.10、3.12、3.14 执行单元测试、编译和提交差异检查；不需要私有输入或凭据。

配置和脚本的行为以本 README 和测试为准。修改配置、节点生成或管理流程后运行：

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile generate_raw_nodes.py manage_trusted_nodes.py node_io.py node_conversion.py
git diff --check
```

具备私有输入和 Mihomo 时，在自动清理的私有临时目录生成候选配置，使用已安装内核的
`-t` 校验；测试配置、缓存与生产目录隔离。单元测试验证代码行为，内核校验验证配置可加载；
两者均不能代替真实连通、DNS 分流或故障切换测试。
Mihomo 对 DNS policy 引用的 `classical` 规则集会提示只匹配其中的域名规则，
加载成功不代表这些规则集的 IP 条目也参与 DNS 匹配。
