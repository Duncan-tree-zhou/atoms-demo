"""Trusted reverse-proxy client IP resolution for the public data API.

Only the direct ASGI peer may supply a single canonical ``X-Real-IP`` header
when that peer is inside the configured trusted-proxy CIDR allowlist. Arbitrary
``X-Forwarded-For``/``Forwarded`` headers are never parsed.
"""

import ipaddress
import logging
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network

logger = logging.getLogger(__name__)

IPAddress = IPv4Address | IPv6Address
IPNetwork = IPv4Network | IPv6Network

_warned_invalid_configs: set[str] = set()


def parse_trusted_proxy_cidrs(raw: str | None) -> tuple[IPNetwork, ...]:
    """Parse comma-separated IPv4/IPv6 CIDRs, trimming whitespace.

    Empty/unset means no trusted proxy. Malformed entries are ignored and
    never trusted (fail-closed); a generic warning without raw config values
    or IPs is logged once per malformed config value.
    """
    if not isinstance(raw, str) or not raw.strip():
        return ()
    networks: list[IPNetwork] = []
    has_invalid = False
    for token in raw.split(","):
        candidate = token.strip()
        if not candidate:
            continue
        try:
            networks.append(ipaddress.ip_network(candidate, strict=False))
        except ValueError:
            has_invalid = True
    if has_invalid and raw not in _warned_invalid_configs:
        _warned_invalid_configs.add(raw)
        logger.warning(
            "Invalid trusted-proxy CIDR entry ignored; malformed entries are "
            "never trusted (fail-closed)",
        )
    return tuple(networks)


def _normalize_address(address: IPAddress) -> IPAddress:
    """Map IPv4-mapped IPv6 addresses to IPv4 for consistent comparisons."""
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def parse_literal_ip(value: str | None) -> IPAddress | None:
    """Parse one literal IP address (no port, list, or hostname)."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or "%" in candidate or "," in candidate:
        return None
    if any(char.isspace() for char in candidate):
        return None
    try:
        return _normalize_address(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _address_in_networks(address: IPAddress, networks: tuple[IPNetwork, ...]) -> bool:
    """Return whether an address belongs to any allowlisted network."""
    for network in networks:
        if (
            isinstance(address, IPv4Address)
            and isinstance(network, IPv4Network)
            and address in network
        ):
            return True
        if (
            isinstance(address, IPv6Address)
            and isinstance(network, IPv6Network)
            and address in network
        ):
            return True
    return False


def resolve_client_ip(
    *,
    peer_host: str | None,
    x_real_ip_values: list[str],
    trusted_proxy_cidrs: str | None,
) -> str:
    """Resolve the client IP using only the ASGI peer and optional X-Real-IP.

    The header is trusted only when the direct peer is inside the configured
    allowlist and exactly one valid literal IP is present. Missing, malformed,
    multi-valued, port-bearing, or untrusted headers fall back to the peer.
    """
    peer = parse_literal_ip(peer_host)
    if peer is None:
        return "unknown"
    networks = parse_trusted_proxy_cidrs(trusted_proxy_cidrs)
    if not _address_in_networks(peer, networks):
        return str(peer)
    if len(x_real_ip_values) != 1:
        return str(peer)
    forwarded_client = parse_literal_ip(x_real_ip_values[0])
    if forwarded_client is None:
        return str(peer)
    return str(forwarded_client)
