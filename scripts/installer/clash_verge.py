"""Install the RustDesk direct rule in Clash Verge Rev's existing global script."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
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


def deploy(script: Path) -> None:
    """Prepend the rule once without replacing unrelated user settings."""
    if not script.is_file():
        print('Clash Verge global script not initialized, skipping RustDesk rule.')
        return

    # Only accept the single plain DOMAIN entry from the bundled profile fragment.
    (rule,) = re.findall(r'^  - (DOMAIN,[a-z0-9.-]+,DIRECT)$', RULES.read_text(encoding='utf-8'), re.MULTILINE)
    script = script.resolve()
    source = script.read_bytes().decode('utf-8')
    if f"'{rule}'" in source or f'"{rule}"' in source:
        return

    # Restrict insertion to the final return in the standard Clash Verge template.
    target = re.search(r'(?m)^([ \t]*)return config;?[ \t]*\r?\n[ \t]*\}\s*\Z', source)
    if not target or not re.search(r'(?m)^function main\(config\b', source):
        print(f'Unrecognized Clash Verge script, leaving {script} unchanged.', file=sys.stderr)
        return

    newline = '\r\n' if '\r\n' in source else '\n'
    line = f"{target[1]}config.rules = ['{rule}', ...(config.rules || [])];{newline}"
    updated = source[: target.start()] + line + source[target.start() :]
    with tempfile.NamedTemporaryFile(dir=script.parent, delete=False) as output:
        temp = Path(output.name)
        output.write(updated.encode('utf-8'))
    try:
        shutil.copymode(script, temp)
        temp.replace(script)
    finally:
        temp.unlink(missing_ok=True)
    print('Added RustDesk direct rule. Reload the Clash Verge profile to apply.')


if __name__ == '__main__':
    deploy(global_script())
