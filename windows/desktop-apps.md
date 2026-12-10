# Windows GitHub 软件清单与换机恢复

2026-12-10 扫描本机 195 条注册表安装记录，结合安装目录的 Electron 更新配置、Winc 的 NOTICE
和 GitHub Releases 核对来源，记录 19 个相关项目，现已全部补齐固定版本的安装配方。
这是 GitHub 桌面软件的补充清单；Scoop、winget、AI CLI 等仍由现有安装流程管理。

## 使用

在仓库根目录运行，要求原生 Windows、Python 3.13+、x64 和可访问 GitHub 的网络：

```powershell
# 更新本机统计；只读取安装记录和更新来源配置，不启动软件
python install.py --scan-desktop-apps

# 预览：不会下载或安装
python install.py --desktop-apps-only --dry-run

# 换机恢复：安装清单中缺失的软件，已安装的软件直接跳过
python install.py --init

# 只安装桌面软件，不运行其他初始化步骤；同样必须显式传 --init
python install.py --init --desktop-apps-only

# 只恢复指定项目；--app 可以重复
python install.py --init --desktop-apps-only --app orca --app multica

# 预先下载所有已核实的软件安装包，不运行安装程序
python install.py --desktop-apps-only --download-only
```

只有显式传入 `--init` 才会安装此清单中的软件。Windows 下 `python install.py --init`
先运行常规 bootstrap，成功后再安装清单中缺失的软件。普通 `python install.py` 不会触发此清单。
单独运行 `--desktop-apps-only` 也不能绕过此限制：缺少 `--init` 时返回参数错误。
`--dry-run` 和 `--download-only` 不执行安装，可以不带 `--init` 使用。
Microsoft Coreutils 已从普通 winget 列表移至本清单；原来的 cargo coreutils 备用安装也已移除，
确保日常运行不会通过其他入口安装它。
`cargo make windows-core-utils` 也改为调用带 `--init` 的同一份 Coreutils 配方。
`--dry-run`、`--download-only` 和 `--app` 只用于 `--desktop-apps-only`。
扫描不会修改安装配方；在新机器扫描也不会删除原有配方。

## 已准备的安装配方

版本固定为本机扫描时使用的版本，便于恢复既有环境；不会自动追踪 latest，也不会降级或更新已安装的软件。

| ID | 本机版本 | GitHub 来源 |
| --- | --- | --- |
| `orca` | 1.4.302 | [stablyai/orca](https://github.com/stablyai/orca) |
| `multica` | 0.14.3 | [multica-ai/multica](https://github.com/multica-ai/multica) |
| `tools3000` | 1.6.42 | [yuan278501381/Tools3000](https://github.com/yuan278501381/Tools3000) |
| `argus` | 0.8.0 | [Ray-lea/Argus](https://github.com/Ray-lea/Argus) |
| `winc` | 0.2.719 | [DEEIX-AI/Winc](https://github.com/DEEIX-AI/Winc) |
| `ds-bot` | 0.2.6 | [Fei2411/DS-Bot](https://github.com/Fei2411/DS-Bot) |
| `openmausbot` | 0.1.153 | [milind-soni/OpenMausBot](https://github.com/milind-soni/OpenMausBot) |
| `t3code` | 0.1.14 | [pingdotgg/t3code](https://github.com/pingdotgg/t3code) |
| `antigravity-tools` | 5.0.6 | [lbjlaq/Antigravity-Manager](https://github.com/lbjlaq/Antigravity-Manager) |
| `clash-verge` | 2.5.10 | [clash-verge-rev/clash-verge-rev](https://github.com/clash-verge-rev/clash-verge-rev) |
| `picview` | 4.2.0 | [Ruben2776/PicView](https://github.com/Ruben2776/PicView) |
| `lobehub` | 2.3.1 | [lobehub/lobehub](https://github.com/lobehub/lobehub) |
| `dbx` | 0.6.74-beta.20261125.1 | [t8y2/dbx](https://github.com/t8y2/dbx) |
| `terax` | 0.9.0 | [crynta/terax-ai](https://github.com/crynta/terax-ai) |
| `magpie` | 0.1.5985 | [yetone/magpie-releases](https://github.com/yetone/magpie-releases)（源码：[yetone/magpie](https://github.com/yetone/magpie)） |
| `octop` | 1.0.0 | [TencentCloud/Octop](https://github.com/TencentCloud/Octop) |
| `coreutils` | 2026.6.16 | [microsoft/coreutils](https://github.com/microsoft/coreutils) |
| `redis` | 3.0.504 | [microsoftarchive/redis](https://github.com/microsoftarchive/redis) |
| `sqlcmd` | 1.10.0 | [microsoft/go-sqlcmd](https://github.com/microsoft/go-sqlcmd) |

每个配方记录安装记录匹配规则、来源证据、架构、release tag、精确下载地址、安装参数和 GitHub
提供的 SHA-256；旧 Redis release 未提供 digest，使用 Microsoft winget 官方清单中的 SHA-256。
新增配方另附安装类型、安装方式的来源链接和校验值来源。
DS Bot 下载地址已随上游重定向到 `Fei-Craft/DS-Bot`。

## 文件与维护

- `desktop-apps.inventory.json`：扫描快照，包含实际版本、发布者、官网、GitHub 来源及是否已有恢复配方。
- `desktop-apps.audit.json`：逐项来源复核证据，记录本机程序版本、发布者、可迁移路径、文件哈希及来源对应依据。
- `desktop-apps.json`：可跨机器复用的 19 份安装配方。此文件不包含账户或令牌。
- `../scripts/installer/desktop_apps.py`：注册表扫描、更新来源识别和恢复实现。

添加或更新软件时，在 GitHub Releases 确认对应架构的安装包，将精确 URL、版本、文件名和
`digest` 中的 SHA-256 一起更新到配方，核对安装参数，再运行预览与测试。
安装实现不需要 GitHub token；它直接下载已记录的公开安装包，不在换机时调用 GitHub API。

## 与本机软件逐项对应的复核

19 份配方各自匹配唯一一条本机安装记录，未发现重复记录或同名项目误配，下载来源无需调整。
具体证据见 `desktop-apps.audit.json`。这份审计是当前机器的检查快照，常规扫描不会刷新文件级比对结果。

- 10 款文件级一致：Argus、Antigravity Tools、Clash Verge、LobeHub、DBX、Terax、Magpie、Octop、Redis、Sqlcmd。
  从固定版本安装包只读解包，主程序或应用资源与本机文件的 SHA-256 一致；Magpie 直接比较发布的 EXE。
  LobeHub 比较 `resources/app.asar`，避免只比较通用 Electron 启动程序。
- 5 款来源配置一致：Orca、Multica、DS Bot、OpenMausBot、T3 Code 的本机 `resources/app-update.yml`
  直接声明了清单中的 GitHub owner/repo；DS Bot 的新下载仓库是上游迁移后的 `Fei-Craft/DS-Bot`。
- Winc：本机 `NOTICE` 明确指向 `DEEIX-AI/Winc`。
- Tools3000：本机安装记录及主程序内嵌地址均指向 `yuan278501381/Tools3000`。
- PicView：本机 ProductVersion 中的构建提交 `5d1754ebf814c41c517f92ef289bf8c6b5545559`
  与 `Ruben2776/PicView` 的 `4.2.0` tag 完全一致。
- Coreutils：本机安装记录直接指向 `microsoft/coreutils`，主程序具有有效 Microsoft Corporation 签名，
  安装包地址及哈希与 Microsoft winget 对应版本配方一致。

## 补齐配方时核实的差异

- DBX 的本机版本是 `0.6.74-beta.20261125.1`，对应 beta 文件位于 `v0.6.74` release，保留这个精确文件。
- Magpie 是官网 `usemagpie.ai` 指向的 yetone 项目，不是另一个同名的窗口缩放项目。
  注册表未提供版本，`0.1.5985` 来自本机 `magpie.exe` 的 ProductVersion；扫描快照仍如实保留注册表空版本。
- LobeHub 安装目录的更新源是 `cdn-desktop-releases.lobehub.com/stable`，对应源码与安装包均在
  `lobehub/lobehub`，恢复时使用固定 `v2.3.1` release，而非会变化的更新源。
- Coreutils 的安装包是 Inno Setup；Redis 和 Sqlcmd 是 MSI，使用 Windows Installer 执行 `/i`、`/qn`、`/norestart`。
  MSI 安装会请求管理员授权。Redis 另外设置 `ADD_INSTALLFOLDER_TO_PATH=1`，与 winget 配方一致。
- Redis 保留本机使用的已归档 Windows 分支 `3.0.504`，原 `MSOpenTech/redis` 已重定向至 `microsoftarchive/redis`。
  此配方恢复该软件版本，不迁移数据库或服务配置。
- Herdr 的 `Programs/Herdr` 目录经复核为空，也没有安装注册记录，已从桌面软件候选中移除。
  Herdr CLI 的安装来源 `https://herdr.dev/install.ps1` 已由现有 `--ai-clis-only` 流程管理。

## 恢复行为与验证边界

下载包缓存到 `%LOCALAPPDATA%\dotfiles\desktop-app-installers\<id>\<version>`。
执行前校验 SHA-256；校验失败不会启动安装程序，重复运行复用校验通过的缓存。
安装后重新读取注册表确认软件已注册，单个项目失败不阻止其余项目，存在失败时返回非零退出码。
MSI 使用系统 `msiexec.exe`，正确保留安装包路径中的空格，并将 `3010` 视为安装成功、需要重启。

大部分配方使用静默参数；Windows UAC 仍可能需要手工确认。Winc 保留交互安装界面，
因为尚未核实该固定版本的静默参数。Magpie 这个版本在首次运行时通过界面确认安装目录，
没有已确认的静默安装开关；脚本启动该界面后最多等待 300 秒，检测到安装注册即继续，
不必关闭 Magpie。取消或超时会记为失败，后续可重新运行。
此清单安装软件本体，不迁移登录状态、许可证、数据库、
代理订阅或个人配置；这些数据需要通过软件自己的同步或备份机制恢复。

本次在当前 Windows 上运行了真实扫描和恢复预览，并以隔离测试验证跳过已安装软件、
下载校验及安装后检测，并补充 MSI 路径转义、重启退出码和自安装应用注册检测的隔离测试。
已实际下载并通过 SHA-256 校验 Argus 及本轮新增的全部 8 份安装包，没有执行它们。
没有在当前机器重装软件，也没有实测所有上游安装包的无人值守运行。
尚未覆盖所有便携软件、自定义目录、MSIX 或无来源元数据的软件；扫描结果不能视为整机软件全量备份。
