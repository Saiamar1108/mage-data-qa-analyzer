"""Who may reach the AutoTest API: internal networks only.

AutoTest has no sign-in (product decision), so on a shared server the network is the only access control.
Every request's client address must fall inside ``AUTOTEST_ALLOWED_CLIENTS`` (default: this machine only).

* Only private, loopback and link-local ranges can be allowed. A public range, or ``0.0.0.0/0``, is refused
  when the server starts: AutoTest stores encrypted credentials and can drive the company application, and
  must not be reachable from the internet even by a typo in the configuration.
* Behind a reverse proxy every request seems to come from the proxy. ``AUTOTEST_TRUSTED_PROXIES`` names the
  proxies whose ``X-Forwarded-For`` header is believed; the header is ignored from anyone else, so a client
  cannot claim an allowed address by sending it.
* A request whose client address cannot be read is refused.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address

DEFAULT_CLIENTS = "127.0.0.1/32,::1/128"


class NetworkConfigError(ValueError):
    pass


def _internal(net: Network) -> bool:
    if net.prefixlen == 0:
        return False
    return net.is_private or net.is_loopback or net.is_link_local


def parse_networks(text: str, setting: str) -> list[Network]:
    """Comma-separated addresses or CIDR ranges; anything public is refused with the setting's name."""
    nets: list[Network] = []
    for part in (p.strip() for p in (text or "").split(",")):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise NetworkConfigError(f"{setting}: {part!r} is not an IP address or range ({exc}).") from exc
        if not _internal(net):
            raise NetworkConfigError(
                f"{setting}: {part} is not an internal range. Only private (10.x, 172.16-31.x, 192.168.x, fc00::/7), "
                "loopback or link-local ranges are accepted: AutoTest has no sign-in and must not be reachable "
                "from the internet.")
        nets.append(net)
    return nets


def parse_address(text: str | None) -> Address | None:
    try:
        ip = ipaddress.ip_address((text or "").strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:  # ::ffff:10.0.0.5 is 10.0.0.5
        return ip.ipv4_mapped
    return ip


def _inside(ip: Address, nets: list[Network]) -> bool:
    return any(ip.version == n.version and ip in n for n in nets)


@dataclass(frozen=True)
class ClientPolicy:
    clients: tuple[Network, ...]
    proxies: tuple[Network, ...] = ()

    @classmethod
    def from_env(cls) -> "ClientPolicy":
        clients = parse_networks(os.getenv("AUTOTEST_ALLOWED_CLIENTS", DEFAULT_CLIENTS), "AUTOTEST_ALLOWED_CLIENTS")
        if not clients:
            raise NetworkConfigError("AUTOTEST_ALLOWED_CLIENTS is empty: nobody could use AutoTest.")
        proxies = parse_networks(os.getenv("AUTOTEST_TRUSTED_PROXIES", ""), "AUTOTEST_TRUSTED_PROXIES")
        return cls(tuple(clients), tuple(proxies))

    def client_address(self, peer: str | None, forwarded_for: str | None) -> Address | None:
        """The real client: the peer, or (only when the peer is a trusted proxy) the right-most address in
        X-Forwarded-For that is not itself a trusted proxy."""
        ip = parse_address(peer)
        if ip is None or not forwarded_for or not _inside(ip, list(self.proxies)):
            return ip
        for hop in reversed(forwarded_for.split(",")):
            hop_ip = parse_address(hop)
            if hop_ip is None:
                return None  # a malformed hop: do not guess
            if not _inside(hop_ip, list(self.proxies)):
                return hop_ip
        return ip

    def refusal(self, peer: str | None, forwarded_for: str | None) -> str | None:
        ip = self.client_address(peer, forwarded_for)
        if ip is None:
            return "Client address unknown: AutoTest only answers known internal addresses."
        if not _inside(ip, list(self.clients)):
            return ("This address is not allowed to use AutoTest (set AUTOTEST_ALLOWED_CLIENTS to the internal "
                    "network that should reach it).")
        return None
