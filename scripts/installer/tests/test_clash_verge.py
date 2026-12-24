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
TAILSCALE_RULES = [
    'PROCESS-NAME,tailscaled.exe,DIRECT',
    'PROCESS-NAME,tailscale-ipn.exe,DIRECT',
    'PROCESS-NAME,tailscale.exe,DIRECT',
    'PROCESS-NAME,tailscaled,DIRECT',
    'PROCESS-NAME,Tailscale,DIRECT',
    'PROCESS-NAME,IPNExtension,DIRECT',
    'PROCESS-NAME,tailscale,DIRECT',
    'IP-CIDR,100.64.0.0/10,DIRECT,no-resolve',
    'IP-CIDR6,fd7a:115c:a1e0::/48,DIRECT,no-resolve',
]
ALL_RULES = [RELAY, RULE, *TAILSCALE_RULES]
FAKE_IP_FILTERS = ['+.tailscale.com', '+.tailscale.io', '+.ts.net']
ROUTE_EXCLUDES = ['100.64.0.0/10', 'fd7a:115c:a1e0::/48']


def _active_yaml(
    *,
    rules: list[str] | None = None,
    fake_ip: list[str] | None = None,
    routes: list[str] | None = None,
    quoted_ipv6: bool = True,
) -> str:
    rule_lines = '\n'.join(f'- {rule}' for rule in (ALL_RULES if rules is None else rules))
    filter_lines = '\n'.join(f'  - {item}' for item in (FAKE_IP_FILTERS if fake_ip is None else fake_ip))
    route_items = ROUTE_EXCLUDES if routes is None else routes
    route_lines = '\n'.join(
        f"  - '{item}'" if quoted_ipv6 and ':' in item else f'  - {item}' for item in route_items
    )
    return (
        'dns:\n'
        '  enable: true\n'
        '  fake-ip-filter:\n'
        '  - +.argotunnel.com\n'
        f'{filter_lines}\n'
        'tun:\n'
        '  enable: true\n'
        '  route-exclude-address:\n'
        '  - 198.41.192.167/32\n'
        f'{route_lines}\n'
        'rules:\n'
        f'{rule_lines}\n'
        '- MATCH,Proxy\n'
    )


ACTIVE = _active_yaml()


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
    expected_rules = ', '.join(f"'{rule}'" for rule in ALL_RULES)
    expected_block = clash_verge._tailscale_block('  ', '\r\n', clash_verge._load_config())
    assert updated == (
        prefix
        + f'  config.rules = [{expected_rules}, ...(config.rules || [])];\r\n'.encode()
        + expected_block.encode()
        + suffix
    )
    deploy(script)
    assert script.read_bytes() == updated
    activate.assert_called_once()
    assert Path(activate.call_args.args[0][-1]).name == 'reactivate-clash-verge.ps1'


def test_upgrade_registration_only(script: Path, activate: Mock) -> None:
    """Retain the original prefix and add only missing RustDesk and Tailscale settings."""
    prefix = f"function main(config) {{\n  config.rules = ['{RULE}', ...(config.rules || [])];\n"
    suffix = '  return config;\n}\n'
    script.write_text(prefix + suffix, encoding='utf-8')
    deploy(script)
    deploy(script)
    missing_rules = ', '.join(f"'{rule}'" for rule in [RELAY, *TAILSCALE_RULES])
    expected_block = clash_verge._tailscale_block('  ', '\n', clash_verge._load_config())
    expected = prefix + f'  config.rules = [{missing_rules}, ...(config.rules || [])];\n' + expected_block + suffix
    assert script.read_text(encoding='utf-8') == expected
    activate.assert_called_once()


def test_update_existing_managed_tailscale_block(script: Path, activate: Mock) -> None:
    """Replace an outdated managed Tailscale block in place without duplicating rules."""
    rules_line = ', '.join(f"'{rule}'" for rule in ALL_RULES)
    source = (
        'function main(config) {\n'
        f'  config.rules = [{rules_line}, ...(config.rules || [])];\n'
        '  // BEGIN managed tailscale\n'
        '  config.dns = config.dns || {};\n'
        '  // END managed tailscale\n'
        '  return config;\n'
        '}\n'
    )
    script.write_text(source, encoding='utf-8')
    deploy(script)
    content = script.read_text(encoding='utf-8')
    assert content.count('// BEGIN managed tailscale') == 1
    assert '+.tailscale.com' in content
    assert '100.64.0.0/10' in content
    assert content.count('PROCESS-NAME,tailscaled.exe,DIRECT') == 1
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


@pytest.mark.parametrize(
    ('stale', 'runtime_text'),
    [
        (True, ACTIVE),
        (False, _active_yaml(rules=[RULE])),
        (False, _active_yaml(fake_ip=[])),
        (False, _active_yaml(routes=['100.64.0.0/10'])),
    ],
)
def test_reactivate_existing_rule(
    script: Path, activate: Mock, tmp_path: Path, stale: bool, runtime_text: str
) -> None:
    """A stale or incomplete runtime needs activation even when Script.js is already correct."""
    rules_line = ', '.join(f'"{rule}"' for rule in ALL_RULES)
    block = clash_verge._tailscale_block('  ', '\n', clash_verge._load_config())
    source = f'function main(config) {{\n  config.rules = [{rules_line}];\n{block}  return config;\n}}'
    script.write_text(source, encoding='utf-8')
    runtime = tmp_path / 'clash-verge.yaml'
    runtime.write_text(runtime_text, encoding='utf-8')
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
    content = script.read_text(encoding='utf-8')
    assert RULE in content
    assert 'PROCESS-NAME,tailscaled.exe,DIRECT' in content
    assert 'Reactivate Profiles' in capsys.readouterr().err


def test_non_windows(script: Path, activate: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    """Keep the manual fallback when Windows UI Automation is unavailable."""
    clash_verge.sys.platform = 'linux'
    script.write_text('function main(config) {\n  return config;\n}', encoding='utf-8')
    deploy(script)
    activate.assert_not_called()
    assert 'Reactivate Profiles' in capsys.readouterr().err


@pytest.mark.parametrize(
    ('initial_tun', 'expected_present'),
    [
        (
            'tun:\n  enable: true\n  route-exclude-address:\n  - 198.41.192.167/32\n  stack: gvisor\n',
            ['  - 198.41.192.167/32', '  - 100.64.0.0/10', "  - 'fd7a:115c:a1e0::/48'"],
        ),
        (
            'tun:\n  enable: true\n  route-exclude-address: []\n  stack: gvisor\n',
            ['  route-exclude-address:', '  - 100.64.0.0/10', "  - 'fd7a:115c:a1e0::/48'"],
        ),
        (
            'tun:\n  enable: true\n  stack: gvisor\n',
            ['  route-exclude-address:', '  - 100.64.0.0/10', "  - 'fd7a:115c:a1e0::/48'"],
        ),
    ],
)
def test_sync_tun_config_yaml(
    script: Path, activate: Mock, tmp_path: Path, initial_tun: str, expected_present: list[str]
) -> None:
    """Sync Tailscale route exclusions into Clash Verge's config.yaml so TUN overrides keep them."""
    clash_config = tmp_path / 'config.yaml'
    clash_config.write_text(f'mixed-port: 7890\n{initial_tun}unified-delay: true\n', encoding='utf-8')
    script.write_text('function main(config) {\n  return config;\n}\n', encoding='utf-8')
    deploy(script)
    updated = clash_config.read_text(encoding='utf-8')
    for expected_line in expected_present:
        assert expected_line in updated
    assert 'unified-delay: true' in updated
    deploy(script)
    assert clash_config.read_text(encoding='utf-8') == updated
    activate.assert_called_once()


def test_tun_restart_notice_when_rules_and_dns_applied(
    script: Path, activate: Mock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report clearly when rules/DNS applied but cached config.yaml needs a Clash Verge restart."""
    runtime = tmp_path / 'clash-verge.yaml'
    activate.side_effect = lambda *a, **kw: runtime.write_text(_active_yaml(routes=[]), encoding='utf-8')
    script.write_text('function main(config) {\n  return config;\n}\n', encoding='utf-8')
    deploy(script)
    err = capsys.readouterr().err
    assert 'restart Clash Verge' in err
    assert 'Reactivate Profiles' not in err
