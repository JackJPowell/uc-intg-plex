"""Plex's browser/PIN authorization without callback listeners or polling threads."""

import asyncio
import time
from collections.abc import Callable
from typing import Any, TypeVar
from uuid import uuid4

import requests
from plexapi.myplex import MyPlexAccount, MyPlexPinLogin

_T = TypeVar("_T")


async def plex_request(function: Callable[..., _T], *args: Any) -> _T:
    """Finish a bounded HTTP job before returning cancellation to its owner."""
    job = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.gather(job, return_exceptions=True))
        raise


class PlexSignIn:
    """One time-limited browser approval; Continue checks the PIN once.

    The requests module implements the get/post interface used by PlexAPI here.
    Each call owns and closes its session, so no socket/session survives a form
    submission, abandoned setup, or process shutdown. Never call login.run(),
    which would create a library-owned polling thread.
    """

    def __init__(self):
        self._login = MyPlexPinLogin(
            session=requests,
            requestTimeout=5,
            oauth=True,
            headers={"X-Plex-Client-Identifier": uuid4().hex, "X-Plex-Product": "Unfolded Circle Plex"},
        )
        self._deadline = time.monotonic() + 300
        self._cancelled = False
        self.url = ""

    def cancel(self) -> None:
        """Invalidate results from an aborted or superseded setup attempt."""
        self._cancelled = True
        self.url = ""

    def _check_active(self) -> None:
        if self._cancelled or time.monotonic() >= self._deadline or self._login.expired:
            raise ConnectionError("Plex sign-in expired or was cancelled. Restart sign-in.")

    async def start(self) -> str:
        """Generate the browser link without collecting Plex credentials."""
        self._check_active()
        url = await plex_request(self._login.oauthUrl)
        self._check_active()
        if not url:
            raise ConnectionError("Plex did not return a sign-in link")
        self.url = url
        return url

    async def check(self) -> str | None:
        """Return the approved account token, or None while approval is pending."""
        self._check_active()
        approved = await plex_request(self._login.checkLogin)
        self._check_active()
        return self._login.token if approved else None


def account_servers(token: str) -> list[dict[str, str]]:
    """Return safe server identifiers/titles without exposing resource tokens."""
    with requests.Session() as session:
        account = MyPlexAccount(token=token, session=session, timeout=5)
        return [
            {"id": resource.clientIdentifier, "name": resource.name}
            for resource in account.resources()
            if "server" in (resource.provides or "").split(",")
        ]
