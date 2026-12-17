"""Shared Plex server endpoint handling for setup and runtime connections."""

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests
from plexapi.exceptions import PlexApiException
from plexapi.server import PlexServer


def server_url(address: str, port: str = "", *, require_secure: bool = False) -> str:
    """Preserve explicit schemes and ports; bare hosts use the configured policy."""
    address = address.strip()
    if "://" not in address:
        address = f"{'https' if require_secure else 'http'}://{address}"
    parsed = urlsplit(address)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Enter a valid HTTP or HTTPS Plex server address")
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise ValueError("Server addresses must not contain credentials, query parameters, or fragments")
    if require_secure and parsed.scheme != "https":
        raise ValueError("Secure server connections require an HTTPS address")
    # An embedded URL port takes precedence over the separate legacy port field.
    netloc = parsed.netloc
    if parsed.port is None:
        effective_port = int(port or "32400")
        if not 1 <= effective_port <= 65535:
            raise ValueError("Server port must be between 1 and 65535")
        netloc = f"{netloc}:{effective_port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path.rstrip("/"), "", ""))


def connect_resource(
    resource: Any,
    factory: Callable[..., PlexServer],
    session: requests.Session | None,
    *,
    require_secure: bool = False,
) -> PlexServer:
    """Use PlexAPI's endpoint preference without leaving fast-connect threads alive."""
    endpoints = resource.preferred_connections(ssl=True) if require_secure else resource.preferred_connections()
    last_error = None
    for endpoint in endpoints:
        if require_secure and urlsplit(endpoint).scheme != "https":
            continue
        try:
            return factory(baseurl=endpoint, token=resource.accessToken, session=session, timeout=5)
        except (requests.RequestException, PlexApiException) as ex:
            last_error = ex
    raise ConnectionError(
        "No reachable HTTPS Plex server resource" if require_secure else "No reachable Plex server resource"
    ) from last_error
