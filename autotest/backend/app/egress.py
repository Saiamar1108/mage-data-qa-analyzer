"""Network egress guard: which addresses the browser may connect to (SSRF protection).

Why a proxy: Playwright route handlers never see redirect hops, so a same-origin URL that answers
``302 Location: http://169.254.169.254/`` sent the browser to the cloud metadata service without any check
(reproduced in Phase 7). Every browser connection (navigations, redirect hops, subresources, websockets)
now goes through :class:`EgressProxy`. The proxy resolves the host itself, vets **every** resolved address,
and connects to the address it vetted, so a DNS answer that changes between check and use (DNS
rebinding) cannot reach a forbidden address either.

Address policy:
* never: link-local (incl. cloud metadata 169.254.169.254, fe80::/10), unspecified (0.0.0.0, ::), multicast,
  reserved/broadcast; also when wrapped in IPv4-mapped (::ffff:a.b.c.d) or 6to4 IPv6 addresses;
* loopback: only when the target itself is on loopback (a local app may use other local ports);
* other non-public addresses (10/8, 172.16/12, 192.168/16, 100.64/10, fc00::/7 ...): only inside
  ``AUTOTEST_ALLOWED_PRIVATE_NETS`` (comma-separated CIDRs, default none);
* public addresses: allowed (what may be *done* there is decided by the request guard in safety.py).
"""

from __future__ import annotations

import ipaddress
import os
import socket
import socketserver
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
MAX_HEAD = 64 * 1024
# Cloud metadata services by name (they also resolve to link-local addresses, refused below).
METADATA_HOSTS = {"metadata.google.internal", "metadata.goog", "metadata", "instance-data",
                  "instance-data.ec2.internal", "metadata.azure.internal"}
CONNECT_TIMEOUT_S = 15


def allowed_private_nets() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets = []
    for raw in os.getenv("AUTOTEST_ALLOWED_PRIVATE_NETS", "").split(","):
        if raw.strip():
            nets.append(ipaddress.ip_network(raw.strip(), strict=False))
    return nets


def _unwrap(ip: IP) -> IP:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return ip.ipv4_mapped
        if ip.sixtofour:
            return ip.sixtofour
    return ip


def address_class(ip: IP) -> str:
    """'public' | 'loopback' | 'private' | 'forbidden:<why>'."""
    ip = _unwrap(ip)
    if ip.is_unspecified:
        return "forbidden:unspecified address"
    if ip.is_link_local:
        return "forbidden:link-local / cloud metadata address"
    if ip.is_multicast:
        return "forbidden:multicast address"
    if ip.is_loopback:
        return "loopback"
    if ip.is_reserved or (isinstance(ip, ipaddress.IPv4Address) and ip == ipaddress.IPv4Address("255.255.255.255")):
        return "forbidden:reserved address"
    if ip.is_global:
        return "public"
    return "private"


def resolve(host: str, port: int = 80) -> list[IP]:
    """All addresses a host name resolves to (an IP literal resolves to itself)."""
    host = host.strip("[]")
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    out: list[IP] = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip not in out:
            out.append(ip)
    return out


@dataclass
class EgressPolicy:
    allow_loopback: bool
    private_nets: list = field(default_factory=list)

    @classmethod
    def for_target(cls, host: str) -> "EgressPolicy":
        """Loopback is allowed only for a target that itself runs on this machine."""
        try:
            addrs = resolve(host)
        except OSError:
            addrs = []
        local = bool(addrs) and all(address_class(a) == "loopback" for a in addrs)
        return cls(allow_loopback=local, private_nets=allowed_private_nets())

    def check_ip(self, ip: IP) -> str | None:
        """Why connecting to `ip` is refused, or None."""
        kind = address_class(ip)
        if kind.startswith("forbidden:"):
            return kind.split(":", 1)[1]
        if kind == "loopback" and not self.allow_loopback:
            return "loopback address (the target is not on this machine)"
        if kind == "private" and not any(_unwrap(ip) in net for net in self.private_nets):
            return "private network address (not in AUTOTEST_ALLOWED_PRIVATE_NETS)"
        return None

    def vet(self, host: str, port: int) -> tuple[IP | None, str | None]:
        """Resolve and vet every address. Returns (address to connect to, None) or (None, reason)."""
        if host.lower().rstrip(".") in METADATA_HOSTS:
            return None, f"{host} is a cloud metadata service"
        try:
            addrs = resolve(host, port)
        except OSError:
            return None, "host name could not be resolved"
        for ip in addrs:  # one forbidden record refuses the host: no picking "the safe one" of a mixed answer
            why = self.check_ip(ip)
            if why:
                return None, f"{host} resolves to {ip}: {why}"
        return addrs[0], None


def check_target_host(host: str) -> str | None:
    """Run creation: why this target host is refused, or None. Unresolvable names are let through here
    (the proxy enforces the policy when the browser connects); a name or IP that resolves to a forbidden
    address is refused at once."""
    if host.lower().rstrip(".") in METADATA_HOSTS:
        return f"{host} is a cloud metadata service."
    try:
        addrs = resolve(host)
    except OSError:
        return None
    policy = EgressPolicy(allow_loopback=True, private_nets=allowed_private_nets())
    for ip in addrs:
        why = policy.check_ip(ip)
        if why:
            return f"The target resolves to {ip} ({why})."
    return None


# ---- forward proxy ------------------------------------------------------------------------
@dataclass
class BlockedConnection:
    at: float
    host: str
    port: int
    reason: str


def _relay(a: socket.socket, b: socket.socket) -> None:
    def pump(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    t = threading.Thread(target=pump, args=(b, a), daemon=True)
    t.start()
    pump(a, b)
    t.join(120)


class _Handler(socketserver.BaseRequestHandler):
    server: "_Server"

    def handle(self) -> None:
        client = self.request
        client.settimeout(30)
        head = b""
        try:
            while b"\r\n\r\n" not in head:
                chunk = client.recv(8192)
                if not chunk:
                    return
                head += chunk
                if len(head) > MAX_HEAD:
                    return
        except OSError:
            return
        head, _, rest = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            return
        if method.upper() == "CONNECT":
            host, _, port_s = target.rpartition(":")
            host, port = host.strip("[]"), int(port_s or 443)
            ip, why = self.server.decide(host, port)
            if why:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nX-AutoTest-Blocked: egress\r\nContent-Length: 0\r\n\r\n")
                return
            upstream = self._connect(ip, port)
            if upstream is None:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            client.settimeout(None)
            _relay(client, upstream)
            upstream.close()
            return
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname:
            client.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        port = parts.port or 80
        ip, why = self.server.decide(parts.hostname, port)
        if why:
            body = (f"AUTOTEST_BLOCKED[egress]: connection to {parts.hostname} refused ({why}).").encode()
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nX-AutoTest-Blocked: egress\r\nContent-Type: text/plain\r\n"
                           b"Connection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            return
        upstream = self._connect(ip, port)
        if upstream is None:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        drop = ("proxy-connection", "proxy-authorization", "connection", "keep-alive")
        headers = [h for h in lines[1:] if h.split(":", 1)[0].strip().lower() not in drop]
        out = "\r\n".join([f"{method} {path} {version}", *headers, "Connection: close"]) + "\r\n\r\n"
        upstream.sendall(out.encode("latin-1") + rest)
        client.settimeout(None)
        _relay(client, upstream)
        upstream.close()

    @staticmethod
    def _connect(ip, port) -> socket.socket | None:
        try:
            return socket.create_connection((str(ip), port), timeout=CONNECT_TIMEOUT_S)
        except OSError:
            return None


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(self, policy: EgressPolicy) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.policy = policy
        self.blocked: list[BlockedConnection] = []
        self._lock = threading.Lock()

    def decide(self, host: str, port: int):
        ip, why = self.policy.vet(host, port)
        if why:
            with self._lock:
                self.blocked.append(BlockedConnection(time.time(), host, port, why))
        return ip, why


class EgressProxy:
    """Local forward proxy enforcing an EgressPolicy. Use as a context manager."""

    def __init__(self, policy: EgressPolicy) -> None:
        self._server = _Server(policy)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="egress-proxy")

    @classmethod
    def for_origin(cls, origin: str) -> "EgressProxy":
        return cls(EgressPolicy.for_target(urlsplit(origin).hostname or ""))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def blocked(self) -> list[BlockedConnection]:
        return list(self._server.blocked)

    def playwright_proxy(self) -> dict:
        # Playwright adds "<-loopback>" to Chromium's bypass list, so loopback traffic is proxied (and vetted) too.
        return {"server": self.url}

    def __enter__(self) -> "EgressProxy":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def summarize_blocked(blocked: list[BlockedConnection], limit: int = 5) -> list[str]:
    seen: dict[tuple[str, int], tuple[int, str]] = {}
    for b in blocked:
        n, why = seen.get((b.host, b.port), (0, b.reason))
        seen[(b.host, b.port)] = (n + 1, why)
    return [f"{host}:{port} x{n} ({why})" for (host, port), (n, why) in list(seen.items())[:limit]]
