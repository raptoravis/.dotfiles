---
name: dotfiles-setup
description: 安装或补齐本仓库的 dotfiles 开发环境；先检查 Windows、macOS、Linux/WSL 的环境与配置缺口，再与用户对齐安装范围并执行、验证。适用于新机初始化、已有机器补装和安装故障续跑。
---

# Dotfiles Setup

以本仓库的 `install.py` 和 `scripts/installer/` 为安装实现来源。目标是确定这台机器还缺什么、用户希望补什么，并完成已对齐的安装范围。使用简体中文沟通。

## 检查环境与缺口

先做只读检查，不因用户说“setup”就直接运行全量安装。

- 从当前目录或本 skill 所在仓库定位根目录，确认 `install.py`、`.dotter/global.toml`，阅读适用的 `AGENTS.md` 和 `git status --short`，保留用户已有改动。
- 识别实际执行环境：Windows、macOS、Linux 或 WSL、CPU 架构、当前 shell、权限、用户目录。Windows 宿主与 WSL 分开检查和安装，不用 `--platform` 假装切换系统。
- 阅读 `scripts/installer/cli.py` 和目标平台的 `platform_windows.py`、`platform_mac.py` 或 `platform_linux.py`；按用户目标进一步检查 `agents.py`、`desktop_apps.py`、`Makefile.toml`、`Makefile.utils.toml`。安装范围与命令以当前代码为准。
- 检查所选范围涉及的 Python、Git、包管理器、Cargo/cargo-make、Dotter、运行时和目标 CLI 是否可用；只检查与目标相关的版本与配置。区分未安装、已安装但不在 PATH、配置不完整和暂时无法验证。
- 检查 `DOTFILES_DIR`、`.dotter/local.toml`、相关主机配置及映射目标的文件/链接冲突。读取所需配置，避免输出凭据或整个环境变量集合。
- 检查网络与代理是否适用。安装器可依次探测本机 `7890` 和 `7897` 端口。直连用 `--proxy-url=`，其他地址使用用户确定的值。

给出简短缺口清单：已满足、待补齐、未知，以及推荐的安装范围与实际影响。检测不到的信息明确标为未知，不推断为缺失。

## 与用户对齐执行范围

把检查能回答的问题先查清，只询问会改变执行选择的缺口，例如：完整开发环境还是仅 AI CLI/配置、是否恢复桌面应用、代理方式、已有配置如何保留。可提供推荐选项，避免把工具清单逐个交给用户选择。

对齐时列出准备执行的具体命令、会改动的配置与需要的权限。用户已明确的范围和本次会话已有授权直接沿用；只有范围仍不明确或出现新的冲突时才等待回答。等待期间可继续独立的只读检查，不能把未回答视为同意。

如果安装入口会超出用户选定范围，先找更窄的现有入口；没有合适入口就说明限制、对齐替代方案，不擅自跑全量安装。用户只要求诊断或计划时，完成检查与建议即可。

## 选择现有入口并执行

以下命令均从仓库根目录运行。安装需要补齐 Python 或 uv 时，Windows 用 `.\bootstrap.cmd --prepare-only`，macOS/Linux/WSL 用 `bash bootstrap.sh --prepare-only`。脚本会在需要时安装或打开随仓 Clash Verge，首次使用请用户在客户端导入订阅。可用 `--clash` 要求本机代理、`--proxy-url URL` 指定代理，或用 `--proxy-url=` 直连。去掉 `--prepare-only` 会继续运行 `install.py`，按已确认的范围传入对应参数。

预览、扫描和卸载使用已有的 Python 3.10+。这些模式不需要预装 uv，引导脚本也不会自动安装依赖或启动 Clash。已有 Python 时，Windows 使用 `python`，macOS/Linux/WSL 使用 `python3`。先用 `install.py --help` 核实当前参数。

| 已对齐的目标 | 入口 |
| --- | --- |
| 平台开发环境 bootstrap 并恢复目录中的桌面应用 | `python install.py` / `python3 install.py` |
| 仅运行平台开发环境 bootstrap（跳过目录中的桌面应用恢复） | `python install.py --no-init` / `python3 install.py --no-init` |
| 仅安装/更新 AI CLI | `python install.py --ai-clis-only` / `python3 install.py --ai-clis-only` |
| 预览桌面应用 | `python install.py --desktop-apps-only --dry-run` / `python3 install.py --desktop-apps-only --dry-run` |
| 仅恢复目录或选定桌面应用 | `python install.py --desktop-apps-only [--app <id>]` / 对应 `python3` 命令；ID 从当前应用目录确认，可重复 `--app` |
| 检查已有 Dotter 映射 | `cargo make dotfiles-check`，或已安装 Dotter 时 `dotter -v --dry-run` |
| 仅部署已核对的映射 | `cargo make deploy`，或 `dotter -v` |

`--dry-run`、`--download-only`、`--app` 仅用于 `--desktop-apps-only`，不存在全量安装 dry-run。`cargo make init` 有独立的依赖任务链，不能当作 `install.py` 的等价命令；使用前阅读任务定义。

按范围传入已确定的代理和路径参数。执行前检查目标平台安装链的副作用；已有普通配置与目标冲突时，明确保留/备份/迁移方案，不能直接删除或强制覆盖。仓库的 `dotfiles-backup` 任务是占位实现，不代表已备份文件。

按依赖顺序执行并记录失败步骤。遇到网络、权限、登录或 GUI 初始化阻塞，说明具体缺口；可恢复的问题修复后仅重试所需步骤，避免无差别重跑整套安装。不自动调用 `--uninstallagents` 作为修复手段。

安装不包含 Git 提交和推送；`backup`、`deploy-and-backup` 会提交/推送，未获得对应明确授权时不能调用。

## 验证与交付

按选定范围检查命令可执行、版本、关键配置与链接目标；Dotter 部署后验证映射。Windows 若需刷新 PATH，先在新进程或使用安装位置验证，再说明用户需要重开终端。WSL 与宿主的结果分别报告。

不能仅以安装进程退出码判定全部成功：检查日志中的 warning/跳过项及用户目标是否满足。只做实际安装时无需运行安装器源码测试；若任务扩展为修改 Python 安装器，遵循仓库要求运行 `pytest` 和 `ruff check --config common/linters/ruff.toml install.py scripts/installer`。

最终说明完成了哪些安装与配置、验证结果、仍被阻塞或用户选择跳过的缺口，以及必要的手动操作。不要把未执行或未验证的项目写成已完成。
