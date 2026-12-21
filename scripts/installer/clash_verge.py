"""Install the RustDesk direct rules and reactivate stale Clash Verge Rev profiles."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


RULES = Path(__file__).resolve().parents[2] / 'common/clash-verge/rustdesk.yaml'


def global_script() -> Path:
    """Locate the current user's Clash Verge Rev script on the host platform."""
    home = Path.home()
    if sys.platform == 'win32':
        data = Path(os.environ.get('APPDATA') or home / 'AppData/Roaming')
    elif sys.platform == 'darwin':
        data = home / 'Library/Application Support'
    else:
        data = Path(os.environ.get('XDG_DATA_HOME') or home / '.local/share')
    return data / 'io.github.clash-verge-rev.clash-verge-rev/profiles/Script.js'


def _ensure_rules(script: Path, rules: list[str]) -> bool:
    """Prepend only missing rules, including on hosts with the old registration rule."""
    source = script.read_bytes().decode('utf-8')
    missing = [rule for rule in rules if f"'{rule}'" not in source and f'"{rule}"' not in source]
    if not missing:
        return True

    # Restrict insertion to the final return in the standard Clash Verge template.
    target = re.search(r'(?m)^([ \t]*)return config;?[ \t]*\r?\n[ \t]*\}\s*\Z', source)
    if not target or not re.search(r'(?m)^function main\(config\b', source):
        print(f'Unrecognized Clash Verge script, leaving {script} unchanged.', file=sys.stderr)
        return False

    newline = '\r\n' if '\r\n' in source else '\n'
    entries = ', '.join(f"'{rule}'" for rule in missing)
    line = f'{target[1]}config.rules = [{entries}, ...(config.rules || [])];{newline}'
    updated = source[: target.start()] + line + source[target.start() :]
    with tempfile.NamedTemporaryFile(dir=script.parent, delete=False) as output:
        temp = Path(output.name)
        output.write(updated.encode('utf-8'))
    try:
        shutil.copymode(script, temp)
        temp.replace(script)
    finally:
        temp.unlink(missing_ok=True)
    print(f'Added {len(missing)} RustDesk direct rule(s).')
    return True


def _applied(runtime: Path, script: Path, rules: list[str]) -> bool:
    # Clash Verge regenerates this file from Script.js when it reactivates the current profile.
    try:
        if runtime.stat().st_mtime_ns < script.stat().st_mtime_ns:
            return False
        with runtime.open(encoding='utf-8') as stream:
            for line in stream:
                if line.rstrip() == 'rules:':
                    first = {next(stream, '').strip() for _ in rules}
                    return first == {f'- {rule}' for rule in rules}
    except FileNotFoundError:
        return False
    return False


def _reactivate(script: Path, rules: list[str]) -> None:
    runtime = script.parent.parent / 'clash-verge.yaml'
    try:
        if _applied(runtime, script, rules):
            return
        if sys.platform == 'win32':
            helper = Path(__file__).with_name('reactivate-clash-verge.ps1')
            print('Reactivating the current Clash Verge profile...', flush=True)
            subprocess.run(  # noqa: S603 - fixed local helper
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(helper)],  # noqa: S607
                check=True,
                timeout=15,
            )
            for _ in range(20):
                if _applied(runtime, script, rules):
                    print('Clash Verge runtime config updated with the RustDesk direct rules.')
                    return
                time.sleep(0.25)
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f'Clash Verge: {exc}', file=sys.stderr)
    print('RustDesk rules not confirmed. Open Clash Verge > Profiles > Reactivate Profiles.', file=sys.stderr)


def deploy(script: Path) -> None:
    """Retry activation even if an earlier deployment already installed the rules."""
    if not script.is_file():
        print('Clash Verge global script not initialized, skipping RustDesk rules.')
        return

    # Accept only plain DIRECT rules safe to insert as JavaScript string literals.
    rules = re.findall(r'^  - (.+)$', RULES.read_text(encoding='utf-8'), re.MULTILINE)
    if not rules or any(not re.fullmatch(r'(?:DOMAIN|AND),[a-zA-Z0-9.,()-]+,DIRECT', rule) for rule in rules):
        raise ValueError(f'Invalid RustDesk direct rules in {RULES}')
    if _ensure_rules(script.resolve(), rules):
        _reactivate(script, rules)


if __name__ == '__main__':
    deploy(global_script())
