"""Download an import-session file only from verified public HTTP(S) peers."""

from __future__ import annotations

import http.client
import ipaddress
import queue
import re
import socket
import threading
import time
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from .store import LIMIT


TOTAL_WAIT = 12.0
MAX_REDIRECTS = 3
MAX_URL_LENGTH = 8192
DNS_SLOTS = threading.BoundedSemaphore(4)
REDIRECTS = {301, 302, 303, 307, 308}
URL_PUNCTUATION = " )>】」』\"'，。！？；;"
TUNNELED_V6 = tuple(
    ipaddress.ip_network(network)
    for network in ("64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16")
)
PEER = ipaddress.IPv4Address | ipaddress.IPv6Address


def extract_file_link(text: str) -> str:
    """Extract the first HTTP(S) link, with the pinned TRSS trailing punctuation."""
    match = re.search(r"https?://[^\s]+", text, re.I) if isinstance(text, str) else None
    return match[0].rstrip(URL_PUNCTUATION) if match else ""


def import_filename(url: str, fallback_user: str, *, filename: str = "") -> str:
    """Return a bounded, sanitized display name for an attachment or text link."""
    candidate = filename
    if not candidate and len(url) <= MAX_URL_LENGTH:
        try:
            parsed = urlsplit(url)
            names = parse_qs(parsed.query, max_num_fields=256)
            candidate = next(
                (
                    names[key][0]
                    for key in ("filename", "fileName", "name")
                    if key in names
                ),
                parsed.path.rsplit("/", 1)[-1],
            )
            candidate = unquote(candidate)
        except (ValueError, UnicodeError):
            candidate = ""
    basename = candidate.replace("\\", "/").rsplit("/", 1)[-1]
    basename = "".join(
        c for c in basename if not unicodedata.category(c).startswith("C")
    )
    basename = re.sub(r'[:*?"<>|]', "_", basename).strip(" .")
    if not basename:
        user = str(fallback_user)
        return f"{user[:20]}.json" if re.fullmatch(r"[0-9]+", user) else "records.json"
    stem, dot, extension = basename.rpartition(".")
    if not stem or len(extension) > 12:
        stem, suffix = basename, ".json"
    else:
        suffix = dot + extension
    return stem[: 120 - len(suffix)] + suffix


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _endpoint(url: str) -> tuple[str, str, int, str]:
    if (
        not url
        or len(url) > MAX_URL_LENGTH
        or "\\" in url
        or any(
            char.isspace() or unicodedata.category(char).startswith("C") for char in url
        )
    ):
        raise ValueError
    split = urlsplit(url)
    if (
        split.scheme not in {"http", "https"}
        or not split.hostname
        or split.username is not None
        or split.password is not None
    ):
        raise ValueError
    host = split.hostname.encode("idna").decode("ascii")
    if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host):
        raise ValueError
    port = split.port
    if port is None:
        port = 443 if split.scheme == "https" else 80
    if port == 0:
        raise ValueError
    target = quote(split.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if split.query:
        target += "?" + quote(split.query, safe="/?%:@!$&'()*+,;=-._~")
    return split.scheme, host, port, target


def _public(ip: PEER) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return _public(ip.ipv4_mapped)
        if any(ip in network for network in TUNNELED_V6):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local)


def _resolve(host: str, port: int, deadline: float) -> tuple[PEER, ...]:
    """Resolve once and reject a DNS result that contains an unsafe address."""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _public(literal):
            raise ValueError
        return (literal,)

    if not DNS_SLOTS.acquire(timeout=_remaining(deadline)):
        raise TimeoutError
    result: queue.Queue = queue.Queue(1)

    def query() -> None:
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError:
            result.put(None)
        finally:
            DNS_SLOTS.release()

    worker = threading.Thread(target=query, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        DNS_SLOTS.release()
        raise
    rows = result.get(timeout=_remaining(deadline))
    if not rows:
        raise ValueError
    peers = tuple(dict.fromkeys(ipaddress.ip_address(row[4][0]) for row in rows))
    if not peers or not all(_public(peer) for peer in peers):
        raise ValueError
    return peers


def _connect(peers: tuple[PEER, ...], port: int, deadline: float) -> socket.socket:
    for peer in peers:
        address = (str(peer), port) if peer.version == 4 else (str(peer), port, 0, 0)
        family = socket.AF_INET if peer.version == 4 else socket.AF_INET6
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(_remaining(deadline))
            sock.connect(address)
            if ipaddress.ip_address(sock.getpeername()[0]) != peer:
                raise OSError
            sock.settimeout(_remaining(deadline))
            return sock
        except OSError:
            if sock is not None:
                sock.close()
    raise OSError


def _stop_socket(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _request(
    url: str, deadline: float, preceding_scheme: str
) -> tuple[str, str | bytes]:
    scheme, host, port, target = _endpoint(url)
    if preceding_scheme == "https" and scheme == "http":
        raise ValueError
    peers = _resolve(host, port, deadline)
    connection_type = (
        http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_type(host, port, timeout=_remaining(deadline))
    # Keep the original hostname for HTTP Host and TLS SNI/certificate validation.
    connection._create_connection = lambda *_: _connect(peers, port, deadline)
    timer = None
    try:
        connection.connect()
        timer = threading.Timer(_remaining(deadline), _stop_socket, (connection.sock,))
        timer.daemon = True
        timer.start()
        connection.request(
            "GET",
            target,
            headers={"Accept": "application/json, */*;q=0.5", "Connection": "close"},
        )
        with connection.getresponse() as response:
            _remaining(deadline)
            if response.status in REDIRECTS:
                location = response.getheader("Location")
                if not location or len(location) > MAX_URL_LENGTH:
                    raise ValueError
                return scheme, urljoin(url, location)
            if (
                response.status != 200
                or response.getheader("Content-Encoding", "identity").lower()
                != "identity"
            ):
                raise ValueError
            length = response.getheader("Content-Length")
            if length is not None and (
                not re.fullmatch(r"[0-9]{1,12}", length) or int(length) > LIMIT
            ):
                raise ValueError
            data = bytearray()
            while len(data) <= LIMIT:
                _remaining(deadline)
                chunk = response.read1(min(65536, LIMIT + 1 - len(data)))
                _remaining(deadline)
                if not chunk:
                    if length is not None and len(data) != int(length):
                        raise ValueError
                    return scheme, bytes(data)
                data.extend(chunk)
            raise ValueError
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def read_file_link(url: str) -> bytes:
    """Fetch one HTTP(S) file, without proxy, cookies, or URL-bearing diagnostics."""
    deadline = time.monotonic() + TOTAL_WAIT
    scheme = ""
    try:
        for _ in range(MAX_REDIRECTS + 1):
            scheme, result = _request(url, deadline, scheme)
            if isinstance(result, bytes):
                return result
            url = result
    except (http.client.HTTPException, OSError, ValueError, queue.Empty, RuntimeError):
        pass
    raise ValueError("下载json文件错误") from None
