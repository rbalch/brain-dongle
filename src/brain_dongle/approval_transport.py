"""Classify and pin the model route used for approval observations."""

import ipaddress
import json
import queue
import socket
import subprocess
import threading
from dataclasses import dataclass
from time import monotonic
from urllib.parse import urlsplit

LAN = tuple(ipaddress.ip_network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7'))
TAILSCALE = ipaddress.ip_network('fd7a:115c:a1e0::/48')
WARNING = (
    'Warning: approval model transport uses plain HTTP. Commands may include secrets; '
    'a forged answer could influence an automatic approval.'
)


class TransportBlocked(ValueError):
    """The configured origin is not allowed for approval scoring."""


@dataclass(frozen=True)
class Transport:
    kind: str
    url: str = ''
    hostname: str = ''
    host_header: str = ''
    peer: str = ''
    address: str = ''
    port: int = 0
    reason: str = ''

    def report(self) -> str:
        return (
            WARNING.replace('plain HTTP', 'plain LAN HTTP')
            if self.kind == 'lan'
            else WARNING
            if self.kind == 'insecure'
            else f'Approval model transport: {self.kind}' + (f' ({self.reason})' if self.reason else '')
        )


def _resolve(host: str, port: int, timeout: float) -> set[str]:
    result: queue.Queue[set[str] | None] = queue.Queue(maxsize=1)

    def query() -> None:
        try:
            result.put({str(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
        except (OSError, UnicodeError):
            result.put(None)

    threading.Thread(target=query, daemon=True).start()
    try:
        return result.get(timeout=max(0, timeout)) or set()
    except queue.Empty:
        return set()


def classify(
    url: str | None, *, timeout: float = 2.0, peer: str | None = None, allow_insecure: bool = False
) -> Transport:
    blocked = Transport('blocked')
    ends_at = monotonic() + timeout
    if not url or any(c.isspace() or ord(c) < 32 or c in '\\?#@%' for c in url):
        return blocked
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
        if (
            not host
            or parts.scheme not in ('http', 'https')
            or parts.path not in ('', '/')
            or port == 0
            or parts.netloc.endswith(':')
        ):
            return blocked
        addresses = _resolve(host, port or (443 if parts.scheme == 'https' else 80), timeout)
        if not addresses:
            return blocked
        if peer:
            if parts.scheme != 'http':
                return blocked
            choices = []
            for candidate in sorted(addresses):
                address = str(ipaddress.ip_address(candidate))
                transport = Transport('tailscale', url.rstrip('/'), host, parts.netloc, peer, address, port or 80)
                verify_peer(transport, ends_at)
                choices.append(transport)
            return choices[0]
        if len(addresses) != 1:
            return blocked
        address = ipaddress.ip_address(addresses.pop())
        if (
            parts.scheme == 'http'
            and isinstance(address, ipaddress.IPv6Address)
            and (address.ipv4_mapped or address in TAILSCALE)
            and not allow_insecure
        ):
            return blocked
        if parts.scheme == 'https':
            kind = 'https'
        elif address.is_loopback and host == str(address):
            kind = 'loopback'
        elif any(address in net for net in LAN) and address not in TAILSCALE:
            kind = 'lan'
        elif allow_insecure:
            kind = 'insecure'
        else:
            return blocked
        pinned = f'[{address}]' if address.version == 6 else str(address)
        pinned_url = f'{parts.scheme}://{pinned}' + (f':{port}' if port else '')
        return Transport(kind, pinned_url, host, parts.netloc)
    except TransportBlocked as exc:
        return Transport('blocked', reason=str(exc))
    except (ValueError, OSError, UnicodeError, subprocess.SubprocessError):
        return blocked


def verify_peer(transport: Transport, ends_at: float) -> None:
    """Check the stable peer, its name, address and current route within the deadline."""

    def remaining() -> float:
        value = ends_at - monotonic()
        if value <= 0:
            raise TransportBlocked('peer verification timed out')
        return value

    try:
        status = subprocess.run(
            ['tailscale', 'status', '--json'], capture_output=True, text=True, check=True, timeout=remaining()
        )
        peers = json.loads(status.stdout)['Peer'].values()
        matches = [entry for entry in peers if entry.get('ID') == transport.peer]
        if len(matches) != 1:
            raise TransportBlocked('Tailscale peer mismatch')
        entry = matches[0]
        name = entry.get('DNSName', '').rstrip('.').lower()
        host = transport.hostname.rstrip('.').lower()
        peer_ips = entry.get('TailscaleIPs')
        if (
            entry.get('Online') is not True
            or not isinstance(peer_ips, list)
            or transport.address not in peer_ips
            or host not in (name, name.split('.')[0], transport.address)
        ):
            raise TransportBlocked('Tailscale peer mismatch')
        route = subprocess.run(
            ['ip', '-j', 'route', 'get', transport.address],
            capture_output=True,
            text=True,
            check=True,
            timeout=remaining(),
        )
        routes = json.loads(route.stdout)
        if len(routes) != 1 or routes[0].get('dev') != 'tailscale0':
            raise TransportBlocked('Tailscale route changed')
        remaining()
    except TransportBlocked:
        raise
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TransportBlocked('Tailscale verification unavailable') from exc
