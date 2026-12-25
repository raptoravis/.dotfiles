# Dotfiles

Feel free to take what you want, but I would advise against blindly installing without reviewing.

> These dotfiles are unix-first, adapted to work on Windows via WSL2.

---

## Architecture

This repo is designed around a **unix-first** philosophy. The core dev environment (zsh, neovim, CLI tools) targets unix, and Windows gets there via WSL2.

```
macOS:    native apps (WezTerm, AeroSpace) --> unix backend (zsh, neovim, tmux)
Windows:  native apps (WezTerm, AHK)       --> WSL2 --> unix backend (zsh, neovim, tmux)
```

Both platforms converge on the same `common/` configs for the shell and dev tools. The difference is only in the GUI layer above.

### What lives where

| Directory  | Purpose                          | Used by           |
|------------|----------------------------------|--------------------|
| `common/`  | Base layer -- shell, dev tools, editors | All platforms |
| `macos/`   | macOS-only GUI apps              | macOS only         |
| `windows/` | Windows-only GUI apps            | Windows host only  |

---

## Requirements

1. **Unix-First** -- configs are written for unix. Windows uses WSL2 to run them.
2. **Performance-First** -- preference for modern, Rust-based tools (eza, bat, ripgrep, fd).
3. **Easy Installation** -- `dotter` for symlinks, `cargo-make` for setup automation.

---

## How to Install

### Quick install (no prerequisites)

One-shot unified Python bootstrap (`install.py`, zero third-party Python dependencies) that auto-detects macOS, Linux/WSL2, or Windows and installs everything from scratch — package manager, Rust, cargo-make, all tools, oh-my-zsh, AI coding agents, and symlinks. Most steps run silently / non-interactively; ego lite requires GUI setup. Idempotent, safe to re-run.

```bash
git clone https://github.com/msetsma/.dotfiles.git ~/.dotfiles
cd ~/.dotfiles

# macOS / Linux / WSL2
python3 install.py
# WSL2 with a distinct hostname for dotter:
python3 install.py --hostname my-wsl

# Windows host (PowerShell / cmd)
python install.py
```

On Windows, run `python install.py` on the host first, then `wsl --install`, then `python3 install.py` inside WSL2.

The macOS and Windows flows also install [ego lite](https://github.com/citrolabs/ego-lite), which provides `ego-browser`. Windows opens the official interactive installer; macOS runs the upstream installation script. Complete onboarding in the app (browser import is optional), then open a new terminal and run `ego-browser nodejs -e "console.log('ego-browser ready')"` and `ego-browser skill` to verify. On macOS, ensure `~/.local/bin` is on PATH. Linux has no native release; WSL users install the app on Windows and use the Windows CLI there.

Override the dotfiles location with `--dotfiles-dir ...` (or `DOTFILES_DIR=...`).

### Desktop apps

Running `python3 install.py` (or `python install.py` on Windows) enables desktop app restoration by default and installs compatible apps from the [shared Windows, macOS and Linux catalog](common/desktop-apps.json) after bootstrap (pass `--no-init` to skip catalogued desktop apps). The installer skips unavailable targets and apps it detects locally.

```bash
python3 install.py --desktop-apps-only --dry-run
python3 install.py --desktop-apps-only --app qq --app wechat
python3 install.py --desktop-apps-only --app flameshot
```

Linux uses APT, verified downloads and per-user Flathub packages. macOS uses Homebrew, verified downloads and the Mac App Store. Dida requires an Apple account with access to its store listing.

Flameshot uses APT on native Linux and a SHA-256-verified [official DMG](https://github.com/flameshot-org/flameshot/releases/tag/v15.0.0) on Intel and Apple Silicon Macs. Windows and WSL skip it.

When `sudo` is missing or denies access, the Linux desktop installer extracts supported Debian packages with `dpkg-deb` into `~/.local/opt/<app-id>` and adds launchers under `~/.local/bin`. It uses the current APT index for Redis, 7-Zip and Flameshot. User installations do not register system packages, run maintainer scripts or start services. UU Remote, missing Flatpak or Fcitx system dependencies, and other system setup steps still require administrator access. If the base package step cannot obtain privileges, the installer still continues with user-level desktop apps and returns a nonzero status to signal incomplete system setup.

The catalog includes [RustDesk](https://rustdesk.com/) on Windows x64, macOS (Intel and Apple Silicon) and native Debian-based Linux (x64 and ARM64). Windows uses the MSI installer and may prompt for administrator approval. macOS installs `RustDesk.app` in `/Applications` from the SHA-256-verified DMG for the host architecture. Linux installs enable and start `rustdesk.service`. WSL skips RustDesk.

Dotter deployment and RustDesk installation also request `disable-udp=Y` through the installed RustDesk client. Approve the system prompt if needed. The step skips clients already configured and warns if it cannot verify the setting. See [RustDesk networking](common/clash-verge/README.md).

To install RustDesk separately, run `python install.py --rustdesk-only` on Windows or `python3 install.py --rustdesk-only` on macOS or Linux. On Arch x86_64 use the standalone command because the full Linux bootstrap requires APT.

On native x86_64 and ARM64 Linux, the catalog also installs the unofficial [WeType integration](https://github.com/yu1745/wetype-ime-linux) and starts Fcitx 5 in keyboard mode at login. Use the input method shortcut to switch to 微信拼音. Sign out and back in for desktop applications to inherit the input settings. To apply only these changes, run `python3 install.py --desktop-apps-only --app wetype`.

### Cua Driver

The full bootstrap installs [Cua](https://github.com/trycua/cua) via npm and the standalone [Cua Driver](https://cua.ai/docs/cua-driver/quickstart). With Node.js and npm on PATH, run `python install.py --cua-only` on Windows or `python3 install.py --cua-only` on macOS/Linux to run just the Cua setup.

Both modes run `cua-driver connect` to register the MCP server and install skills for supported agents. Rerun setup after installing a new agent. Existing Cua versions and agent connections are preserved. Restart open agents to load the new configuration.

Open a new terminal and run `cua-driver doctor` in the desktop session you want to control. Use the Windows host for Windows apps. On macOS, run `cua-driver permissions grant` once. Linux desktops need AT-SPI 2 (`at-spi2-core` on Ubuntu).

Check `cua-driver status`. If the daemon is stopped, run `cua-driver serve` and leave it running while you try `cua-driver call list_apps '{}'` in another terminal. The installer skips Windows logon autostart.

### Prerequisites

If you prefer the `cargo make init` flow instead of the bootstrap scripts, install Rust and cargo-make first:

```bash
# Install Rust
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh

# Verify
rustc --version && cargo --version

# Install cargo-make
cargo install cargo-make
```

### Clone and init

```bash
git clone git@github.com:msetsma/.dotfiles.git
cd .dotfiles
cargo make init
```

### Windows (two-step setup)

On Windows, you run init twice -- once on the Windows host for native apps, and once inside WSL2 for the dev environment:

```bash
# 1. Windows host (PowerShell/cmd) -- installs Scoop packages, WezTerm, AHK
cargo make init

# 2. Inside WSL2 -- installs zsh, oh-my-zsh, CLI tools, symlinks common/ configs
cargo make init
```

The repo lives on the Windows filesystem and is accessed from WSL2 via `/mnt/c/Users/<you>/.dotfiles`.

### View available commands

```bash
cargo make help    # Quick reference
cargo make info    # All commands
```

---

## Common Tasks

### Setup & Updates

```bash
cargo make init            # Complete environment setup
cargo make update          # Update all tools and packages
cargo make check-outdated  # Check for available updates
cargo make doctor          # System health check
```

### Package Management (cross-platform)

```bash
cargo make pkg-export      # Export packages
cargo make pkg-import      # Import packages
cargo make pkg-cleanup     # Cleanup old versions
cargo make pkg-doctor      # Check for issues
```

Platform-specific: `brew-*` (macOS), `scoop-*` (Windows), `apt` (WSL2/Linux).

### Dotfile Deployment

```bash
cargo make deploy          # Deploy dotfiles via dotter
cargo make dotfiles-check  # Validate without deploying
```

### Git Backup

```bash
cargo make backup                        # Quick backup (auto-commit message)
cargo make deploy-and-backup             # Deploy + backup (all-in-one)
cargo make backup-with-message -- "msg"  # Custom message
```

### Python/pipx

```bash
cargo make pipx-list       # List installed packages
cargo make pipx-export     # Export to file
cargo make pipx-install    # Install from file
```

### Utilities

```bash
cargo make clean           # Cleanup caches
cargo make info            # Show all available commands
```

---

## Tools

> Common tools are cross-platform. Installation methods differ by OS.

### Common (all platforms)

[Neovim](https://neovim.io/) | [Zsh](https://www.zsh.org/) + [Oh My Zsh](https://github.com/ohmyzsh/ohmyzsh) | [tmux](https://github.com/tmux/tmux) | [Mosh](https://mosh.org/) | [Mise](https://github.com/jdx/mise) | [Dotter](https://github.com/SuperCuber/dotter) | [Cargo-Make](https://github.com/sagiegurari/cargo-make) | [Starship](https://github.com/starship/starship) | [fzf](https://github.com/junegunn/fzf) | [eza](https://github.com/eza-community/eza) | [bat](https://github.com/sharkdp/bat) | [ripgrep](https://github.com/BurntSushi/ripgrep) | [fd](https://github.com/sharkdp/fd) | [yazi](https://github.com/sxyazi/yazi) | [lazygit](https://github.com/jesseduffield/lazygit) | [Bottom](https://github.com/ClementTsang/bottom) | [Ruff](https://github.com/astral-sh/ruff) | [Vivid](https://github.com/sharkdp/vivid) | [FiraCode](https://github.com/tonsky/FiraCode)

### macOS-only (GUI layer)

[WezTerm](https://wezfurlong.org/wezterm/) | [AeroSpace](https://github.com/nikitabobko/AeroSpace) | [borders](https://github.com/FelixKratz/JankyBorders)

### Windows-only (GUI layer)

[Windows Terminal](https://github.com/microsoft/terminal) | [AutoHotkey](https://github.com/AutoHotkey/AutoHotkey) | [Scoop](https://scoop.sh/)

---

## Platform Detection

Shell configs use `common/zsh/platform.zsh` to detect the runtime environment:

- `IS_MAC` -- macOS (Darwin)
- `IS_WSL` -- WSL2 (Linux with Microsoft kernel)
- `IS_LINUX` -- generic Linux

This drives platform-specific behavior like clipboard (`pbcopy` vs `clip.exe`), URL opening (`open` vs `wslview`), and credential storage (Keychain vs env files).

---

## Gotchas

### Compiler Suite

- **macOS**: Clang (via Xcode command line tools)
- **Windows**: MSVC (Visual Studio Build Tools, "Desktop development with C++" workload)
- **WSL2/Linux**: GCC (`sudo apt install build-essential`)

### WSL2 Line Endings

The repo uses `.gitattributes` to enforce LF line endings for shell scripts. This prevents issues when the repo lives on the Windows filesystem and is accessed from WSL2 via `/mnt/c`.

### WSL2 Hostname

Dotter uses hostname-based machine configs (`.dotter/<hostname>.toml`). If your WSL2 hostname matches your Windows hostname, set a distinct one in `/etc/wsl.conf`:

```ini
[network]
hostname = mitch-wsl
```
