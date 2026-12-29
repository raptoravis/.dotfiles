"""Select only HTTPS-tested, non-CN Clash exits; run once or as a local watchdog."""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote


AUTO_GROUP = '⚡ 低延迟精选(脚本)'
PROBE_GROUP = '🔎 自动节点检测'
PROBE_PORT = 17891
LOCK_PORT = 17892
TIMEOUT = 6
INTERVAL = 60
TOLERANCE_MS = 50
COOLDOWN = 600
COOLING_DOWN = 'Cooling down after failed validation'
LOG = logging.getLogger('clash-auto-select')


def config_root() -> Path:
    """Locate Clash Verge Rev data without requiring third-party YAML packages."""
    home = Path.home()
    if sys.platform == 'win32':
        data = Path(os.environ.get('APPDATA') or home / 'AppData/Roaming')
    elif sys.platform == 'darwin':
        data = home / 'Library/Application Support'
    else:
        data = Path(os.environ.get('XDG_DATA_HOME') or home / '.local/share')
    return data / 'io.github.clash-verge-rev.clash-verge-rev'


def yaml_scalar(source: str, key: str) -> str:
    """Read a top-level string scalar; never print controller credentials."""
    match = re.search(rf'^{re.escape(key)}:[ \t]*([^\r\n]*)', source, re.MULTILINE)
    raw = match[1].strip() if match else ''
    if raw.startswith('"'):
        return json.loads(raw)
    if raw.startswith("'") and raw.endswith("'"):
        return raw[1:-1].replace("''", "'")
    return raw


class PipeSocket:
    """Adapt a local Windows named pipe for HTTPResponse."""

    def __init__(self, pipe) -> None:
        """Retain the already-open local pipe."""
        self.pipe = pipe

    def makefile(self, *args, **kwargs):
        """Expose the existing binary stream; the response owns its read side."""
        return self.pipe


class Controller:
    """Use the running local core, including Verge's service-mode production pipe."""

    def __init__(self, root: Path) -> None:
        """Read local credentials and discover the running core's transport."""
        source = (root / 'clash-verge.yaml').read_text(encoding='utf-8')
        self.secret = yaml_scalar(source, 'secret')
        self.pipe = ''
        self.unix_socket = yaml_scalar(source, 'external-controller-unix')
        self.address = yaml_scalar(source, 'external-controller')
        if sys.platform == 'win32':
            # Named pipes use the Win32 device namespace, not an ordinary directory.
            names = [p for p in os.listdir('\\\\.\\pipe\\') if p.startswith('verge-mihomo-')]  # noqa: PTH208
            production = [p for p in names if p.startswith('verge-mihomo-production-')]
            if production or names:
                self.pipe = '\\\\.\\pipe\\' + (production or names)[0]
            else:
                raise OSError('Running Mihomo pipe not found')

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        """Send one short local API request; probe traffic never uses this transport."""
        raw = json.dumps(body).encode() if body is not None else b''
        headers = {'Authorization': f'Bearer {self.secret}', 'Content-Type': 'application/json'}
        if self.pipe:
            data = self._pipe_request(method, path, raw, headers)
        else:
            data = self._socket_request(method, path, raw, headers)
        return json.loads(data) if data else {}

    def _pipe_request(self, method: str, path: str, raw: bytes, headers: dict) -> bytes:
        with Path(self.pipe).open('r+b', buffering=0) as pipe:
            fields = ''.join(f'{key}: {value}\r\n' for key, value in headers.items())
            request = (
                f'{method} {path} HTTP/1.1\r\nHost: localhost\r\n{fields}'
                f'Content-Length: {len(raw)}\r\nConnection: close\r\n\r\n'
            ).encode() + raw
            pipe.write(request)
            response = http.client.HTTPResponse(PipeSocket(pipe))
            response.begin()
            return self._read_response(response)

    def _socket_request(self, method: str, path: str, raw: bytes, headers: dict) -> bytes:
        if self.unix_socket:
            connection = http.client.HTTPConnection('localhost', timeout=TIMEOUT)
            connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.sock.settimeout(TIMEOUT)
            connection.sock.connect(self.unix_socket)
        else:
            host, _, port = self.address.rpartition(':')
            if host not in {'127.0.0.1', 'localhost', '[::1]'} or not port.isdecimal():
                raise ValueError('A loopback controller or Unix socket is required')
            connection = http.client.HTTPConnection(host.strip('[]'), int(port), timeout=TIMEOUT)
        try:
            connection.request(method, path, raw, headers)
            return self._read_response(connection.getresponse())
        finally:
            connection.close()

    @staticmethod
    def _read_response(response: http.client.HTTPResponse) -> bytes:
        data = response.read()
        if not 200 <= response.status < 300:
            raise OSError(f'Local controller returned HTTP {response.status}')
        return data

    def select(self, group: str, node: str) -> None:
        """Change only the requested selector, leaving existing connections alone."""
        self.request('PUT', '/proxies/' + quote(group, safe=''), {'name': node})

    def proxies(self) -> dict:
        """Return fresh group membership after profile reloads."""
        return self.request('GET', '/proxies')['proxies']


def https_request(host: str, path: str, method: str) -> tuple[bytes, float]:
    """Make a fresh, certificate-verified HTTPS connection through the dedicated probe listener."""
    connection = http.client.HTTPSConnection(
        '127.0.0.1', PROBE_PORT, timeout=TIMEOUT, context=ssl.create_default_context()
    )
    connection.set_tunnel(host, 443)
    start = time.monotonic()
    try:
        connection.request(method, path, headers={'User-Agent': 'dotfiles-clash-health/1', 'Connection': 'close'})
        response = connection.getresponse()
        data = response.read(16385)
        if response.status != 200 or len(data) > 16384:
            raise ValueError(f'Unexpected HTTPS response from {host}: {response.status}')
        return data, (time.monotonic() - start) * 1000
    finally:
        connection.close()


def parse_location(trace: bytes) -> tuple[str, str]:
    """Require a public exit IP and a known non-CN country from Cloudflare's HTTPS trace."""
    fields = dict(line.split('=', 1) for line in trace.decode('utf-8').splitlines() if '=' in line)
    country = fields.get('loc', '').upper()
    exit_ip = fields.get('ip', '')
    if not ipaddress.ip_address(exit_ip).is_global:
        raise ValueError('Exit IP is not public')
    if not re.fullmatch(r'[A-Z]{2}', country) or country in {'XX', 'ZZ', 'T1'}:
        raise ValueError('Exit country is unknown')
    if country == 'CN':
        raise ValueError('Exit country is CN')
    return exit_ip, country


@dataclass(frozen=True)
class Health:
    """Only a fresh successful probe can produce a selectable node."""

    name: str
    exit_ip: str
    country: str
    delay_ms: float


def probe(controller: Controller, node: str) -> Health:
    """Check two separate GitHub TLS connections plus actual exit geolocation."""
    controller.select(PROBE_GROUP, node)
    _, first = https_request('github.com', '/', 'HEAD')
    trace, _ = https_request('www.cloudflare.com', '/cdn-cgi/trace', 'GET')
    exit_ip, country = parse_location(trace)
    _, second = https_request('github.com', '/', 'HEAD')
    return Health(node, exit_ip, country, round(max(first, second), 1))


def choose(healthy: list[Health], current: str) -> str:
    """Prefer the fastest verified exit, with 50 ms hysteresis for a still-healthy current exit."""
    if not healthy:
        return 'REJECT'
    best = min(healthy, key=lambda health: health.delay_ms)
    previous = next((health for health in healthy if health.name == current), None)
    if previous and previous.delay_ms <= best.delay_ms + TOLERANCE_MS:
        return previous.name
    return best.name


def write_status(root: Path, report: dict) -> None:
    """Atomically publish local diagnostics without storing subscription credentials."""
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as output:
        temp = Path(output.name)
        output.write(json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'))
    try:
        temp.replace(root / 'auto-select-status.json')
    finally:
        temp.unlink(missing_ok=True)


def scan_candidates(
    controller: Controller, candidates: list[str], current: str, quarantine: dict[str, float] | None = None
) -> tuple[list[Health], dict]:
    """Test the current exit first, stopping its use as soon as it fails."""
    healthy: list[Health] = []
    rejected: dict[str, str] = {}
    selected = current if current in candidates else 'REJECT'
    if selected == 'REJECT':
        controller.select(AUTO_GROUP, 'REJECT')
    for node in sorted(candidates, key=lambda name: name != current):
        try:
            if quarantine and quarantine.get(node, 0) > time.time():
                raise ValueError(COOLING_DOWN)  # noqa: TRY301 - same exclusion handling
            health = probe(controller, node)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            rejected[node] = reason
            LOG.warning('Excluded %s: %s', node, reason)
            if node == selected:
                controller.select(AUTO_GROUP, 'REJECT')
                selected = 'REJECT'
            continue
        healthy.append(health)
        if selected == 'REJECT':
            controller.select(AUTO_GROUP, node)
            selected = node
    return healthy, rejected


def verify_winner(controller: Controller, healthy: list[Health], current: str, rejected: dict) -> str:
    """Recheck the winner after a full scan; fail closed if no verified exit remains."""
    winner = choose(healthy, current)
    while winner != 'REJECT':
        try:
            fresh = probe(controller, winner)
        except (OSError, ValueError, http.client.HTTPException):
            rejected[winner] = 'Final verification failed'
            controller.select(AUTO_GROUP, 'REJECT')
            healthy[:] = [health for health in healthy if health.name != winner]
            winner = choose(healthy, current)
        else:
            healthy[:] = [fresh if health.name == winner else health for health in healthy]
            return winner
    return 'REJECT'


def activate_main_selector(controller: Controller, proxies: dict) -> None:
    """Point the main selector at automatic selection without changing application-specific groups."""
    for name, item in proxies.items():
        if (
            item.get('type') == 'Selector' and AUTO_GROUP in item.get('all', [])
            and ('选择节点' in name or name.upper() == 'PROXY')
        ):
            controller.select(name, AUTO_GROUP)


def read_quarantine(root: Path) -> dict[str, float]:
    """Keep failed exits out for ten minutes, including after watchdog restarts."""
    try:
        report = json.loads((root / 'auto-select-status.json').read_text(encoding='utf-8'))
        return {name: expiry for name, expiry in report.get('retry_after', {}).items() if expiry > time.time()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def check_once(root: Path, *, activate: bool = False) -> dict:
    """Drop failed/current-CN exits immediately, then select among this round's successful probes."""
    controller = Controller(root)
    proxies = controller.proxies()
    group = proxies.get(AUTO_GROUP, {})
    if group.get('type') != 'Selector' or PROBE_GROUP not in proxies:
        raise ValueError('Managed auto selection is not active; deploy the global script first')
    candidates = [name for name in group.get('all', []) if name != 'REJECT']
    current = group.get('now', 'REJECT')
    try:
        quarantine = read_quarantine(root)
        healthy, rejected = scan_candidates(controller, candidates, current, quarantine)
        winner = verify_winner(controller, healthy, current, rejected)
        controller.select(AUTO_GROUP, winner)
        if activate:
            activate_main_selector(controller, proxies)
        report = {
            'checked_at': time.time(), 'selected': winner,
            'healthy': [asdict(health) for health in healthy], 'excluded': rejected,
            'retry_after': {
                name: quarantine[name] if reason == COOLING_DOWN else time.time() + COOLDOWN
                for name, reason in rejected.items()
            },
        }
        write_status(root, report)
        LOG.info('Selected %s; healthy=%d excluded=%d', winner, len(healthy), len(rejected))
    except (OSError, ValueError, http.client.HTTPException):
        controller.select(AUTO_GROUP, 'REJECT')
        raise
    finally:
        controller.select(PROBE_GROUP, 'REJECT')
    return report


@contextmanager
def single_instance():
    """Keep scheduled and manual scans from changing the probe selector concurrently."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as lock:
        lock.bind(('127.0.0.1', LOCK_PORT))
        yield


def main() -> None:
    """Run a scan manually, or repeat while Clash Verge restarts and reloads profiles."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--watch', action='store_true', help='Repeat every 60 seconds after each scan')
    parser.add_argument('--activate', action='store_true', help='Point the main selector at the managed automatic group')
    args = parser.parse_args()
    root = config_root()
    handlers: list[logging.Handler] = [
        RotatingFileHandler(root / 'auto-select.log', maxBytes=512_000, backupCount=2, encoding='utf-8')
    ]
    if not args.watch:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers, format='%(asctime)s %(levelname)s %(message)s')
    with single_instance():
        while True:
            try:
                report = check_once(root, activate=args.activate)
                if not args.watch:
                    print(json.dumps(report, ensure_ascii=True))
            except (OSError, ValueError, http.client.HTTPException) as exc:
                # Avoid dumping transport exceptions or credentials into persistent logs.
                LOG.error('Scan unavailable: %s', type(exc).__name__)  # noqa: TRY400
                if not args.watch:
                    raise
            if not args.watch:
                return
            time.sleep(INTERVAL)


if __name__ == '__main__':
    main()
