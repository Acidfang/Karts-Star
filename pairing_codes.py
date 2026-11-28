import re
from urllib.parse import urlsplit

from ipaddress import IPv4Address, IPv4Network


NETWORKS = tuple(IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def is_track_address(host):
    try:
        address = IPv4Address(host)
    except ValueError:
        return False
    return any(address in network for network in NETWORKS)


def pairing_code(host, port, key, role, transport="lan", *, legacy=False):
    endpoint = "127.0.0.1" if transport == "usb" else host
    query = "" if legacy else f"?v=1&role={role}&via={transport}"
    return f"porirua://{endpoint}:{port}/pair{query}#{key}"


def read_pairing_code(value):
    uri = urlsplit(value)
    host = uri.hostname
    if (uri.scheme != "porirua" or uri.path != "/pair" or not uri.port or uri.username is not None or host is None
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", uri.fragment)):
        raise ValueError("Invalid Indoor Raceway pairing link.")
    via = "usb" if host == "127.0.0.1" else "lan"
    role = None
    if uri.query:
        metadata = re.fullmatch(r"v=1&role=(helper|operator)&via=(lan|usb)", uri.query)
        if not metadata or metadata[2] != via:
            raise ValueError("This pairing link has incompatible connection details.")
        role = metadata[1]
    if via == "lan" and not is_track_address(host):
        raise ValueError("Enter the timing PC’s private IPv4 address.")
    return host, uri.port, uri.fragment, role, via
