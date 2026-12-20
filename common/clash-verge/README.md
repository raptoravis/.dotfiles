# RustDesk 直连

执行 `cargo make deploy` 时，Dotter 的部署后钩子读取 [rustdesk.yaml](rustdesk.yaml)
中的单条域名规则，将其插入 Clash Verge Rev 全局扩展脚本 `profiles/Script.js`。
已有该规则时跳过。所有执行 Dotter 部署的入口都会生效，`--dry-run` 不写入。

首次使用请先启动 Clash Verge Rev 生成配置，再部署。新增规则后重新加载订阅即可生效。
脚本格式无法识别时，部署会保留原文件。此时可将规则手动加入订阅扩展规则的
`prepend` 列表开头。

这条规则只匹配 `rs-ny.rustdesk.com`。在 Clash Verge 的连接面板中确认该域名
走 `DIRECT`，再检查 RustDesk 首页是否显示绿色 `Ready`。

## RustDesk UDP 设置

Dotter 部署和安装器恢复 RustDesk 时会独立检查 `RustDesk2.toml` 的 `[options]`。
即使没有 Clash Verge，也会通过已安装的 RustDesk 执行 `--option disable-udp Y`。
未安装客户端或已经禁用 UDP 时跳过。首次修改可能需要系统管理员认证。

若出现未确认设置的警告，请启动 RustDesk 服务后在交互式终端重新运行
`cargo make deploy`。此步骤不会直接改写客户端配置，也不会修改系统防火墙。
