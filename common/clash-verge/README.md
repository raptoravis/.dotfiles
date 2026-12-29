# Clash Verge Rev 全局扩展与自动选节点

执行 `cargo make deploy` 时，Dotter 的部署后钩子读取 [rustdesk.yaml](rustdesk.yaml)
和 [tailscale.yaml](tailscale.yaml)，将缺少的直连规则、DNS `fake-ip-filter` 和 TUN
`route-exclude-address` 写入 Clash Verge Rev 全局扩展脚本 `profiles/Script.js`。
所有执行 Dotter 部署的入口都会生效，`--dry-run` 不写入也不激活。

## 自动节点的 HTTPS 与出口位置检查

已有 `⚡ 低延迟精选(脚本)` 的全局脚本会迁移到 [auto-select.js](auto-select.js)。
保留美国、新加坡、日本、韩国的命名范围，排除免费、下载、专用节点；最终能否自动选中
取决于实际测试结果，不以节点名称或服务器入口 IP 判断出口国家。筛选为空时只保留
`REJECT`，不会退回全部节点或直连。

[clash_auto_select.py](../../scripts/installer/clash_auto_select.py) 负责持续选择：

- 每个候选节点通过独立的 `127.0.0.1:17891` HTTP listener 出站，绕过普通分流规则。
  listener 指向隐藏的检测组；测试期间不会把正常流量切到待测节点。
- 每次验证需要两次独立、校验证书的 GitHub HTTPS 请求成功，并从 Cloudflare 的
  HTTPS `/cdn-cgi/trace` 读取公开出口 IP 与 `loc` 国家代码。`CN`、未知位置和任何失败
  都排除。这里的中国按国家代码 `CN` 判断。
- 每轮先检查当前节点，失败后立即移出自动选择；失败节点冷却 10 分钟再检查。
  选择延迟最低的已验证节点，当前健康节点与最快节点相差不超过 50 ms 时保留当前节点。
  正式选定前再次验证。没有可用节点时设为 `REJECT`。
- 每轮结束后等待 60 秒，再重新检查可用性与出口位置；不是每秒探测，节点在两轮之间
  发生故障或更换出口时仍可能短暂影响连接。Cloudflare 检测服务不可用时会按位置未知排除。
- `auto-select-status.json` 和轮转的 `auto-select.log` 位于 Clash Verge Rev 数据目录，
  包含所选节点、出口国家、延迟和排除原因，不包含订阅凭据。

首次启用，先部署并确认 Clash 已生成新配置，再验证并激活自动选择：

```powershell
python scripts/installer/clash_verge.py
python scripts/installer/clash_auto_select.py --activate
powershell -NoProfile -File scripts/installer/install-clash-auto-select.ps1
```

Windows 安装命令注册当前用户的 `Dotfiles Clash Auto Select` 登录任务，立即启动后台
`pythonw --watch`，不需要管理员权限。重复运行会更新任务。仓库移动或 Python 安装位置
变更后需重新运行安装命令。任务不覆盖用户随后手动选择的主策略组，只维护自动组。

检查任务或停用后台检查（停用前请把主策略切到手动节点）：

```powershell
Get-ScheduledTask -TaskName 'Dotfiles Clash Auto Select'
Stop-ScheduledTask -TaskName 'Dotfiles Clash Auto Select'
Unregister-ScheduledTask -TaskName 'Dotfiles Clash Auto Select' -Confirm:$false
```

检查程序和生成配置支持 macOS/Linux，使用 `python3` 执行相同命令，并通过本机 controller
或 Unix socket 控制 Mihomo；登录自启动安装脚本目前仅提供 Windows 版本。其他平台需将
`python3 /absolute/path/scripts/installer/clash_auto_select.py --watch` 加到用户登录服务。
后台程序未运行时自动组不会继续进行这些检查。`17892` 是防止重复实例的本机锁端口。

实现依据：[Mihomo listener 指定出站](https://wiki.metacubex.one/config/inbound/listeners/)、
[Mihomo 本机控制 API](https://wiki.metacubex.one/api/)、
[Cloudflare trace](https://developers.cloudflare.com/fundamentals/reference/cdn-cgi-endpoint/)。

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
