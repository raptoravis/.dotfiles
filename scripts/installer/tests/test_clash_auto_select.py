"""Exercise health, geolocation and failover decisions without touching the running proxy."""

import http.client
import json
import shutil
import ssl
import subprocess
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from scripts.installer import clash_auto_select as auto, clash_verge


def test_reject_unknown_and_cn_exits() -> None:
    """A fast node or a foreign-looking name cannot bypass actual exit-country validation."""
    for trace in [
        b'ip=8.8.8.8\nloc=CN\n', b'ip=8.8.8.8\nloc=XX\n', b'ip=8.8.8.8\n',
        b'ip=127.0.0.1\nloc=JP\n', b'ip=198.18.0.1\nloc=JP\n', b'loc=JP\n', b'<html>blocked</html>',
    ]:
        with pytest.raises(ValueError, match=r'Exit|address'):
            auto.parse_location(trace)
    assert auto.parse_location(b'ip=8.8.8.8\nloc=US\n') == ('8.8.8.8', 'US')
    assert auto.parse_location(b'ip=2606:4700:4700::1111\nloc=JP\n') == ('2606:4700:4700::1111', 'JP')


def test_probe_requires_two_tls_connections_and_geolocation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single lucky TLS handshake is insufficient for intermittent nodes."""
    controller = Mock()
    request = Mock(side_effect=[(b'', 90), (b'ip=8.8.8.8\nloc=JP\n', 80), ssl.SSLEOFError()])
    monkeypatch.setattr(auto, 'https_request', request)
    with pytest.raises(ssl.SSLEOFError):
        auto.probe(controller, 'Japan')
    controller.select.assert_called_once_with(auto.PROBE_GROUP, 'Japan')
    assert request.call_args_list == [
        call('github.com', '/', 'HEAD'), call('www.cloudflare.com', '/cdn-cgi/trace', 'GET'),
        call('github.com', '/', 'HEAD'),
    ]


def test_probe_rejects_cn_before_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject CN even when GitHub's first TLS request succeeds."""
    monkeypatch.setattr(auto, 'https_request', Mock(side_effect=[(b'', 1), (b'ip=8.8.8.8\nloc=CN', 1)]))
    with pytest.raises(ValueError, match='Exit country is CN'):
        auto.probe(Mock(), 'Mislabelled Singapore')


def test_https_probe_uses_own_listener_and_checks_certificate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore environment proxies and normal rules; preserve TLS certificate/hostname verification."""
    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection.getresponse.return_value.read.return_value = b''
    factory = Mock(return_value=connection)
    monkeypatch.setattr(http.client, 'HTTPSConnection', factory)
    monkeypatch.setenv('HTTPS_PROXY', 'http://bad-proxy.invalid:1')
    auto.https_request('github.com', '/', 'HEAD')
    assert factory.call_args.args == ('127.0.0.1', auto.PROBE_PORT)
    context = factory.call_args.kwargs['context']
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED
    connection.set_tunnel.assert_called_once_with('github.com', 443)
    connection.close.assert_called_once()


def test_drop_failed_current_before_testing_alternatives(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop using the broken exit immediately and only switch to a fully verified replacement."""
    controller = Mock()

    def probe(client, name):
        if name == 'bad-current':
            raise OSError('TLS failed')
        assert controller.select.call_args == call(auto.AUTO_GROUP, 'REJECT')
        return auto.Health(name, '8.8.8.8', 'JP', 100)

    monkeypatch.setattr(auto, 'probe', probe)
    healthy, rejected = auto.scan_candidates(controller, ['good', 'bad-current'], 'bad-current')
    assert [health.name for health in healthy] == ['good']
    assert rejected == {'bad-current': 'OSError'}
    assert controller.select.call_args_list == [call(auto.AUTO_GROUP, 'REJECT'), call(auto.AUTO_GROUP, 'good')]


def test_final_failure_tries_another_verified_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discard a winner that fails after the scan and recheck the next candidate."""
    controller = Mock()
    other = auto.Health('other', '8.8.8.8', 'US', 200)
    healthy = [auto.Health('fast', '8.8.8.8', 'JP', 90), other]
    monkeypatch.setattr(auto, 'probe', Mock(side_effect=[OSError(), other]))
    rejected = {}
    assert auto.verify_winner(controller, healthy, 'fast', rejected) == 'other'
    assert rejected == {'fast': 'Final verification failed'}
    assert healthy == [other]
    controller.select.assert_called_once_with(auto.AUTO_GROUP, 'REJECT')


def test_failed_exits_remain_quarantined_after_restart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A temporarily lucky handshake must not immediately restore a recently failed exit."""
    monkeypatch.setattr(auto.time, 'time', Mock(return_value=100))
    (tmp_path / 'auto-select-status.json').write_text(
        json.dumps({'retry_after': {'bad': 600, 'expired': 99}}), encoding='utf-8'
    )
    quarantine = auto.read_quarantine(tmp_path)
    assert quarantine == {'bad': 600}
    probe = Mock()
    monkeypatch.setattr(auto, 'probe', probe)
    controller = Mock()
    healthy, rejected = auto.scan_candidates(controller, ['bad'], 'bad', quarantine)
    assert not healthy
    assert rejected == {'bad': 'Cooling down after failed validation'}
    probe.assert_not_called()
    controller.select.assert_called_once_with(auto.AUTO_GROUP, 'REJECT')


def test_choose_only_fresh_healthy_nodes() -> None:
    """Use hysteresis for healthy nodes only and reject when nothing passed."""
    fast = auto.Health('fast', '8.8.8.8', 'JP', 100)
    near = auto.Health('near', '8.8.8.8', 'US', 140)
    slow = auto.Health('slow', '8.8.8.8', 'US', 160)
    assert auto.choose([fast, near], 'near') == 'near'
    assert auto.choose([fast, slow], 'slow') == 'fast'
    assert auto.choose([fast], 'failed-current') == 'fast'
    assert auto.choose([], 'previously-good') == 'REJECT'


def test_failed_retest_renews_cooldown_when_deadline_expires_during_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A new failure must start a fresh cooldown even if the scan began with an unexpired old one."""
    clock = Mock(return_value=100)
    monkeypatch.setattr(auto.time, 'time', clock)
    (tmp_path / 'auto-select-status.json').write_text(
        json.dumps({'retry_after': {'bad': 105}}), encoding='utf-8'
    )
    controller = Mock()
    controller.proxies.return_value = {
        auto.AUTO_GROUP: {'type': 'Selector', 'all': ['REJECT', 'good', 'bad'], 'now': 'good'},
        auto.PROBE_GROUP: {'type': 'Selector'},
    }
    monkeypatch.setattr(auto, 'Controller', Mock(return_value=controller))

    def probe(client, name):
        clock.return_value = 110
        if name == 'bad':
            raise OSError('Failed again after the old cooldown expired')
        return auto.Health(name, '8.8.8.8', 'JP', 100)

    monkeypatch.setattr(auto, 'probe', probe)
    report = auto.check_once(tmp_path)
    assert report['selected'] == 'good'
    assert report['excluded'] == {'bad': 'OSError'}
    assert report['retry_after'] == {'bad': 110 + auto.COOLDOWN}


@pytest.mark.parametrize('candidates', [[], ['broken']])
def test_no_fallback_to_unverified_nodes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, candidates: list[str]
) -> None:
    """Neither an empty candidate list nor an outage may restore unfiltered nodes or DIRECT."""
    controller = Mock()
    controller.proxies.return_value = {
        auto.AUTO_GROUP: {'type': 'Selector', 'all': ['REJECT', *candidates], 'now': 'broken'},
        auto.PROBE_GROUP: {'type': 'Selector'},
    }
    monkeypatch.setattr(auto, 'Controller', Mock(return_value=controller))
    monkeypatch.setattr(auto, 'probe', Mock(side_effect=OSError()))
    report = auto.check_once(tmp_path)
    assert report['selected'] == 'REJECT'
    assert report['healthy'] == []
    assert all(item.args[1] == 'REJECT' for item in controller.select.call_args_list)
    assert controller.select.call_args == call(auto.PROBE_GROUP, 'REJECT')
    assert json.loads((tmp_path / 'auto-select-status.json').read_text(encoding='utf-8')) == report


def test_geolocation_filter_preserves_main_selector_choices() -> None:
    """Enabling the watchdog must not overwrite unrelated application-specific selectors."""
    controller = Mock()
    auto.activate_main_selector(controller, {
        '🔰 选择节点': {'type': 'Selector', 'all': [auto.AUTO_GROUP]},
        'OneDrive': {'type': 'Selector', 'all': [auto.AUTO_GROUP]},
        'GLOBAL': {'type': 'Selector', 'all': [auto.AUTO_GROUP]},
    })
    controller.select.assert_called_once_with('🔰 选择节点', auto.AUTO_GROUP)


def test_upgrade_legacy_script_and_preserve_custom_rules() -> None:
    """Replace the old HTTP-only setup and keep existing process/DNS/TUN rules intact."""
    source = (
        'function main(config) {\n'
        f'  const groupName = "{auto.AUTO_GROUP}";\n'
        '  const oldGroup = {url: "http://gstatic.com"};\n'
        '  // 追加自定义进程规则到规则列表开头\n'
        '  config.rules = ["PROCESS-NAME,example.exe,DIRECT"];\n'
        '  return config;\n}\n'
    )
    updated = clash_verge._ensure_auto_selection(source, '  ', '\n')
    assert 'http://gstatic.com' not in updated
    assert 'PROCESS-NAME,example.exe,DIRECT' in updated
    assert clash_verge._ensure_auto_selection(updated, '  ', '\n') == updated


def test_generated_groups_do_not_fallback_when_empty() -> None:
    """Execute the actual JS with an empty whitelist and provider-only selectors."""
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js unavailable')
    block = clash_verge.AUTO_SELECTION.read_text(encoding='utf-8')
    source = (
        'function main(config) {\n' + block + '\nreturn config; }\n'
        'console.log(JSON.stringify(main({proxies: [{name: "免费 日本"}, {name: "中国"}],'
        '"proxy-groups": [{name: "PROXY", type: "select", use: ["provider"]}]})));'
    )
    result = subprocess.run([node, '-e', source], capture_output=True, text=True, check=True)  # noqa: S603
    config = json.loads(result.stdout)
    group = next(group for group in config['proxy-groups'] if group['name'] == auto.AUTO_GROUP)
    assert group['type'] == 'select'
    assert group['proxies'] == ['REJECT']
    assert config['listeners'][0]['proxy'] == auto.PROBE_GROUP
    assert config['listeners'][0]['listen'] == '127.0.0.1'


def test_yaml_credentials_are_parsed_without_exporting_them() -> None:
    """Respect quoted strings and empty scalars without accidentally reading the next key."""
    assert auto.yaml_scalar('secret: "a\\nb"\nmode: rule\n', 'secret') == 'a\nb'
    assert auto.yaml_scalar("secret: ''\nmode: rule\n", 'secret') == ''
    assert auto.yaml_scalar('external-controller:\nmode: rule\n', 'external-controller') == ''
