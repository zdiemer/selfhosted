"""A CONNECT relay that only ever dials IPv6.

The `ipv6` lane's parent. Squid sends it `CONNECT host:443` with the peer
login; it resolves AAAA records only and connects from the node's own IPv6
address, so a destination without one fails (502) instead of leaving from the
house's IPv4 address, which every other lane already uses.

Standard library only: the image is plain python, and the config is this file.
"""

import asyncio
import base64
import hmac
import ipaddress
import logging
import os
import socket
import time

LISTEN_HOST = os.environ["LISTEN_HOST"]
LISTEN_PORT = int(os.environ["LISTEN_PORT"])
ALLOWED_SOURCES = [
    ipaddress.ip_network(cidr.strip())
    for cidr in os.environ["ALLOWED_SOURCES"].split(",")
    if cidr.strip()
]
ALLOWED_PORTS = {int(p) for p in os.environ.get("ALLOWED_PORTS", "443").split(",")}
EXPECTED_AUTH = "Basic " + base64.b64encode(
    f"{os.environ['RELAY_USER']}:{os.environ['RELAY_PASSWORD']}".encode()
).decode()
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


async def _dial(host: str, port: int):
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
                asyncio.open_connection(address, port, family=socket.AF_INET6),
                CONNECT_TIMEOUT_S,
            )
            return reader, writer, address
        except (OSError, TimeoutError) as exc:
            last = exc
    raise last


async def handle(client_reader, client_writer) -> None:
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
            upstream_reader, upstream_writer, address = await _dial(host, port)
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
            "ts=%.3f src=%s target=%s dst=%s status=%s bytes_out=%d bytes_in=%d "
            "duration_ms=%d",
            time.time(),
            source,
            target,
            address,
            status.replace(" ", "_"),
            sent[0],
            received[0],
            (time.monotonic() - started) * 1000,
        )


async def main() -> None:
    server = await asyncio.start_server(
        handle, LISTEN_HOST, LISTEN_PORT, limit=HEADER_LIMIT
    )
    log.info("listening on %s:%d", LISTEN_HOST, LISTEN_PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
