"""The plan review hub server, split by concern. scripts/serve.py is the entry point."""

import urllib.parse

VERSION = "1.0.0"


def cookie_value(token):
    """token as the prh_token cookie carries it: cookie-safe characters left as
    they are, anything else %-encoded."""
    return urllib.parse.quote(token, safe="!#$&'()*+-./:<=>?@[]^_`{|}~")
