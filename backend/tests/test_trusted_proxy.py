"""Tests for trusted reverse-proxy client IP resolution and uvicorn config."""

import logging
import uuid
from pathlib import Path
from typing import Any

from pytest import MonkeyPatch

from atoms_backend import __main__ as api_main
from atoms_backend.services.trusted_proxy import (
    parse_literal_ip,
    parse_trusted_proxy_cidrs,
    resolve_client_ip,
)


def test_parse_trusted_proxy_cidrs_handles_ipv4_ipv6_whitespace_and_empty() -> None:
    """Comma-separated CIDRs trim whitespace; empty/invalid entries fail closed."""
    assert parse_trusted_proxy_cidrs(None) == ()
    assert parse_trusted_proxy_cidrs("") == ()
    assert parse_trusted_proxy_cidrs("   ,  ") == ()
    networks = parse_trusted_proxy_cidrs(
        " 172.30.0.2/32 , 2001:db8::/32 ,not-a-cidr, ",
    )
    assert len(networks) == 2
    assert networks[0].version == 4
    assert str(networks[0]) == "172.30.0.2/32"
    assert networks[1].version == 6
    assert str(networks[1]) == "2001:db8::/32"
    assert parse_trusted_proxy_cidrs("not-a-cidr") == ()
    assert parse_trusted_proxy_cidrs("172.30.0.2")[0].prefixlen == 32


def test_parse_literal_ip_rejects_ports_lists_whitespace_and_garbage() -> None:
    """Only a single literal IPv4/IPv6 address is accepted."""
    assert str(parse_literal_ip("203.0.113.9")) == "203.0.113.9"
    assert str(parse_literal_ip(" 2001:db8::1 ")) == "2001:db8::1"
    for bad in (
        None,
        "",
        "203.0.113.9:8080",
        "203.0.113.9, 198.51.100.2",
        "203.0.113.9 198.51.100.2",
        "unknown",
        "[2001:db8::1]",
        "fe80::1%eth0",
    ):
        assert parse_literal_ip(bad) is None


def test_untrusted_peer_ignores_spoofed_x_real_ip_and_xff() -> None:
    """Local/dev/test empty allowlist means peer IP only; headers never trusted."""
    assert (
        resolve_client_ip(
            peer_host="127.0.0.1",
            x_real_ip_values=["203.0.113.9"],
            trusted_proxy_cidrs="",
        )
        == "127.0.0.1"
    )
    # A peer outside the configured allowlist also ignores headers.
    assert (
        resolve_client_ip(
            peer_host="10.0.0.5",
            x_real_ip_values=["203.0.113.9"],
            trusted_proxy_cidrs="172.30.0.2/32",
        )
        == "10.0.0.5"
    )
    # Loopback/backend peers are not the proxy even in production config.
    for peer in ("127.0.0.1", "172.30.0.3"):
        assert (
            resolve_client_ip(
                peer_host=peer,
                x_real_ip_values=["203.0.113.9"],
                trusted_proxy_cidrs="172.30.0.2/32",
            )
            == peer
        )


def test_trusted_proxy_uses_single_valid_x_real_ip_only() -> None:
    """The pinned proxy peer supplies a single literal X-Real-IP."""
    assert (
        resolve_client_ip(
            peer_host="172.30.0.2",
            x_real_ip_values=["203.0.113.9"],
            trusted_proxy_cidrs="172.30.0.2/32",
        )
        == "203.0.113.9"
    )
    assert (
        resolve_client_ip(
            peer_host="172.30.0.2",
            x_real_ip_values=["2001:db8::abcd"],
            trusted_proxy_cidrs=" 172.30.0.2/32 , 2001:db8::/32 ",
        )
        == "2001:db8::abcd"
    )
    # Missing, repeated, list, or port-bearing headers fall back to the peer.
    for values in (
        [],
        ["203.0.113.9", "198.51.100.4"],
        ["203.0.113.9, 198.51.100.4"],
        ["203.0.113.9:1234"],
        ["bad"],
    ):
        assert (
            resolve_client_ip(
                peer_host="172.30.0.2",
                x_real_ip_values=values,
                trusted_proxy_cidrs="172.30.0.2/32",
            )
            == "172.30.0.2"
        )


def test_ipv6_peer_and_allowlist_and_unmapped_ipv4() -> None:
    """IPv6 peers/CIDRs work and IPv4-mapped IPv6 peering is normalized."""
    assert (
        resolve_client_ip(
            peer_host="::ffff:172.30.0.2",
            x_real_ip_values=["198.51.100.7"],
            trusted_proxy_cidrs="172.30.0.2/32",
        )
        == "198.51.100.7"
    )
    assert (
        resolve_client_ip(
            peer_host="2001:db8:1::2",
            x_real_ip_values=["198.51.100.7"],
            trusted_proxy_cidrs="2001:db8::/32",
        )
        == "198.51.100.7"
    )
    assert (
        resolve_client_ip(
            peer_host="2001:db8:1::2",
            x_real_ip_values=["198.51.100.7"],
            trusted_proxy_cidrs="172.30.0.2/32",
        )
        == "2001:db8:1::2"
    )
    assert (
        resolve_client_ip(
            peer_host="not-an-ip",
            x_real_ip_values=["198.51.100.7"],
            trusted_proxy_cidrs="172.30.0.2/32",
        )
        == "unknown"
    )


def test_malformed_cidr_entries_fail_closed_and_warn_generically(
    caplog: Any,
) -> None:
    """Malformed CIDRs are never trusted, warn once without raw values/IPs."""
    caplog.set_level(logging.WARNING)
    malformed = f"not-a-cidr-{uuid.uuid4().hex}"
    assert parse_trusted_proxy_cidrs(malformed) == ()
    assert (
        resolve_client_ip(
            peer_host="172.30.0.2",
            x_real_ip_values=["203.0.113.9"],
            trusted_proxy_cidrs=malformed,
        )
        == "172.30.0.2"
    )
    # A valid sibling entry remains usable while the malformed entry is ignored.
    assert len(parse_trusted_proxy_cidrs(f"{malformed}, 172.30.0.2/32")) == 1
    assert (
        resolve_client_ip(
            peer_host="172.30.0.2",
            x_real_ip_values=["203.0.113.9"],
            trusted_proxy_cidrs=f"{malformed}, 172.30.0.2/32",
        )
        == "203.0.113.9"
    )
    warnings = [
        record.getMessage()
        for record in caplog.records
        if "Invalid trusted-proxy CIDR entry" in record.getMessage()
    ]
    assert len(warnings) == 2
    assert malformed not in caplog.text
    assert "172.30.0.2" not in caplog.text
    assert "203.0.113.9" not in caplog.text


def test_docs_document_malformed_cidr_fail_closed_behavior() -> None:
    """README and .env.example document fail-closed malformed CIDR handling."""
    backend_root = Path(__file__).resolve().parents[1]
    readme = (backend_root / "README.md").read_text(encoding="utf-8")
    env_example = (backend_root / ".env.example").read_text(encoding="utf-8")
    for text in (readme, env_example):
        lowered = text.lower()
        assert "malformed" in lowered
        assert "fail" in lowered and "closed" in lowered
        assert "never trusted" in lowered or "ignored" in lowered


def test_production_api_server_does_not_enable_uvicorn_proxy_headers(
    monkeypatch: MonkeyPatch,
) -> None:
    """Uvicorn's automatic X-Forwarded-For peer rewriting stays disabled."""
    captured: dict[str, Any] = {}

    def fake_run(*args: Any, **kwargs: Any) -> None:
        captured["args"] = args
        captured["kwargs"] = kwargs

    monkeypatch.setattr(api_main.uvicorn, "run", fake_run)
    api_main.main()
    assert captured["kwargs"].get("proxy_headers") is False
    source = api_main.__file__
    assert source is not None
    text = Path(source).read_text(encoding="utf-8")
    assert "proxy_headers=False" in text
