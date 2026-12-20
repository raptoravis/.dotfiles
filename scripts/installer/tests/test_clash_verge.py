"""Regression tests for the Dotter post-deploy hook."""

from pathlib import Path

from scripts.installer.clash_verge import deploy


RULE = 'DOMAIN,rs-ny.rustdesk.com,DIRECT'


def test_deploy_preserves_script(tmp_path: Path) -> None:
    """Retain existing rules, line endings and the script on subsequent deployments."""
    script = tmp_path / 'Script.js'
    prefix = b"function main(config, profileName) {\r\n  config.rules = ['MATCH,Proxy'];\r\n"
    suffix = b'  return config;\r\n}\r\n'
    script.write_bytes(prefix + suffix)
    deploy(script)
    updated = script.read_bytes()
    assert updated == prefix + f"  config.rules = ['{RULE}', ...(config.rules || [])];\r\n".encode() + suffix
    deploy(script)
    assert script.read_bytes() == updated


def test_skip_existing_or_unknown(tmp_path: Path) -> None:
    """Leave missing, customized and already configured installations intact."""
    script = tmp_path / 'Script.js'
    deploy(script)
    assert not script.exists()
    for source in (
        'function main(c) { return c; }',
        f'function main(config) {{\n  config.rules = ["{RULE}"];\n  return config;\n}}',
    ):
        script.write_text(source, encoding='utf-8')
        deploy(script)
        assert script.read_text(encoding='utf-8') == source
