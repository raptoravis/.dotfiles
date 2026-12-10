"""Tests for strict SemVer, native, and Grok version parsing and comparison."""

from __future__ import annotations

import pytest

from scripts.installer.semver import (
    compare_loose_versions,
    compare_versions,
    extract_grok_version,
    parse_grok_version,
    parse_native_version,
    parse_semver,
    semver_lt,
)


@pytest.mark.parametrize(
    ('left', 'right', 'expected'),
    [
        ('1.2.3', '1.2.3', 0),
        ('2.0.0', '1.2.3', 1),
        ('1.2.3', '2.0.0', -1),
        ('1.0.0-rc.2', '1.0.0-rc.10', -1),
        ('1.0.0-beta.9', '1.0.0-beta.10', -1),
        ('1.0.0-alpha', '1.0.0', -1),
        ('1.0.0', '1.0.0-rc.1', 1),
        ('1.0.0-beta', '1.0.0-alpha', 1),
        ('1.0.0-beta-a', '1.0.0-beta-b', -1),
        ('v1.2.3+build.1', '1.2.3+build.2', 0),
        ('1.2', '1.2.3', None),
        ('1.0.0-01', '1.0.0', None),
        ('01.0.0', '1.0.0', None),
        ('invalid', '1.0.0', None),
    ],
)
def test_compare_versions(left: str, right: str, expected: int | None) -> None:
    """Verify strict SemVer comparison including prerelease and invalid rejection."""
    assert compare_versions(left, right) == expected


def test_semver_lt() -> None:
    """Verify semver_lt returns True strictly when valid and left < right."""
    assert semver_lt('1.0.0', '2.0.0') is True
    assert semver_lt('2.0.0', '1.0.0') is False
    assert semver_lt('1.0.0', '1.0.0') is False
    assert semver_lt('invalid', '1.0.0') is False


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('2.1.3', '2.1.3'),
        ('v2.1.3 (Claude Code)', '2.1.3'),
        ('omp/1.4.0-rc.1', '1.4.0-rc.1'),
        ('omp 1.4.0', '1.4.0'),
        ('1.0.0-01', None),
        ('unknown', None),
    ],
)
def test_parse_native_version(raw: str, expected: str | None) -> None:
    """Verify native CLI version extraction."""
    assert parse_native_version(raw) == expected


def test_grok_version_parsing_and_comparison() -> None:
    """Verify Grok underscore prereleases and CLI output extraction."""
    assert parse_grok_version('1.0.98-rc_1') == '1.0.98-rc_1'
    assert parse_grok_version('<html>error</html>') is None
    assert extract_grok_version('grok 1.0.98 (abc123)') == '1.0.98'
    assert compare_loose_versions('1.0.98-rc_1', '1.0.98') == -1
    assert parse_semver('1.2.3-alpha.1') is not None
