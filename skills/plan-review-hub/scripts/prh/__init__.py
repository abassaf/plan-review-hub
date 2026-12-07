"""The plan review hub server, split by concern. scripts/serve.py is the entry point."""

import socket
import urllib.parse

VERSION = "1.0.0"


def cookie_value(token):
    """token as the prh_token cookie carries it: cookie-safe characters left as
    they are, anything else %-encoded."""
    return urllib.parse.quote(token, safe="!#$&'()*+-./:<=>?@[]^_`{|}~")


def lan_ip():
    """First non-loopback IPv4. A UDP connect picks a route without sending."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            address = sock.getsockname()[0]
    except OSError:
        return None
    return None if address.startswith(("127.", "0.")) else address
