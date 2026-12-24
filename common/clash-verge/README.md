# Clash Verge Rev 全局扩展规则（RustDesk / Tailscale）

执行 `cargo make deploy` 时，Dotter 的部署后钩子读取 [rustdesk.yaml](rustdesk.yaml)
和 [tailscale.yaml](tailscale.yaml)，将缺少的直连规则、DNS `fake-ip-filter` 和 TUN
`route-exclude-address` 写入 Clash Verge Rev 全局扩展脚本 `profiles/Script.js`。
所有执行 Dotter 部署的入口都会生效，`--dry-run` 不写入也不激活。

## RustDesk 直连

- 注册服务器 `rs-ny.rustdesk.com` 保持直连。
- `rustdesk.com` 及其子域名的 TCP 目标端口 `21117` 直连，覆盖不同的中继节点。
  这条规则不改变其他端口、UDP 或其他域名的分流。

## Tailscale 直连与 TUN / Fake-IP 排除

- 按进程直连（`tailscaled.exe`、`tailscale-ipn.exe`、`tailscale.exe` 以及 macOS/Linux
  对应的 `tailscaled`、`Tailscale`、`IPNExtension`、`tailscale`），避免控制面心跳、STUN
  打洞和 DERP 中继落入自动测速代理组并在切换节点时断连；同时不影响浏览器走代理访问
  `login.tailscale.com` 管理台。
- 虚拟网段 `100.64.0.0/10` 与 `fd7a:115c:a1e0::/48` 在规则开头直连（`no-resolve`）并加入
  `tun.route-exclude-address`（同步写入 `Script.js` 与 `config.yaml`），避免 Clash TUN 路由
  覆盖 Tailscale 虚拟网卡和 MagicDNS（`100.100.100.100`）。
  若 Clash Verge 正在运行且已在内存中缓存 `config.yaml`，重启一次 Clash Verge 即可让新的
  TUN 路由排除项写入 `clash-verge.yaml`。
- `+.tailscale.com`、`+.tailscale.io`、`+.ts.net` 加入 `dns.fake-ip-filter`，防止 Clash
  重载重置 Fake-IP 映射后导致 Tailscale 处于“假连接”。

## 自动重新激活与排查

首次使用请先启动 Clash Verge Rev 生成配置，再部署。Windows 上，如果生成的
`clash-verge.yaml` 缺失、早于全局脚本，或未包含上述规则与排除项，部署会通过
Windows UI Automation 调用「订阅 → 重新激活订阅」，再检查生成的配置。
这可能使现有连接短暂重连，不会下载新订阅。配置已生效时重复部署会跳过激活。

自动激活支持简体中文、繁体中文和英文界面。请保持 Clash Verge 主窗口可用（可以最小化）。
如果找不到窗口或无法确认激活，部署会提示手动重新激活并继续。macOS 和 Linux 也会
提示手动激活。未初始化 Clash Verge 时跳过此步骤。

脚本格式无法识别时，部署会保留原文件。此时可将 [rustdesk.yaml](rustdesk.yaml) 与
[tailscale.yaml](tailscale.yaml) 中的规则与排除项手动并入 `Script.js`。

RustDesk 首页显示 `Ready` 表示注册成功。使用中继时，在 Clash Verge 的连接面板中
确认实际中继节点（例如 `ovh-west2.rustdesk.com:21117`）也走 `DIRECT`。

Tailscale 侧可在重新激活订阅并重启 Tailscale 服务后，执行 `tailscale netcheck` 和
`tailscale ping <peer-ip>` 确认不再落入代理或 Fake-IP。

## RustDesk UDP 设置

Dotter 部署和安装器恢复 RustDesk 时会独立检查 `RustDesk2.toml` 的 `[options]`。
即使没有 Clash Verge，也会通过已安装的 RustDesk 执行 `--option disable-udp Y`。
未安装客户端或已经禁用 UDP 时跳过。首次修改可能需要系统管理员认证。

若出现未确认设置的警告，请启动 RustDesk 服务后在交互式终端重新运行
`cargo make deploy`。此步骤不会直接改写客户端配置，也不会修改系统防火墙。
