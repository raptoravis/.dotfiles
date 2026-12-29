"""Install RustDesk and Tailscale direct rules and reactivate stale Clash Verge Rev profiles."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


RULES = Path(__file__).resolve().parents[2] / 'common/clash-verge/rustdesk.yaml'
TAILSCALE = Path(__file__).resolve().parents[2] / 'common/clash-verge/tailscale.yaml'
TAILSCALE_BEGIN = '// BEGIN managed tailscale'
TAILSCALE_END = '// END managed tailscale'
AUTO_SELECTION = RULES.with_name('auto-select.js')
AUTO_GROUP = '⚡ 低延迟精选(脚本)'

_RUSTDESK_RULE_RE = re.compile(r'(?:DOMAIN|AND),[a-zA-Z0-9.,()-]+,DIRECT')
_TAILSCALE_RULE_RE = re.compile(
    r'(?:PROCESS-NAME|IP-CIDR|IP-CIDR6|DOMAIN|DOMAIN-SUFFIX),[a-zA-Z0-9.:/_-]+,DIRECT(?:,no-resolve)?'
)
_FAKE_IP_RE = re.compile(r'[a-zA-Z0-9.*+_-]+')
_CIDR_RE = re.compile(r'[0-9a-fA-F.:]+/[0-9]+')
_MANAGED_BLOCK_RE = re.compile(
    rf'(?m)^[ \t]*{re.escape(TAILSCALE_BEGIN)}\r?\n.*?^[ \t]*{re.escape(TAILSCALE_END)}[ \t]*\r?\n',
    re.DOTALL,
)


@dataclass(frozen=True)
class ManagedConfig:
    """Validated Clash Verge direct rules, DNS filters and TUN exclusions."""

    rules: list[str]
    fake_ip_filters: list[str]
    route_excludes: list[str]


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


def _load_sections(path: Path) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw in path.read_text(encoding='utf-8').splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if not raw.startswith(' ') and stripped.endswith(':'):
            current = stripped[:-1]
            sections.setdefault(current, [])
        elif current is not None and raw.startswith('  - '):
            sections[current].append(raw[4:].strip())
    return sections


def _validate(items: list[str], pattern: re.Pattern[str], label: str, source: Path) -> list[str]:
    if not items or any(not pattern.fullmatch(item) for item in items):
        raise ValueError(f'Invalid {label} in {source}')
    return items


def _load_config() -> ManagedConfig:
    rustdesk_rules = _validate(
        re.findall(r'^  - (.+)$', RULES.read_text(encoding='utf-8'), re.MULTILINE),
        _RUSTDESK_RULE_RE,
        'RustDesk direct rules',
        RULES,
    )
    tailscale = _load_sections(TAILSCALE)
    tailscale_rules = _validate(tailscale.get('rules', []), _TAILSCALE_RULE_RE, 'Tailscale direct rules', TAILSCALE)
    fake_ip_filters = _validate(
        tailscale.get('fake-ip-filter', []), _FAKE_IP_RE, 'Tailscale fake-ip-filter entries', TAILSCALE
    )
    route_excludes = _validate(
        tailscale.get('route-exclude-address', []), _CIDR_RE, 'Tailscale route-exclude-address entries', TAILSCALE
    )
    return ManagedConfig(
        rules=[*rustdesk_rules, *tailscale_rules],
        fake_ip_filters=fake_ip_filters,
        route_excludes=route_excludes,
    )


def _js_strings(items: list[str]) -> str:
    return ', '.join(f"'{item}'" for item in items)


def _tailscale_block(indent: str, newline: str, config: ManagedConfig) -> str:
    filters = _js_strings(config.fake_ip_filters)
    routes = _js_strings(config.route_excludes)
    lines = [
        f'{indent}{TAILSCALE_BEGIN}',
        f'{indent}config.dns = config.dns || {{}};',
        f"{indent}config.dns['fake-ip-filter'] = [...new Set([...(Array.isArray(config.dns['fake-ip-filter']) ? config.dns['fake-ip-filter'] : []), {filters}])];",
        f'{indent}config.tun = config.tun || {{}};',
        f"{indent}config.tun['route-exclude-address'] = [...new Set([...(Array.isArray(config.tun['route-exclude-address']) ? config.tun['route-exclude-address'] : []), {routes}])];",
        f'{indent}{TAILSCALE_END}',
    ]
    return newline.join(lines) + newline


def _write_atomic(script: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(dir=script.parent, delete=False) as output:
        temp = Path(output.name)
        output.write(content.encode('utf-8'))
    try:
        shutil.copymode(script, temp)
        temp.replace(script)
    finally:
        temp.unlink(missing_ok=True)


def _ensure_config(script: Path, config: ManagedConfig) -> bool:
    """Prepend missing direct rules and sync the managed Tailscale DNS/TUN block."""
    source = script.read_bytes().decode('utf-8')
    # Restrict edits to the standard Clash Verge script template.
    target = re.search(r'(?m)^([ \t]*)return config;?[ \t]*\r?\n[ \t]*\}\s*\Z', source)
    if not target or not re.search(r'(?m)^function main\(config\b', source):
        print(f'Unrecognized Clash Verge script, leaving {script} unchanged.', file=sys.stderr)
        return False

    newline = '\r\n' if '\r\n' in source else '\n'
    indent = target[1]
    updated = source

    if AUTO_GROUP in source:
        updated = _ensure_auto_selection(updated, indent, newline)

    block = _tailscale_block(indent, newline, config)
    existing_block = _MANAGED_BLOCK_RE.search(updated)
    if existing_block:
        updated = updated[: existing_block.start()] + block + updated[existing_block.end() :]
    else:
        return_match = re.search(r'(?m)^([ \t]*)return config;?[ \t]*\r?\n[ \t]*\}\s*\Z', updated)
        assert return_match is not None
        updated = updated[: return_match.start()] + block + updated[return_match.start() :]

    missing = [rule for rule in config.rules if f"'{rule}'" not in updated and f'"{rule}"' not in updated]
    if missing:
        anchor = _MANAGED_BLOCK_RE.search(updated)
        assert anchor is not None
        line = f'{indent}config.rules = [{_js_strings(missing)}, ...(config.rules || [])];{newline}'
        updated = updated[: anchor.start()] + line + updated[anchor.start() :]

    if updated == source:
        return True

    _write_atomic(script, updated)
    print(f'Updated Clash Verge global script ({len(missing)} rule(s) added, Tailscale DNS/TUN synced).')
    return True


def _ensure_auto_selection(source: str, indent: str, newline: str) -> str:
    """Upgrade the existing automatic group without changing unrelated profile customizations."""
    block = newline.join(indent + line[2:] for line in AUTO_SELECTION.read_text(encoding='utf-8').splitlines())
    block += newline
    managed = re.search(
        r'(?m)^[ \t]*// BEGIN managed auto selection\r?\n.*?^[ \t]*// END managed auto selection[^\S\r\n]*\r?\n',
        source,
        re.DOTALL,
    )
    if managed:
        return source[: managed.start()] + block + source[managed.end() :]

    # Migrate the old host script's complete group setup, retaining its custom rules below.
    legacy = re.search(
        r'(?m)^[ \t]*const groupName = [^\r\n]+低延迟精选\(脚本\)[^\r\n]+;\r?\n.*?(?=^[ \t]*// 追加自定义进程规则)',
        source,
        re.DOTALL,
    )
    if legacy:
        return source[: legacy.start()] + block + newline + source[legacy.end() :]

    anchor = re.search(r'(?m)^[ \t]*return config;?[^\S\r\n]*\r?\n[ \t]*\}\s*\Z', source)
    assert anchor is not None
    return source[: anchor.start()] + block + source[anchor.start() :]


def _format_yaml_item(item: str) -> str:
    return f"'{item}'" if ':' in item else item


def _ensure_tun_config(clash_config: Path, route_excludes: list[str]) -> bool:
    """Append missing Tailscale CIDRs to Clash Verge's tun.route-exclude-address in config.yaml."""
    if not clash_config.is_file():
        return False

    source = clash_config.read_bytes().decode('utf-8')
    newline = '\r\n' if '\r\n' in source else '\n'
    lines = source.splitlines()
    existing = set(_yaml_list(lines, 'tun', 'route-exclude-address'))
    missing = [item for item in route_excludes if item not in existing]
    if not missing:
        return False

    bounds = _tun_section_bounds(lines)
    if bounds is None:
        return False
    tun_start, tun_end = bounds

    updated_lines = _insert_tun_excludes(lines, tun_start, tun_end, missing)
    updated = newline.join(updated_lines) + (newline if source.endswith(('\n', '\r\n')) else '')
    _write_atomic(clash_config, updated)
    print(f'Added {len(missing)} Tailscale TUN route exclusion(s) to {clash_config.name}.')
    return True


def _tun_section_bounds(lines: list[str]) -> tuple[int, int] | None:
    start: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        if indent == 0 and not stripped.startswith('- '):
            if start is not None:
                return start, idx
            if stripped == 'tun:':
                start = idx
    return (start, len(lines)) if start is not None else None


def _insert_tun_excludes(lines: list[str], tun_start: int, tun_end: int, missing: list[str]) -> list[str]:
    result = list(lines)
    key_idx: int | None = None
    key_indent = 2
    for idx in range(tun_start + 1, tun_end):
        stripped = result[idx].strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(result[idx]) - len(result[idx].lstrip(' '))
        if indent > 0 and stripped in {'route-exclude-address:', 'route-exclude-address: []'}:
            key_idx = idx
            key_indent = indent
            break

    if key_idx is None:
        new_lines = [
            f'{" " * key_indent}route-exclude-address:',
            *(f'{" " * key_indent}- {_format_yaml_item(item)}' for item in missing),
        ]
        result[tun_end:tun_end] = new_lines
        return result

    if result[key_idx].strip() == 'route-exclude-address: []':
        result[key_idx] = f'{" " * key_indent}route-exclude-address:'

    insert_at = key_idx + 1
    item_indent = key_indent
    while insert_at < tun_end:
        line = result[insert_at]
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            insert_at += 1
            continue
        indent = len(line) - len(line.lstrip(' '))
        if indent < key_indent or (indent == key_indent and not stripped.startswith('- ')):
            break
        if stripped.startswith('- '):
            item_indent = indent
        insert_at += 1

    new_lines = [f'{" " * item_indent}- {_format_yaml_item(item)}' for item in missing]
    result[insert_at:insert_at] = new_lines
    return result


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _section_lines(lines: list[str], section: str) -> list[str]:
    result: list[str] = []
    in_section = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        if indent == 0 and not stripped.startswith('- '):
            if in_section:
                break
            in_section = stripped == f'{section}:'
            continue
        if in_section:
            result.append(line)
    return result


def _yaml_list(lines: list[str], section: str, key: str | None = None) -> list[str]:
    body = _section_lines(lines, section)
    if key is None:
        return [_unquote(line.lstrip()[2:].strip()) for line in body if line.lstrip().startswith('- ')]

    items: list[str] = []
    key_indent: int | None = None
    for line in body:
        indent = len(line) - len(line.lstrip(' '))
        stripped = line.lstrip()
        if key_indent is None:
            if stripped == f'{key}:':
                key_indent = indent
            continue
        if indent < key_indent or (indent == key_indent and not stripped.startswith('- ')):
            break
        if stripped.startswith('- '):
            items.append(_unquote(stripped[2:].strip()))
    return items


def _rules_and_dns_applied(runtime: Path, script: Path, config: ManagedConfig) -> bool:
    try:
        if runtime.stat().st_mtime_ns < script.stat().st_mtime_ns:
            return False
        lines = runtime.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return False
    top_rules = _yaml_list(lines, 'rules')[: len(config.rules)]
    if set(top_rules) != set(config.rules):
        return False
    return set(config.fake_ip_filters) <= set(_yaml_list(lines, 'dns', 'fake-ip-filter'))


def _applied(runtime: Path, script: Path, config: ManagedConfig) -> bool:
    # Clash Verge regenerates this file from Script.js and config.yaml when it reactivates the current profile.
    if not _rules_and_dns_applied(runtime, script, config):
        return False
    clash_config = script.parent.parent / 'config.yaml'
    if clash_config.is_file() and runtime.stat().st_mtime_ns < clash_config.stat().st_mtime_ns:
        return False
    lines = runtime.read_text(encoding='utf-8').splitlines()
    return set(config.route_excludes) <= set(_yaml_list(lines, 'tun', 'route-exclude-address'))


def _reactivate(script: Path, config: ManagedConfig) -> None:
    runtime = script.parent.parent / 'clash-verge.yaml'
    try:
        if _applied(runtime, script, config):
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
                if _applied(runtime, script, config):
                    print('Clash Verge runtime config updated with RustDesk and Tailscale rules.')
                    return
                time.sleep(0.25)
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f'Clash Verge: {exc}', file=sys.stderr)
    if _rules_and_dns_applied(runtime, script, config):
        print(
            'Clash Verge rules and DNS filters are active; restart Clash Verge to reload TUN route exclusions from config.yaml.',
            file=sys.stderr,
        )
        return
    print(
        'Clash Verge rules not confirmed. Open Clash Verge > Profiles > Reactivate Profiles.',
        file=sys.stderr,
    )


def deploy(script: Path) -> None:
    """Retry activation even if an earlier deployment already installed the rules."""
    if not script.is_file():
        print('Clash Verge global script not initialized, skipping RustDesk and Tailscale rules.')
        return

    config = _load_config()
    if _ensure_config(script.resolve(), config):
        _ensure_tun_config(script.parent.parent / 'config.yaml', config.route_excludes)
        _reactivate(script, config)


if __name__ == '__main__':
    deploy(global_script())
