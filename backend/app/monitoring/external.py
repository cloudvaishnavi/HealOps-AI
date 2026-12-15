import asyncio
import ipaddress
import socket
from datetime import UTC, datetime

import httpx

from backend.app.core.responses import ApiError
from backend.app.schemas.applications import ProbeResult

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
BLOCKED_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "168.63.129.16/32",  # Azure platform virtual address
    "192.0.0.0/24",
    "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16",
))


class ResolutionFailed(Exception):
    pass


def public_address(address: IPAddress) -> bool:
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not any(address in network for network in BLOCKED_NETWORKS)
    )


def unsafe_target() -> ApiError:
    return ApiError(422, "UNSAFE_EXTERNAL_TARGET", "External monitoring requires a public HTTP(S) destination on its default port")


async def resolve_external(url: httpx.URL) -> list[IPAddress]:
    host = url.raw_host.decode("ascii").rstrip(".")
    port = {"http": 80, "https": 443}.get(url.scheme)
    if not host or port is None or url.port not in (None, port) or url.userinfo:
        raise unsafe_target()

    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        if "." not in host or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
            raise unsafe_target() from None
        try:
            async with asyncio.timeout(3):
                records = await asyncio.get_running_loop().getaddrinfo(
                    host + ".", port, type=socket.SOCK_STREAM
                )
        except (OSError, TimeoutError):
            raise ResolutionFailed from None
        addresses = list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records))

    if not addresses or any(not public_address(address) for address in addresses):
        raise unsafe_target()
    return addresses


async def validate_external(url: str) -> None:
    try:
        await resolve_external(httpx.URL(url))
    except ResolutionFailed:
        raise ApiError(422, "TARGET_UNRESOLVABLE", "External target could not be resolved") from None


def classify_probe(status: int, checked_at: datetime) -> ProbeResult:
    return ProbeResult(
        checked_at=checked_at, http_status=status,
        status="REDIRECT_BLOCKED" if 300 <= status < 400
        else "HEALTHY" if 200 <= status < 300 else "UNHEALTHY",
    )


async def probe_external(url: str) -> ProbeResult:
    target = httpx.URL(url)
    checked_at = datetime.now(UTC)
    try:
        addresses = await resolve_external(target)
    except ResolutionFailed:
        return ProbeResult(checked_at=checked_at, status="UNREACHABLE")

    # The request connects to a checked numeric address. HTTP Host, SNI and
    # certificate verification retain the registered hostname.
    try:
        async with asyncio.timeout(6), httpx.AsyncClient(
            follow_redirects=False, trust_env=False, timeout=httpx.Timeout(4, connect=2)
        ) as client:
            for address in addresses:
                try:
                    pinned = target.copy_with(host=str(address))
                    async with client.stream(
                        "GET", pinned, headers={"Host": target.netloc.decode("ascii")},
                        extensions={"sni_hostname": target.raw_host.decode("ascii").rstrip(".")},
                    ) as response:
                        return classify_probe(response.status_code, checked_at)
                except httpx.TransportError:
                    continue
    except TimeoutError:
        pass
    return ProbeResult(checked_at=checked_at, status="UNREACHABLE")
