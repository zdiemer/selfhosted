"""A CONNECT relay that only ever dials IPv6.

The parent of the `ipv6*` lanes. Squid sends it `CONNECT host:443` with the
peer login; it resolves AAAA records only, so a destination without one fails
(502) instead of leaving from the house's IPv4 address, which every other lane
already uses.

LISTENERS maps each listen port to the source address it dials from: an empty
suffix uses the kernel's choice (the node's own address), and a suffix such as
`::a1` is that interface id in the node's global /64. `add-addresses` (the init
container, with NET_ADMIN) adds those to INTERFACE as deprecated addresses
(preferred lifetime 0): bindable on purpose, never picked for other traffic.

Standard library only: the image is plain python, and the config is this file.
"""

import asyncio
import base64
import hmac
import ipaddress
import logging
import os
import socket
import struct
import sys
import time

LISTEN_HOST = os.environ["LISTEN_HOST"]
INTERFACE = os.environ.get("INTERFACE", "")
LISTENERS = {
    int(port): suffix.strip()
    for port, _, suffix in (
        entry.partition("=") for entry in os.environ["LISTENERS"].split(",")
    )
}
ALLOWED_SOURCES = [
    ipaddress.ip_network(cidr.strip())
    for cidr in os.environ["ALLOWED_SOURCES"].split(",")
    if cidr.strip()
]
ALLOWED_PORTS = {int(p) for p in os.environ.get("ALLOWED_PORTS", "443").split(",")}
EXPECTED_AUTH = (
    "Basic "
    + base64.b64encode(
        f"{os.environ['RELAY_USER']}:{os.environ['RELAY_PASSWORD']}".encode()
    ).decode()
)
HEADER_LIMIT = 16 * 1024
CONNECT_TIMEOUT_S = 10
IDLE_TIMEOUT_S = 300

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("ipv6-relay")


def _respond(writer: asyncio.StreamWriter, status: str) -> None:
    writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\n\r\n".encode())


async def _pipe(reader, writer, counter: list[int]) -> None:
    try:
        while data := await asyncio.wait_for(reader.read(65536), IDLE_TIMEOUT_S):
            counter[0] += len(data)
            writer.write(data)
            await writer.drain()
    except (ConnectionError, TimeoutError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.write_eof()
        except (OSError, RuntimeError):
            pass


async def _dial(host: str, port: int, source: str | None):
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, family=socket.AF_INET6, type=socket.SOCK_STREAM
    )
    last: Exception = OSError("no AAAA record")
    for *_, sockaddr in infos:
        address = sockaddr[0]
        if not ipaddress.ip_address(address).is_global:
            last = OSError(f"{address} is not a global address")
            continue
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    address,
                    port,
                    family=socket.AF_INET6,
                    local_addr=(source, 0) if source else None,
                ),
                CONNECT_TIMEOUT_S,
            )
            return reader, writer, address
        except (OSError, TimeoutError) as exc:
            last = exc
    raise last


async def handle(client_reader, client_writer, source_address: str | None) -> None:
    started = time.monotonic()
    source = client_writer.get_extra_info("peername")[0]
    target, status, address = "-", "-", "-"
    sent, received = [0], [0]
    try:
        if not any(ipaddress.ip_address(source) in net for net in ALLOWED_SOURCES):
            status = "403 source"
            return
        head = await asyncio.wait_for(
            client_reader.readuntil(b"\r\n\r\n"), CONNECT_TIMEOUT_S
        )
        if len(head) > HEADER_LIMIT:
            status = "431"
            _respond(client_writer, "431 Request Header Fields Too Large")
            return
        request, *lines = head.decode("latin-1").split("\r\n")
        method, target, _ = request.split(" ", 2)
        headers = {
            k.strip().lower(): v.strip()
            for k, v in (line.split(":", 1) for line in lines if ":" in line)
        }
        if not hmac.compare_digest(
            headers.get("proxy-authorization", ""), EXPECTED_AUTH
        ):
            status = "407"
            _respond(client_writer, "407 Proxy Authentication Required")
            return
        if method != "CONNECT":
            status = "405"
            _respond(client_writer, "405 Method Not Allowed")
            return
        host, _, port_text = target.rpartition(":")
        host = host.strip("[]")
        port = int(port_text)
        if port not in ALLOWED_PORTS or not host:
            status = "403 port"
            _respond(client_writer, "403 Forbidden")
            return
        try:
            upstream_reader, upstream_writer, address = await _dial(
                host, port, source_address
            )
        except (OSError, TimeoutError) as exc:
            status = f"502 {type(exc).__name__}"
            _respond(client_writer, "502 Bad Gateway")
            return
        status = "200"
        client_writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await client_writer.drain()
        await asyncio.gather(
            _pipe(client_reader, upstream_writer, sent),
            _pipe(upstream_reader, client_writer, received),
        )
        upstream_writer.close()
    except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        status = "400"
    except (ConnectionError, TimeoutError):
        status = status if status == "200" else "aborted"
    finally:
        try:
            await client_writer.drain()
        except ConnectionError:
            pass
        client_writer.close()
        # A connection that sent nothing is the readiness probe.
        if status == "400" and target == "-":
            return
        log.info(
            "ts=%.3f src=%s via=%s target=%s dst=%s status=%s bytes_out=%d "
            "bytes_in=%d duration_ms=%d",
            time.time(),
            source,
            source_address or "default",
            target,
            address,
            status.replace(" ", "_"),
            sent[0],
            received[0],
            (time.monotonic() - started) * 1000,
        )


def global_prefix(interface: str) -> str:
    """The first 64 bits of the interface's global, non-temporary address."""
    for line in open("/proc/net/if_inet6"):
        hexaddr, _index, plen, scope, flags, name = line.split()
        address = ipaddress.IPv6Address(bytes.fromhex(hexaddr))
        if (
            name == interface
            and int(scope, 16) == 0
            and int(plen, 16) == 64
            and address.is_global
            and not int(flags, 16) & 0x01  # IFA_F_TEMPORARY
        ):
            return str(ipaddress.IPv6Network(f"{address}/64", strict=False))
    raise SystemExit(f"no global /64 on {interface}")


def source_addresses() -> dict[int, str | None]:
    if not any(LISTENERS.values()):
        return dict.fromkeys(LISTENERS)
    network = ipaddress.IPv6Network(global_prefix(INTERFACE))
    out: dict[int, str | None] = {}
    for port, suffix in LISTENERS.items():
        if not suffix:
            out[port] = None
            continue
        host = int(ipaddress.IPv6Address("::" + suffix.lstrip(":")))
        out[port] = str(network[host])
    return out


def _attr(kind: int, payload: bytes) -> bytes:
    length = 4 + len(payload)
    return struct.pack("HH", length, kind) + payload + b"\0" * (-length % 4)


def add_address(interface: str, address: str) -> None:
    """RTM_NEWADDR (replace) with no DAD and a preferred lifetime of 0."""
    ifa_f_nodad = 0x02
    index = socket.if_nametoindex(interface)
    packed = ipaddress.IPv6Address(address).packed
    body = struct.pack("BBBBI", socket.AF_INET6, 64, ifa_f_nodad, 0, index)
    body += _attr(1, packed) + _attr(2, packed)  # IFA_ADDRESS, IFA_LOCAL
    body += _attr(6, struct.pack("IIII", 0, 0xFFFFFFFF, 0, 0))  # IFA_CACHEINFO
    body += _attr(8, struct.pack("I", ifa_f_nodad))  # IFA_FLAGS
    flags = 0x01 | 0x04 | 0x100 | 0x400  # REQUEST, ACK, REPLACE, CREATE
    message = struct.pack("IHHII", 16 + len(body), 20, flags, 1, 0) + body
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as nl:
        nl.bind((0, 0))
        nl.send(message)
        reply = nl.recv(65536)
    _length, kind = struct.unpack_from("IH", reply)
    if kind == 2:  # NLMSG_ERROR
        (error,) = struct.unpack_from("i", reply, 16)
        if error:
            raise OSError(-error, f"RTM_NEWADDR {address}: {os.strerror(-error)}")
    log.info(
        "address %s on %s (deprecated: bindable, never preferred)", address, interface
    )


async def main() -> None:
    servers = []
    for port, source in source_addresses().items():

        async def serve(reader, writer, source=source):
            await handle(reader, writer, source)

        servers.append(
            await asyncio.start_server(serve, LISTEN_HOST, port, limit=HEADER_LIMIT)
        )
        log.info("listening on %s:%d via %s", LISTEN_HOST, port, source or "default")
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    if sys.argv[1:] == ["add-addresses"]:
        for address in source_addresses().values():
            if address:
                add_address(INTERFACE, address)
    else:
        asyncio.run(main())
