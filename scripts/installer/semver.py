"""Strict SemVer parsing and comparison shared across native, npm, and Go installers."""

from __future__ import annotations

import re
from dataclasses import dataclass


_SEMVER_RE = re.compile(
    r'^v?'
    r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)'
    r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
    r'(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$'
)
_NATIVE_EXTRACT_RE = re.compile(
    r'^(?:omp(?:/|\s+))?v?'
    r'((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)'
    r'(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)'
    r'(?:\s|$)'
)
_GROK_VERSION_RE = re.compile(r'^\d+\.\d+\.\d+(?:-[A-Za-z0-9._]+)?$')
_GROK_OUTPUT_RE = re.compile(r'(?m)^(?:grok\s+)?v?(\d+\.\d+\.\d+(?:-[A-Za-z0-9._]+)?)(?:\s|$)')
_NUMERIC_LEADING_ZERO_RE = re.compile(r'^0\d+$')


@dataclass(frozen=True)
class SemVer:
    """Parsed SemVer 2.0 version."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()
    build: str | None = None

    @property
    def core(self) -> tuple[int, int, int]:
        """Return the (major, minor, patch) tuple."""
        return (self.major, self.minor, self.patch)


def parse_semver(value: str | None) -> SemVer | None:
    """Parse a strict SemVer string (optional leading 'v' and build metadata)."""
    if not isinstance(value, str):
        return None
    match = _SEMVER_RE.match(value.strip())
    if not match:
        return None
    pre_raw = match.group(4)
    pre: tuple[str, ...] = ()
    if pre_raw is not None:
        parts = pre_raw.split('.')
        if any(_NUMERIC_LEADING_ZERO_RE.match(part) for part in parts):
            return None
        pre = tuple(parts)
    return SemVer(
        major=int(match.group(1)),
        minor=int(match.group(2)),
        patch=int(match.group(3)),
        prerelease=pre,
        build=match.group(5),
    )


def parse_native_version(value: str | None) -> str | None:
    """Extract and validate a native CLI SemVer version from command output or a version string."""
    if not isinstance(value, str):
        return None
    match = _NATIVE_EXTRACT_RE.match(value)
    if not match:
        return None
    candidate = match.group(1)
    if parse_semver(candidate) is None:
        return None
    return candidate


def parse_grok_version(value: str | None) -> str | None:
    """Validate a Grok CLI version string (which allows underscores in prerelease tags)."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if _GROK_VERSION_RE.match(cleaned):
        return cleaned
    return None


def extract_grok_version(output: str | None) -> str | None:
    """Extract a Grok version from `grok --version` output."""
    if not isinstance(output, str):
        return None
    match = _GROK_OUTPUT_RE.search(output)
    return match.group(1) if match else None


def _compare_prerelease_ident(left: str, right: str) -> int:
    if left == right:
        return 0
    left_num = left.isdigit()
    right_num = right.isdigit()
    if left_num and right_num:
        return -1 if int(left) < int(right) else 1
    if left_num != right_num:
        return -1 if left_num else 1
    return -1 if left < right else 1


def _compare_prerelease(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    if left == right:
        return 0
    if not left:
        return 1
    if not right:
        return -1
    for l_part, r_part in zip(left, right, strict=False):
        diff = _compare_prerelease_ident(l_part, r_part)
        if diff != 0:
            return diff
    return -1 if len(left) < len(right) else 1


def compare_versions(left: str, right: str) -> int | None:
    """Compare two strict SemVer strings; returns -1, 0, 1, or None if invalid."""
    parsed_left = parse_semver(left)
    parsed_right = parse_semver(right)
    if parsed_left is None or parsed_right is None:
        return None
    if parsed_left.core != parsed_right.core:
        return -1 if parsed_left.core < parsed_right.core else 1
    return _compare_prerelease(parsed_left.prerelease, parsed_right.prerelease)


def compare_loose_versions(left: str, right: str) -> int | None:
    """Compare SemVer-like strings including Grok prereleases that may contain underscores."""
    strict = compare_versions(left, right)
    if strict is not None:
        return strict
    left_clean = parse_grok_version(left.lstrip('v'))
    right_clean = parse_grok_version(right.lstrip('v'))
    if left_clean is None or right_clean is None:
        return None
    l_core_str, *l_pre_list = left_clean.split('-', 1)
    r_core_str, *r_pre_list = right_clean.split('-', 1)
    l_core = tuple(int(p) for p in l_core_str.split('.'))
    r_core = tuple(int(p) for p in r_core_str.split('.'))
    if l_core != r_core:
        return -1 if l_core < r_core else 1
    l_pre = tuple(l_pre_list[0].split('.')) if l_pre_list else ()
    r_pre = tuple(r_pre_list[0].split('.')) if r_pre_list else ()
    return _compare_prerelease(l_pre, r_pre)


def semver_lt(left: str, right: str) -> bool:
    """Return True iff both strings are valid SemVer and left < right."""
    return compare_versions(left, right) == -1
