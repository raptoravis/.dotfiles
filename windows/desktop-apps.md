# 跨平台桌面软件清单与换机恢复（Windows / macOS / Linux）

2026-12-10 扫描本机 195 条 Windows 注册表安装记录，结合安装目录的 Electron 更新配置、Winc 的 NOTICE
和 GitHub Releases 核对来源，整理并扩充至 43 个桌面/工具项目，统一存放于 `../common/desktop-apps.json`，
现已支持 **Windows**、**macOS** 和 **Linux** 换机恢复。
这是补充清单；基础工具链、AI CLI 等仍由各平台默认安装流程管理。

## 使用

在仓库根目录运行，要求 Python 3.13+ 和可访问 GitHub 的网络（`--scan-desktop-apps` 仅限原生 Windows）：

```powershell
# 仅 Windows：更新本机统计；只读取安装记录和更新来源配置，不启动软件
python install.py --scan-desktop-apps

# 预览（Windows / macOS / Linux）：不会下载或安装
python3 install.py --desktop-apps-only --dry-run

# 换机恢复（Windows / macOS / Linux）：先跑平台 bootstrap，再安装清单中缺失的软件
python3 install.py --init

# 只安装桌面软件，不运行其他初始化步骤；同样必须显式传 --init
python3 install.py --init --desktop-apps-only

# 只恢复指定项目；--app 可以重复
python3 install.py --init --desktop-apps-only --app orca --app rustyfiles

# 预先下载当前平台已核实的兜底安装包，不运行安装程序
python3 install.py --desktop-apps-only --download-only
```

只有显式传入 `--init` 才会安装此清单中的软件。Windows / macOS / Linux 下 `install.py --init`
均先运行各自平台的常规 bootstrap，成功后再安装清单中缺失且支持当前平台与架构的软件。普通 `install.py` 不会触发此清单。
单独运行 `--desktop-apps-only` 也不能绕过此限制：缺少 `--init` 时返回参数错误。
`--dry-run` 和 `--download-only` 不执行安装，可以不带 `--init` 使用。
Microsoft Coreutils 已从普通 winget 列表移至本清单；原来的 cargo coreutils 备用安装也已移除，
确保日常运行不会通过其他入口安装它。
`cargo make windows-core-utils` 也改为调用带 `--init` 的同一份 Coreutils 配方。
`--dry-run`、`--download-only` 和 `--app` 只用于 `--desktop-apps-only`。
扫描不会修改安装配方；在新机器扫描也不会删除原有配方。

## 已准备的安装配方

各平台优先使用原生包管理器，未收录、不可用或安装失败时回退到经 SHA-256 校验的固定 GitHub Release：
- **Windows**：Scoop → winget → 固定 EXE/MSI
- **macOS**：Homebrew cask/formula（含官方 tap）→ 固定 `.dmg`/`.zip`/`.tar.bz2`
- **Linux**：`apt` / Linuxbrew / 系统自带 → 固定 `.deb`（`sudo apt-get install -y`）/ `.tar.bz2` / 二进制

已安装的软件直接跳过，不会降级或强行覆写；当前平台/架构不支持的项目在全量恢复时自动跳过。

| ID | Windows | macOS | Linux | GitHub 来源 |
| --- | --- | --- | --- | --- |
| `orca` | Scoop `extras/orca-ide` → winget `StablyAI.Orca` | Brew cask `stablyai/orca/orca` → `.dmg` | `.deb` (x64/arm64) | [stablyai/orca](https://github.com/stablyai/orca) |
| `multica` | Scoop `extras/multica` → winget `Multica.MulticaDesktop` | `.dmg` (arm64/x64) | `.deb` (x64/arm64) | [multica-ai/multica](https://github.com/multica-ai/multica) |
| `tools3000` | GitHub Release (`1.6.42`) | — | — | [yuan278501381/Tools3000](https://github.com/yuan278501381/Tools3000) |
| `argus` | winget `Ray-lea.Argus` | — | — | [Ray-lea/Argus](https://github.com/Ray-lea/Argus) |
| `winc` | Scoop `extras/winc` → winget `DEEIX-AI.Winc` | Brew cask `winc` → `.dmg` | `.deb` (x64/arm64) | [DEEIX-AI/Winc](https://github.com/DEEIX-AI/Winc) |
| `ds-bot` | winget `Fei2411.DS-Bot` | `.zip` (arm64/x64) | `.deb` (x64) | [Fei2411/DS-Bot](https://github.com/Fei2411/DS-Bot) |
| `openmausbot` | GitHub Release (`0.1.153`) | `.dmg` (arm64/x64) | `.deb` (x64) | [milind-soni/OpenMausBot](https://github.com/milind-soni/OpenMausBot) |
| `t3code` | Scoop `extras/t3code` → winget `T3Tools.T3Code` | Brew cask `t3-code` → `.dmg` | `.deb` (x64/arm64) | [pingdotgg/t3code](https://github.com/pingdotgg/t3code) |
| `antigravity-tools` | winget `lbjlaq.AntigravityTools` | Brew tap+cask `antigravity-tools` → `.dmg` | `.deb` (x64/arm64) | [lbjlaq/Antigravity-Manager](https://github.com/lbjlaq/Antigravity-Manager) |
| `clash-verge` | Scoop `extras/clash-verge-rev` → winget `ClashVergeRev.ClashVergeRev` | Brew cask `clash-verge-rev` → `.dmg` | `.deb` (x64/arm64) | [clash-verge-rev/clash-verge-rev](https://github.com/clash-verge-rev/clash-verge-rev) |
| `picview` | Scoop `extras/picview` → winget `Ruben2776.PicView` | Brew cask `picview` → `.dmg` | — | [Ruben2776/PicView](https://github.com/Ruben2776/PicView) |
| `lobehub` | winget `LobeHub.LobeHub` | Brew cask `lobehub` → `.dmg` | `.deb` (x64) | [lobehub/lobehub](https://github.com/lobehub/lobehub) |
| `dbx` | Scoop `extras/dbx` → winget `t8y2.DBX` | Brew cask `dbx` → `.dmg` | `.deb` (x64/arm64) | [t8y2/dbx](https://github.com/t8y2/dbx) |
| `terax` | GitHub Release (`0.9.0`) | Brew cask `terax` → `.dmg` | `.deb` (x64) | [crynta/terax-ai](https://github.com/crynta/terax-ai) |
| `magpie` | Scoop `extras/magpie-ai` | Brew cask `magpie` → `.dmg` | binary (x64/arm64 → `~/.local/bin/magpie`) | [yetone/magpie-releases](https://github.com/yetone/magpie-releases) |
| `octop` | winget `Tencent.Octop` | `.dmg` (arm64/x64) | `.deb` (x64/arm64) | [TencentCloud/Octop](https://github.com/TencentCloud/Octop) |
| `coreutils` | Scoop `main/microsoft-coreutils` → winget `Microsoft.Coreutils` | Brew `uutils-coreutils` | 系统自带 | [microsoft/coreutils](https://github.com/microsoft/coreutils) |
| `redis` | winget `Redis.Redis` | Brew `redis` | `apt` `redis-server` | [microsoftarchive/redis](https://github.com/microsoftarchive/redis) |
| `sqlcmd` | Scoop `main/go-sqlcmd` → winget `Microsoft.Sqlcmd` | Brew `sqlcmd` → `.tar.bz2` | Brew `sqlcmd` → `.tar.bz2` | [microsoft/go-sqlcmd](https://github.com/microsoft/go-sqlcmd) |
| `rustyfiles` | Scoop `rustyfiles/rustyfiles`（官方 bucket） | `.dmg` (arm64/x64) | — | [gelenmedya/rustyfiles](https://github.com/gelenmedya/rustyfiles) |
| `geek` | Scoop `extras/geekuninstaller` → winget `GeekUninstaller.GeekUninstaller` | — | — | [geekuninstaller.com](https://geekuninstaller.com/) |
| `wetype` | winget `Tencent.WeType` | Brew cask `wetype` | — | [z.weixin.qq.com](https://z.weixin.qq.com/) |
| `qq` | winget `Tencent.QQ.NT` | Brew cask `qq` | — | [im.qq.com](https://im.qq.com/) |
| `wechat` | winget `Tencent.WeChat.Universal` | Brew cask `wechat` | — | [weixin.qq.com](https://weixin.qq.com/) |
| `weiyun-sync` | winget `Tencent.WeiyunSync` | — | — | [weiyun.com](https://www.weiyun.com/download.html) |
| `notepadplusplus` | Scoop `extras/notepadplusplus` → winget `Notepad++.Notepad++` | — | — | [notepad-plus-plus/notepad-plus-plus](https://github.com/notepad-plus-plus/notepad-plus-plus) |
| `ima` | winget `Tencent.ima-copilot` | — | — | [ima.qq.com](https://ima.qq.com/) |
| `dida` | winget `Appest.Dida` | — | — | [dida365.com](https://www.dida365.com/) |
| `7zip` | Scoop `main/7zip` → winget `7zip.7zip` | Brew `sevenzip` | `apt` `p7zip-full` | [7-zip.org](https://www.7-zip.org/) |
| `chrome` | winget `Google.Chrome` | Brew cask `google-chrome` | — | [google.com/chrome](https://www.google.com/chrome/) |
| `everything` | winget `voidtools.Everything` | — | — | [voidtools.com](https://www.voidtools.com/) |
| `potplayer` | Scoop `extras/potplayer` → winget `Daum.PotPlayer` | — | — | [potplayer.daum.net](https://potplayer.daum.net/) |
| `pwsh` | winget `Microsoft.PowerShell` | — | — | [PowerShell/PowerShell](https://github.com/PowerShell/PowerShell) |
| `phoxosee` | winget `FULI.PhoXoSee` | — | — | [phoxo.com/see](https://www.phoxo.com/see/) |
| `feishu` | winget `ByteDance.Feishu` | Brew cask `feishu` | — | [feishu.cn](https://www.feishu.cn/) |
| `baidunetdisk` | winget `Baidu.BaiduNetdisk` | Brew cask `baidunetdisk` | — | [pan.baidu.com](https://pan.baidu.com/) |
| `uu-remote` | winget `NetEase.UURemote` | Brew cask `uuremote` | — | [gv.163.com](https://gv.163.com/) |
| `chatgpt` | winget `OpenAI.ChatGPT` | Brew cask `chatgpt` | — | [openai.com/chatgpt](https://openai.com/chatgpt/download/) |
| `claude-desktop` | winget `Anthropic.Claude` | Brew cask `claude` | — | [claude.ai/download](https://claude.ai/download) |
| `ollama` | winget `Ollama.Ollama` | Brew cask `ollama-app` | — | [ollama/ollama](https://github.com/ollama/ollama) |
| `antigravity` | winget `Google.Antigravity` | Brew cask `antigravity` | — | [antigravity.google](https://antigravity.google/) |
| `antigravity-ide` | winget `Google.AntigravityIDE` | Brew cask `antigravity-ide` | — | [antigravity.google](https://antigravity.google/) |
| `grok-bot` | winget `xAI.GrokBot` | Brew cask `grok-bot` | — | [x.ai/bot](https://x.ai/bot) |

覆盖统计：Windows 43 项（40 项走 Scoop/winget），macOS 32 项（27 项走 Homebrew），Linux 17 项。`--download-only` 用于预先缓存当前平台已核实的兜底 GitHub 安装包。

每个配方记录安装记录匹配规则、来源证据、架构、release tag、精确下载地址、安装参数和 GitHub
提供的 SHA-256；旧 Redis release 未提供 digest，使用 Microsoft winget 官方清单中的 SHA-256。
新增配方另附安装类型、安装方式的来源链接和校验值来源。
DS Bot 下载地址已随上游重定向到 `Fei-Craft/DS-Bot`。

## 文件与维护

- `desktop-apps.inventory.json`：Windows 扫描快照，包含实际版本、发布者、官网、GitHub 来源及是否已有恢复配方。
- `desktop-apps.audit.json`：Windows 逐项来源复核证据，记录本机程序版本、发布者、可迁移路径、文件哈希及来源对应依据。
- `../common/desktop-apps.json`：跨平台（Windows / macOS / Linux）43 份安装配方。此文件不包含账户或令牌。
- `../scripts/installer/desktop_apps.py`：Windows 注册表扫描与跨平台桌面软件恢复实现。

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
