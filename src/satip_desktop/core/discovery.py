"""Bounded SAT-IP description reads and private IPv4 interface helpers."""
import fcntl
import ipaddress
import re
import socket
import struct
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any

DEVICE = "urn:ses-com:device:SatIPServer:1"
MAX_DESCRIPTION = 65536
_PATH_RE = re.compile(r"/[A-Za-z0-9_./-]+")
_HOST_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def is_private_lan_ip(value: str, *, ipv4_only: bool = False) -> bool:
    """Return True when value is a private LAN IP literal, excluding loopback/link-local/etc."""
    try:
        ip = ipaddress.IPv4Address(value) if ipv4_only else ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (ip.is_private and not ip.is_loopback and not ip.is_link_local
            and not ip.is_unspecified and not ip.is_multicast and not ip.is_reserved)


def is_valid_lan_hostname(value: Any) -> bool:
    """Return True for a non-localhost DNS hostname that is not an IP literal."""
    if not isinstance(value, str) or not value or len(value) > 253:
        return False
    host = value.rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    try:
        socket.inet_aton(host)
        return False
    except OSError:
        pass
    return all(_HOST_LABEL_RE.fullmatch(label) for label in host.split("."))


def validate_description_path(path: str) -> bool:
    return bool(_PATH_RE.fullmatch(path)) and ".." not in path


def description_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("Invalid SAT-IP description URL")
    if ("\\" in value or "?" in value or "#" in value
            or any(ord(c) < 33 or ord(c) == 127 or c.isspace() for c in value)):
        raise ValueError("Use a private LAN IPv4 HTTP description URL without credentials")
    try:
        address = urllib.parse.urlsplit(value)
        port = 80 if address.port is None else address.port
    except ValueError:
        raise ValueError("Use a private LAN IPv4 HTTP description URL without credentials") from None
    if (address.scheme != "http" or not address.hostname or address.netloc.endswith(":")
            or not is_private_lan_ip(address.hostname, ipv4_only=True)
            or address.username is not None or address.password is not None
            or address.fragment or address.query
            or not 1 <= port <= 65535
            or not validate_description_path(address.path)):
        raise ValueError("Use a private LAN IPv4 HTTP description URL without credentials")
    host = str(ipaddress.IPv4Address(address.hostname))
    return urllib.parse.urlunsplit(("http", host + (f":{port}" if port != 80 else ""), address.path, "", ""))


def server_identity(value: Any) -> str:
    if not isinstance(value, str) or not value.startswith("uuid:"):
        raise ValueError("Missing SAT-IP server identity")
    return "uuid:" + str(uuid.UUID(value[5:]))


def parse_description(content: bytes, url: str) -> dict[str, Any]:
    # Lazy import also keeps the root supervisor independent of XML packages.
    from xml.parsers import expat
    if len(content) > MAX_DESCRIPTION:
        raise ValueError("SAT-IP description is too large")
    parser = expat.ParserCreate(namespace_separator="|")
    stack: list[str] = []
    fields: dict[str, str] = {}
    def start(name, attrs):
        stack.append(name.split("|")[-1])
        if len(stack) > 16:
            raise ValueError("SAT-IP description is too deeply nested")
    def text(value):
        if len(stack) == 3 and stack[:2] == ["root", "device"]:
            fields[stack[-1]] = fields.get(stack[-1], "") + value
    def reject(*args):
        raise ValueError("XML document types and entities are not supported")
    parser.StartElementHandler = start
    parser.EndElementHandler = lambda name: stack.pop()
    parser.CharacterDataHandler = text
    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    try:
        parser.Parse(content, True)
    except expat.ExpatError:
        raise ValueError("Invalid SAT-IP XML description") from None
    fields = {k: v.strip() for k, v in fields.items()}
    if fields.get("deviceType") != DEVICE:
        raise ValueError("The description is not a SAT-IP server")
    capabilities = fields.get("X_SATIPCAP", "")
    satellite = sum(int(n) for n in re.findall(r"(?:^|,)\s*DVBS2?-(\d+)(?=\s*(?:,|$))", capabilities))
    if not 1 <= satellite <= 32:
        raise ValueError("This server does not advertise supported DVB-S/S2 tuners")
    return {"url": description_url(url), "udn": server_identity(fields.get("UDN")),
            "name": fields.get("friendlyName", "SAT-IP server")[:128],
            "manufacturer": fields.get("manufacturer", "")[:128],
            "model": fields.get("modelName", "")[:128],
            "address": urllib.parse.urlsplit(url).hostname,
            "capabilities": capabilities[:128], "tuners": satellite}


def describe(url: str) -> dict[str, Any]:
    url = description_url(url)
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(url, timeout=3) as response:
            # Bound the whole read as well as individual socket operations.
            end = time.monotonic() + 4
            content = bytearray()
            while len(content) <= MAX_DESCRIPTION:
                chunk = response.read1(min(8192, MAX_DESCRIPTION + 1 - len(content)))
                if not chunk:
                    return parse_description(bytes(content), url)
                content.extend(chunk)
                if time.monotonic() >= end:
                    raise ValueError("SAT-IP description download timed out")
            raise ValueError("SAT-IP description is too large")
    except OSError:
        raise ValueError("Server description is unreachable; check its address and port") from None


def interfaces() -> list[tuple[str, str]]:
    result = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for _, name in socket.if_nameindex():
            try:
                request = struct.pack("256s", name.encode()[:15])
                flags = struct.unpack_from("H", fcntl.ioctl(sock, 0x8913, request), 16)[0]
                address = socket.inet_ntoa(fcntl.ioctl(sock, 0x8915, request)[20:24])
                if flags & 1 and flags & 0x1000 and not flags & 8:
                    result.append((name, address))
            except OSError:
                continue
    return result[:8]


def local_targets(available: list[tuple[str, str]]) -> list[str]:
    """Bound fallback discovery to directly attached home subnets, at most 254 hosts."""
    targets: set[str] = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name, address in available:
            try:
                mask = socket.inet_ntoa(fcntl.ioctl(sock, 0x891b, struct.pack("256s", name.encode()[:15]))[20:24])
                network = ipaddress.IPv4Network(f"{address}/{mask}", strict=False)
                if network.prefixlen < 24 or not network.is_private:
                    continue
                targets.update(str(ip) for ip in network.hosts())
            except (OSError, ValueError):
                continue
    return sorted(targets - {ip for _, ip in available}, key=ipaddress.IPv4Address)[:254]
