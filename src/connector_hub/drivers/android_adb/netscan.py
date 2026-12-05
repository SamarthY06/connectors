"""Tiny async LAN helpers: which hosts are on the local /24, and is a TCP port open."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
import socket


def local_hosts() -> list[str]:
    """Host addresses to sweep: $CONNECTORS_SUBNETS (comma-separated CIDRs) or the local /24."""
    spec = os.environ.get("CONNECTORS_SUBNETS", "")
    networks = [
        ipaddress.ip_network(part.strip(), strict=False) for part in spec.split(",") if part.strip()
    ]
    own = None
    if not networks:
        # No packet is sent: connecting a UDP socket just selects the outbound interface.
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            own = s.getsockname()[0]
        if not own or own.startswith("127."):
            return []
        networks = [ipaddress.ip_network(f"{own}/24", strict=False)]
    return [
        str(h)
        for net in networks
        if net.num_addresses <= 4096
        for h in net.hosts()
        if str(h) != own
    ]


async def port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True


async def arp_mac(host: str) -> str | None:
    """MAC address of `host` from this machine's ARP table, if it has one."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "arp",
            "-n",
            host,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 3)
    except (OSError, TimeoutError):
        return None
    match = re.search(
        r"\b([0-9a-f]{1,2}(?::[0-9a-f]{1,2}){5})\b", out.decode("utf-8", "replace"), re.I
    )
    return match.group(1) if match else None


async def open_ports(host: str, ports: range, concurrency: int = 400) -> list[int]:
    """Which of `ports` accept a TCP connection on `host`."""
    gate = asyncio.Semaphore(concurrency)

    async def check(port: int) -> int | None:
        async with gate:
            return port if await port_open(host, port, timeout=0.5) else None

    return [p for p in await asyncio.gather(*(check(p) for p in ports)) if p is not None]


async def host_for_mac(mac: str) -> str | None:
    """IP address this machine's ARP table has for a MAC given as 12 hex digits."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "arp",
            "-an",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
    except (OSError, TimeoutError):
        return None
    for line in out.decode("utf-8", "replace").splitlines():
        found = re.search(r"\(([0-9.]+)\) at ([0-9a-f:]+)", line, re.I)
        if not found:
            continue
        parts = found.group(2).lower().split(":")
        if len(parts) == 6 and "".join(p.zfill(2) for p in parts) == mac.lower():
            return found.group(1)
    return None
