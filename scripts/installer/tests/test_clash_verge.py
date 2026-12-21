"""Regression tests for the Dotter post-deploy hook."""

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.installer import clash_verge
from scripts.installer.clash_verge import deploy


RULE = 'DOMAIN,rs-ny.rustdesk.com,DIRECT'
RELAY = 'AND,((DOMAIN-SUFFIX,rustdesk.com),(DST-PORT,21117),(NETWORK,TCP)),DIRECT'
ACTIVE = f'rules:\n- {RELAY}\n- {RULE}\n- MATCH,Proxy\n'


@pytest.fixture
def script(tmp_path: Path) -> Path:
    """Keep both the global script and generated runtime inside the test directory."""
    path = tmp_path / 'profiles/Script.js'
    path.parent.mkdir()
    return path


@pytest.fixture
def activate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    """Simulate the Windows UI regenerating the current profile without touching a live proxy."""
    runtime = tmp_path / 'clash-verge.yaml'
    run = Mock(side_effect=lambda *a, **kw: runtime.write_text(ACTIVE, encoding='utf-8'))
    monkeypatch.setattr(clash_verge.sys, 'platform', 'win32')
    monkeypatch.setattr(clash_verge.subprocess, 'run', run)
    monkeypatch.setattr(clash_verge.time, 'sleep', Mock())
    return run


def test_deploy_preserves_script(script: Path, activate: Mock) -> None:
    """Retain existing rules, line endings and the script on subsequent deployments."""
    prefix = b"function main(config, profileName) {\r\n  config.rules = ['MATCH,Proxy'];\r\n"
    suffix = b'  return config;\r\n}\r\n'
    script.write_bytes(prefix + suffix)
    deploy(script)
    updated = script.read_bytes()
    assert updated == prefix + f"  config.rules = ['{RELAY}', '{RULE}', ...(config.rules || [])];\r\n".encode() + suffix
    deploy(script)
    assert script.read_bytes() == updated
    activate.assert_called_once()
    assert Path(activate.call_args.args[0][-1]).name == 'reactivate-clash-verge.ps1'


def test_upgrade_registration_only(script: Path, activate: Mock) -> None:
    """Retain the original prefix and add just the relay rule on an existing installation."""
    prefix = f"function main(config) {{\n  config.rules = ['{RULE}', ...(config.rules || [])];\n"
    suffix = '  return config;\n}\n'
    script.write_text(prefix + suffix, encoding='utf-8')
    deploy(script)
    deploy(script)
    expected = prefix + f"  config.rules = ['{RELAY}', ...(config.rules || [])];\n" + suffix
    assert script.read_text(encoding='utf-8') == expected
    activate.assert_called_once()


def test_skip_missing_or_unknown(script: Path, activate: Mock) -> None:
    """Never activate when the script is missing or cannot be patched."""
    deploy(script)
    assert not script.exists()
    source = 'function main(c) { return c; }'
    script.write_text(source, encoding='utf-8')
    deploy(script)
    assert script.read_text(encoding='utf-8') == source
    activate.assert_not_called()


@pytest.mark.parametrize('stale', [True, False])
def test_reactivate_existing_rule(script: Path, activate: Mock, tmp_path: Path, stale: bool) -> None:
    """A stale or unmatched runtime needs activation even when Script.js is already correct."""
    source = f'function main(config) {{\n  config.rules = ["{RULE}", "{RELAY}"];\n  return config;\n}}'
    script.write_text(source, encoding='utf-8')
    runtime = tmp_path / 'clash-verge.yaml'
    runtime.write_text(ACTIVE if stale else f'rules:\n- {RULE}\n- MATCH,Proxy\n', encoding='utf-8')
    if stale:
        os.utime(runtime, (1, 1))
    deploy(script)
    deploy(script)
    assert script.read_text(encoding='utf-8') == source
    activate.assert_called_once()


@pytest.mark.parametrize('failure', [subprocess.TimeoutExpired('powershell.exe', 15), OSError(), None])
def test_activation_unconfirmed(
    script: Path, activate: Mock, capsys: pytest.CaptureFixture[str], failure: Exception | None
) -> None:
    """Timeouts, missing tools and an unchanged runtime must not abort Dotter."""
    script.write_text('function main(config) {\n  return config;\n}', encoding='utf-8')
    activate.side_effect = failure
    deploy(script)
    assert RULE in script.read_text(encoding='utf-8')
    assert 'Reactivate Profiles' in capsys.readouterr().err


def test_non_windows(script: Path, activate: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    """Keep the manual fallback when Windows UI Automation is unavailable."""
    clash_verge.sys.platform = 'linux'
    script.write_text('function main(config) {\n  return config;\n}', encoding='utf-8')
    deploy(script)
    activate.assert_not_called()
    assert 'Reactivate Profiles' in capsys.readouterr().err
