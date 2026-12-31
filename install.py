#!/usr/bin/env python3
"""Unified cross-platform dotfiles bootstrap entry point (Windows / macOS / Linux / WSL2).

Usage:
    python install.py                         # full setup, including desktop apps (Win / macOS / Linux)
    python install.py --no-init               # bootstrap only; skip catalogued desktop apps
    python3 install.py --desktop-apps-only    # restore desktop apps only (supports --app / --dry-run / --download-only)
    python3 install.py --uninstallagents      # uninstall all AI agent CLIs & configs
    python3 install.py --ai-clis-only         # AI coding CLIs and shared skills (cargo make)
    python install.py --cua-only              # install Cua and connect cua-driver to installed agents
    python3 install.py --rustdesk-only        # install RustDesk without bootstrapping
    python3 install.py --hostname my-wsl      # optional WSL hostname
    python3 install.py --skip-xcode           # macOS: skip Xcode CLT check
    python install.py --proxy-url ""          # disable proxy configuration
"""

from __future__ import annotations

import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.installer.cli import main  # noqa: E402


if __name__ == '__main__':
    raise SystemExit(main(repo_root=REPO_ROOT))
