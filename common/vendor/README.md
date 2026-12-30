# 随仓库分发的安装包

用于解决“鸡生蛋、蛋生鸡”的引导问题：Clash Verge Rev 是访问 GitHub Releases / 包管理器的前提，
所以它的安装包必须随仓库携带，而不能依赖联网下载。

目录约定：`common/vendor/<app-id>/<asset>`，其中 `<asset>` 与 `common/desktop-apps.json`
中对应 release 的 `asset` 字段一致。

## 行为

新机上的 `bootstrap.cmd` 和 `bash bootstrap.sh` 在下载 uv 和 Python 前检查网络。如果本地代理和直连都不可用，或者指定了 `--clash` 且代理未就绪，会优先打开已安装的 Clash Verge。需要安装时，脚本按 [bootstrap.sha256](../../scripts/installer/bootstrap.sha256) 校验随仓安装包。首次使用需自行导入订阅并选择节点。WSL 复用 Windows 宿主代理。

`scripts/installer/desktop_apps.py` 在安装应用时，若发现该文件存在且 SHA-256 与 catalog 中的 pin 一致，
则**优先使用仓库内的安装包**（早于 Scoop / winget / Homebrew / apt），不联网；
文件缺失或校验失败时，回退到原有的包管理器 / 固定 URL 下载流程。

## clash-verge（v2.5.10）

| 平台 | 文件 |
| --- | --- |
| Windows x64 | `Clash.Verge_2.5.10_x64-setup.exe` |
| macOS arm64（仅 Apple Silicon） | `Clash.Verge_2.5.10_aarch64.dmg` |
| Linux x64（Debian/Ubuntu） | `Clash.Verge_2.5.10_amd64.deb` |

其余平台/架构（macOS x64、Linux arm64 等）不随仓库携带，仍走包管理器或固定 URL 下载。

## 升级版本

1. 在 `common/desktop-apps.json` 更新 `clash-verge` 的 `version` / `tag` / `asset` / `url` / `sha256`。
2. 将新版本安装包放入 `common/vendor/clash-verge/`，删除旧版本文件，同步更新 `scripts/installer/bootstrap.sha256` 中对应的文件名与哈希。
3. 运行 `pytest scripts/installer/tests/test_desktop_apps.py`，其中 `test_clash_verge_installers_are_bundled_for_every_platform`
   会校验每个平台的文件都存在且哈希匹配。
