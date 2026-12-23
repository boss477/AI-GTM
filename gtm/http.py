"""Small HTTPS client for configured endpoints. Never follows redirects, so an API key
in a header cannot be forwarded to another host, and caps the response size."""

import socket
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from gtm.dispatch import Rejected

TIMEOUT_SECONDS = 30
MAX_BYTES = 2_000_000


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]  # lower-case names
    body: bytes


Transport = Callable[[str, str, Mapping[str, str], bytes | None], Response]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def require_https(url: str, allow_local_http: bool = False) -> None:
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.hostname and (
        parts.scheme == "https" or (allow_local_http and local and parts.scheme == "http")
    ):
        return
    raise Rejected("Endpoint must be an https:// URL")


def request(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> Response:
    """Raise Rejected only when the request certainly never reached the server."""
    message = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    try:
        reply = _opener.open(message, timeout=TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        reply = exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.gaierror, ConnectionRefusedError)):
            raise Rejected("Could not connect to the endpoint") from None
        raise
    with reply:
        data = reply.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Response is too large")
        names = {name.lower(): value for name, value in reply.headers.items()}
        return Response(reply.status or 0, names, data)
