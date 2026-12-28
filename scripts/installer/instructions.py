"""Idempotent global agent instruction policy management across all coding agents."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .context import InstallContext
from .shell import run_cmd


_OMP_PROFILE_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
_WINDOWS_RESERVED_RE = re.compile(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)', re.IGNORECASE)
_TRAILING_NEWLINES_RE = re.compile(r'(?:\r?\n)+$')
_LEADING_NEWLINES_RE = re.compile(r'^(?:\r?\n)+')

POLICIES: tuple[str, ...] = (
    (
        '<!-- DOTFILES:GENERAL:START -->\n'
        '# general\n\n'
        '## 沟通\n\n'
        '- 面向用户的叙述默认使用简体中文；代码、命令、配置键、API 名称和技术标识保持英文。\n'  # noqa: RUF001
        '- 先给结论与影响，再给行动、待决策和必要证据；没有对应内容就省略。\n'  # noqa: RUF001
        '- 默认使用简洁、连贯的段落；只有并列、步骤或比较确实更清楚时才使用列表或表格。\n'  # noqa: RUF001
        '- 明确区分确定事实、合理判断和未知信息；只保留有助于理解结论、判断风险或复现结果的技术细节。\n'  # noqa: RUF001
        '<!-- DOTFILES:GENERAL:END -->'
    ),
    (
        '<!-- DOTFILES:REAL-BROWSER:START -->\n'
        '## 真实浏览器\n\n'
        '- 当用户要求使用真实浏览器时，优先使用 `ego-browser`。\n'  # noqa: RUF001
        '<!-- DOTFILES:REAL-BROWSER:END -->'
    ),
)


def _build_removed_policy_pattern(name: str) -> re.Pattern[str]:
    escaped = re.escape(name)
    start = rf'<!-- DOTFILES:{escaped}:START -->'
    end = rf'<!-- DOTFILES:{escaped}:END -->'
    return re.compile(rf'^[ \t]*{start}(?:(?!{start}).)*?{end}[ \t]*(?=\r?$)', re.DOTALL | re.MULTILINE)


REMOVED_POLICY_NAMES: tuple[str, ...] = ('GIT-AUTHORIZATION',)
_REMOVED_POLICY_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    _build_removed_policy_pattern(name) for name in REMOVED_POLICY_NAMES
)


def _strip_removed_policies(text: str) -> str:
    """Remove retired managed policy blocks while preserving surrounding user content and line endings."""
    bom = '\ufeff' if text.startswith('\ufeff') else ''
    body = text[len(bom) :]
    changed = False
    for pattern in _REMOVED_POLICY_PATTERNS:
        while True:
            match = pattern.search(body)
            if match is None:
                break
            changed = True
            before = body[: match.start()]
            after = body[match.end() :]
            eol = '\r\n' if ('\r\n' in match.group(0) or '\r\n' in before or '\r\n' in after) else '\n'

            trailing = _TRAILING_NEWLINES_RE.search(before)
            leading = _LEADING_NEWLINES_RE.search(after)
            n_before = trailing.group(0).count('\n') if trailing else 0
            n_after = leading.group(0).count('\n') if leading else 0
            before_stripped = before[: trailing.start()] if trailing else before
            after_stripped = after[leading.end() :] if leading else after

            if not before_stripped and not after_stripped:
                body = ''
            elif not before_stripped:
                body = after_stripped
            elif not after_stripped:
                body = before_stripped + (eol if (n_before or n_after) else '')
            else:
                sep = eol * min(2, max(n_before, n_after)) if (n_before or n_after) else ''
                body = f'{before_stripped}{sep}{after_stripped}'
    if not changed:
        return text
    return f'{bom}{body}' if body else ''


def _resolve_omp_dir(home: Path, env: dict[str, str], resolved_omp_dir: Path | str | None) -> Path:
    if resolved_omp_dir:
        return Path(resolved_omp_dir)
    omp_root = home / (env.get('PI_CONFIG_DIR') or '.omp')
    # Preserve JS nullish-coalescing semantics: OMP_PROFILE="" overrides PI_PROFILE.
    raw_profile = env['OMP_PROFILE'] if 'OMP_PROFILE' in env else env.get('PI_PROFILE', '')
    profile = raw_profile.strip()
    if profile and profile != 'default':
        if not _OMP_PROFILE_RE.match(profile) or profile.endswith('.') or _WINDOWS_RESERVED_RE.match(profile):
            raise ValueError(f'Invalid OMP profile: {profile}')
        return omp_root / 'profiles' / profile / 'agent'
    custom_dir = env.get('PI_CODING_AGENT_DIR')
    return Path(custom_dir) if custom_dir else (omp_root / 'agent')


def instruction_files(
    home: Path | None = None, env: dict[str, str] | None = None, resolved_omp_dir: Path | str | None = None
) -> list[Path]:
    """Return deduplicated global instruction file paths for all supported coding agents."""
    base_home = home if home is not None else Path.home()
    environ = env if env is not None else dict(os.environ)
    omp_dir = _resolve_omp_dir(base_home, environ, resolved_omp_dir)
    raw = [
        Path(environ.get('CODEX_HOME') or (base_home / '.codex')) / 'AGENTS.md',
        Path(environ.get('CLAUDE_CONFIG_DIR') or (base_home / '.claude')) / 'CLAUDE.md',
        Path(environ.get('DSH_HOME') or (base_home / '.dsh')) / 'AGENTS.md',
        Path(environ.get('DSH_AGENTS_HOME') or (base_home / '.agents')) / 'AGENTS.md',
        Path(environ.get('GROK_HOME') or (base_home / '.grok')) / 'AGENTS.md',
        Path(environ.get('XDG_CONFIG_HOME') or (base_home / '.config')) / 'opencode' / 'AGENTS.md',
        omp_dir / 'AGENTS.md',
    ]
    seen: set[Path] = set()
    result: list[Path] = []
    for path in raw:
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def install_instructions(files: list[Path]) -> None:
    """Remove retired managed policy blocks and append missing ones without altering other text."""
    for file_path in files:
        exists = file_path.exists()
        if not exists and file_path.is_symlink():
            # Clean up dangling legacy dotter symlink before writing fresh file.
            file_path.unlink()
        existing = file_path.read_bytes().decode('utf-8') if exists else ''
        cleaned = _strip_removed_policies(existing)
        normalized = cleaned.replace('\r\n', '\n')
        missing = [policy for policy in POLICIES if policy not in normalized]
        if cleaned == existing and not missing:
            continue
        file_path.parent.mkdir(parents=True, exist_ok=True)
        if cleaned != existing:
            separator = ('\n' if cleaned.endswith('\n') else '\n\n') if (missing and cleaned) else ''
            payload = (f'{separator}' + '\n\n'.join(missing) + '\n') if missing else ''
            file_path.write_bytes(f'{cleaned}{payload}'.encode())
        else:
            separator = ('\n' if existing.endswith('\n') else '\n\n') if existing else ''
            payload = f'{separator}' + '\n\n'.join(missing) + '\n'
            with file_path.open('a', encoding='utf-8', newline='') as handle:
                handle.write(payload)


def install_all_agent_instructions(ctx: InstallContext) -> bool:
    """Resolve OMP config dir if `omp` is available and update all global agent instruction files."""
    resolved_omp: Path | None = None
    res = run_cmd(['omp', 'config', 'path'], ctx, timeout=10)
    if res.ok:
        candidate = Path(res.stdout.strip())
        if candidate.is_absolute():
            resolved_omp = candidate
    try:
        files = instruction_files(ctx.home, ctx.env, resolved_omp)
        install_instructions(files)
    except (OSError, ValueError) as exc:
        ctx.warn(f'  global agent instructions update failed: {exc}')
        return False
    return True
