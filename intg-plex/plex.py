"""
This module implements Plex communication of the Remote Two integration driver.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging
import threading
import time
from asyncio import AbstractEventLoop
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any, TypeVar

import aiohttp
import requests
from plexapi.base import PlexSession
from plexapi.client import ClientTimeline, PlexClient
from plexapi.exceptions import PlexApiException, Unsupported
from plexapi.myplex import MyPlexAccount
from plexapi.playqueue import PlayQueue
from plexapi.server import PlexServer as PlexApiServer
from plexwebsocket import SIGNAL_CONNECTION_STATE, STATE_CONNECTED, PlexWebsocket
from ucapi.media_player import Attributes as MediaPlayerAttrs
from ucapi.media_player import MediaPlayAction, RepeatMode
from ucapi.media_player import States as MediaStates
from ucapi_framework import (
    BaseIntegrationDriver,
    ExternalClientDevice,
)

from connection import connect_resource, server_url
from const import PlexConfig
from now_playing import (
    IMAGE_SIZES,
    artist_album_labels,
    episode_artwork_path,
    media_content_type,
    movie_artwork_path,
    pick_session,
    placeholder_image,
    resized_placeholder,
)
from placeholders import PLACEHOLDER_IDLE

_LOG = logging.getLogger(__name__)

_T = TypeVar("_T")
DEFAULT_TIMEOUT = 8.0
WEBSOCKET_WATCHDOG_INTERVAL = 10
CONNECTION_RETRIES = 10
# How long play/pause waits for the player to report its current state before using the cached one.
PLAYER_STATE_TIMEOUT = 1.5
# A playlist moving to its next item reports "stopped" and starts the next one within a
# second or so; waiting this long before showing the idle image avoids a flash between items.
IDLE_DELAY_SECONDS = 3.0


class PlexServer(ExternalClientDevice):
    """Representing a Plex Server connection and device control."""

    def __init__(
        self,
        device_config: PlexConfig,
        loop: AbstractEventLoop | None = None,
        config_manager: Any = None,
        driver: BaseIntegrationDriver | None = None,
    ):
        """Create instance with Plex client."""
        super().__init__(
            device_config,
            loop,
            enable_watchdog=True,
            watchdog_interval=WEBSOCKET_WATCHDOG_INTERVAL,
            reconnect_delay=0.5,
            max_reconnect_attempts=CONNECTION_RETRIES,
            config_manager=config_manager,
            driver=driver,
        )

        self.event_loop = self._loop

        # Plex-specific state
        self._plex: PlexApiServer | None = None  # Server connection (stateless HTTP)
        self._plex_client: PlexClient | None = None  # Player client for sending commands
        self._session: PlexSession | None = None
        # sessionKey of the session the remote is showing; see _follows_session()
        self._active_session_key: str | None = None
        self._session_revision = 0
        self._session_notification: tuple | None = None
        self._background_tasks: set[asyncio.Task] = set()
        self._listen_task: asyncio.Task | None = None
        self._websocket_session: aiohttp.ClientSession | None = None
        self._http_session: requests.Session | None = None
        self._executor_futures: set[asyncio.Future[Any]] = set()
        self._accept_work = True
        self._websocket_ready = asyncio.Event()
        # The worker keeps ownership even if its awaiting command is cancelled.
        self._queue_lock = threading.Lock()

        # State stored as a plain dict keyed by MediaPlayer Attributes enum.
        # Entities read from get_media_player_attributes(); device calls push_update().
        self._attributes: dict[str, Any] = {
            MediaPlayerAttrs.STATE: MediaStates.UNKNOWN,
            MediaPlayerAttrs.VOLUME: 0,
            MediaPlayerAttrs.MUTED: False,
            MediaPlayerAttrs.MEDIA_DURATION: 0,
            MediaPlayerAttrs.MEDIA_POSITION: 0,
            MediaPlayerAttrs.MEDIA_IMAGE_URL: "",
            MediaPlayerAttrs.MEDIA_TITLE: "",
            MediaPlayerAttrs.MEDIA_ARTIST: "",
            MediaPlayerAttrs.MEDIA_ALBUM: "",
            MediaPlayerAttrs.REPEAT: RepeatMode.OFF,
            MediaPlayerAttrs.SHUFFLE: False,
            MediaPlayerAttrs.PLAY_MEDIA_ACTION: list(MediaPlayAction),
        }

        _LOG.debug(
            "Plex instance created: %s", device_config.identifier
        )  # ─────────────────────────────────────────────────────────────────

    # ExternalClientDevice abstract method implementations
    # ─────────────────────────────────────────────────────────────────

    async def create_client(self) -> PlexWebsocket:
        """Create owned sessions; framework serializes this with recovery and cleanup."""
        self._accept_work = True
        self._websocket_ready.clear()
        self._http_session = requests.Session()
        try:
            self._plex = await self.run_blocking(self._get_plex_server)
            if self._plex is None:
                raise ConnectionError(f"Failed to connect to Plex server at {self.address}")
            # Supply the session: plexwebsocket neither closes it nor cleans it up
            # if its constructor fails after allocating one internally.
            self._websocket_session = aiohttp.ClientSession()
            return PlexWebsocket(
                plex_server=self._plex,
                callback=self._plex_ws_updates,
                subscriptions=["playing", "status", "progress"],
                session=self._websocket_session,
            )
        except BaseException:
            # Ownership has not yet transferred to ExternalClientDevice.
            # A close failure must not replace the startup error or turn a
            # cancelled connect into a normal False result in the framework.
            try:
                await self.cleanup_resources()
            except Exception:
                _LOG.exception("[%s] Failed to clean up client creation", self.identifier)
            raise

    async def connect_client(self) -> None:
        """Return only after transport and the required initial session snapshot are ready."""
        self._listen_task = self.event_loop.create_task(self._client.listen())
        try:
            await asyncio.wait_for(self._wait_for_websocket_connection(), timeout=5.0)
        except TimeoutError:
            raise ConnectionError("Plex WebSocket connection timed out") from None
        await self._update_session_state()
        if not self.check_client_connected():
            raise ConnectionError("Plex WebSocket ended during initialization")

    async def disconnect_client(self) -> None:
        """Stop callbacks and workers before cleanup_resources closes their sessions."""
        self._accept_work = False
        try:
            await self._close_websocket_gracefully()
        finally:
            self._plex_client = None
            self._reset_state()

    async def cleanup_resources(self) -> None:
        """Release owned resources after transport cleanup, including partial creation."""
        self._accept_work = False
        # A cancelled executor await does not stop its thread. Drain the shielded
        # futures before closing the HTTP session or allowing another generation.
        if self._executor_futures:
            await asyncio.gather(*self._executor_futures, return_exceptions=True)
            self._executor_futures.clear()
        try:
            if self._websocket_session is not None:
                await self._websocket_session.close()
        finally:
            self._websocket_session = None
            try:
                if self._http_session is not None:
                    self._http_session.close()
            finally:
                self._http_session = None
                self._plex = None
                self._plex_client = None
                self._reset_state()

    def check_client_connected(self) -> bool:
        """A connected flag is insufficient if the library's listener has exited."""
        return (
            self._client is not None
            and self._client.state == STATE_CONNECTED
            and self._listen_task is not None
            and not self._listen_task.done()
        )

    # ─────────────────────────────────────────────────────────────────
    # Helper methods
    # ─────────────────────────────────────────────────────────────────

    def _create_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Create a background task and track it."""
        task = self.event_loop.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def run_blocking(self, function: Callable[..., _T], *args: Any) -> _T:
        """Track executor work through caller cancellation so cleanup can drain it."""
        if not self._accept_work:
            raise ConnectionError("Plex resources are closing")
        future = self.event_loop.run_in_executor(None, function, *args)
        self._executor_futures.add(future)

        # Retrieve failures even if the awaiter was cancelled (e.g. timeline timeout).
        def finished(done: asyncio.Future[Any]) -> None:
            self._executor_futures.discard(done)
            if not done.cancelled():
                done.exception()

        future.add_done_callback(finished)
        return await asyncio.shield(future)

    async def _close_websocket_gracefully(self) -> None:
        """Cancel and await all consumers; close() alone cannot unblock an idle socket."""
        tasks = set(self._background_tasks)
        if self._listen_task is not None:
            tasks.add(self._listen_task)
        try:
            if self._client is not None:
                self._client.close()
        finally:
            for task in tasks:
                task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    _LOG.warning("[%s] Plex worker ended with error: %s", self.identifier, result)
            self._listen_task = None
            self._background_tasks.clear()

    async def _wait_for_websocket_connection(self) -> None:
        """Wait for the connected callback or fail promptly if listen() terminates."""
        if self._listen_task is None:
            raise ConnectionError("Plex WebSocket listener was not started")
        ready = self.event_loop.create_task(self._websocket_ready.wait())
        try:
            await asyncio.wait({ready, self._listen_task}, return_when=asyncio.FIRST_COMPLETED)
            if not self.check_client_connected():
                raise ConnectionError("Plex WebSocket listener stopped before connection")
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)

    async def _update_session_state(self) -> None:
        """Update session state asynchronously."""
        t0 = time.perf_counter()
        revision = self._session_revision
        session = await self.run_blocking(self.get_session_by_client_id, self.device_config.identifier)
        if revision != self._session_revision:
            return
        self._session = session
        elapsed = time.perf_counter() - t0
        if self._session:
            self._active_session_key = str(getattr(self._session, "sessionKey", "")) or None
            title = getattr(self._session, "title", "unknown")
            _LOG.info(
                "[%s] Active session found in %.2fs: %s",
                self.identifier,
                elapsed,
                title,
            )
            # Determine play state from the player
            play_state = "playing"
            players = getattr(self._session, "players", [])
            if players:
                play_state = getattr(players[0], "state", "playing")

            # PLAYING (not ON) so play/pause knows to pause on the first press after a connect.
            self._attributes[MediaPlayerAttrs.STATE] = {
                "paused": MediaStates.PAUSED,
                "buffering": MediaStates.BUFFERING,
            }.get(play_state, MediaStates.PLAYING)

            # Populate all media attributes so the remote sees correct info immediately
            media_type = media_content_type(self._session)

            duration = getattr(self._session, "duration", 0)
            self._attributes[MediaPlayerAttrs.MEDIA_DURATION] = int(
                duration / 1000 if isinstance(duration, (int, float)) else 0
            )
            self._attributes[MediaPlayerAttrs.MEDIA_TYPE] = media_type
            self._attributes[MediaPlayerAttrs.MEDIA_TITLE] = getattr(self._session, "title", "")

            artist, album = artist_album_labels(self._session)
            self._attributes[MediaPlayerAttrs.MEDIA_ARTIST] = artist
            self._attributes[MediaPlayerAttrs.MEDIA_ALBUM] = album

            url = self.get_artwork_url(self._session)
            self._attributes[MediaPlayerAttrs.MEDIA_IMAGE_URL] = url
            # With a fresh timestamp, so a reconnect (e.g. the remote waking from standby)
            # doesn't leave the previous position's old timestamp in place.
            position = getattr(self._session, "viewOffset", 0)
            self._set_media_position(position / 1000 if isinstance(position, (int, float)) else 0)
        else:
            _LOG.info("[%s] No active session (%.2fs)", self.identifier, elapsed)
            self._attributes[MediaPlayerAttrs.STATE] = MediaStates.OFF
            self._set_idle_media()
        self.push_update()

    def _set_media_position(self, seconds: float) -> None:
        """
        Record the playback position and when it was read.

        With media_position_updated_at the remote advances the progress bar itself between
        Plex's updates instead of jumping each time one arrives.
        """
        self._attributes[MediaPlayerAttrs.MEDIA_POSITION] = int(seconds)
        self._attributes[MediaPlayerAttrs.MEDIA_POSITION_UPDATED_AT] = datetime.now(tz=UTC).isoformat()

    def _set_idle_media(self) -> None:
        """Show the "Nothing playing on Plex" placeholder and clear the previous item's details."""
        self._attributes[MediaPlayerAttrs.MEDIA_POSITION_UPDATED_AT] = ""
        self._attributes.update(
            {
                MediaPlayerAttrs.MEDIA_IMAGE_URL: (
                    PLACEHOLDER_IDLE if getattr(self._device_config, "show_placeholders", True) else ""
                ),
                MediaPlayerAttrs.MEDIA_TITLE: "",
                MediaPlayerAttrs.MEDIA_ARTIST: "",
                MediaPlayerAttrs.MEDIA_ALBUM: "",
                MediaPlayerAttrs.MEDIA_TYPE: "",
                MediaPlayerAttrs.MEDIA_DURATION: 0,
                MediaPlayerAttrs.MEDIA_POSITION: 0,
                MediaPlayerAttrs.REPEAT: RepeatMode.OFF,
                MediaPlayerAttrs.SHUFFLE: False,
            }
        )
        self._session = None

    async def _show_idle_after_delay(self, revision: int) -> None:
        """Switch to the idle placeholder if nothing has started playing after a short wait."""
        await asyncio.sleep(IDLE_DELAY_SECONDS)
        if revision == self._session_revision and self._attributes.get(MediaPlayerAttrs.STATE) == MediaStates.OFF:
            self._set_idle_media()
            self.push_update()

    def _get_plex_server(self) -> PlexApiServer | None:
        """Get a reference to the PMS (stateless HTTP connection)."""
        config = self._device_config

        url = config.address
        _LOG.info("[%s] Attempting Plex server connection", self.identifier)
        t0 = time.perf_counter()
        try:
            if config.auth_token and not config.myplex_token:
                url = server_url(config.address, config.port, require_secure=config.require_secure)
                server = PlexApiServer(baseurl=url, token=config.auth_token, timeout=5, session=self._http_session)
            else:
                if config.myplex_token:
                    account = MyPlexAccount(token=config.myplex_token, session=self._http_session, timeout=5)
                else:
                    # Existing username/password configurations remain supported.
                    account = MyPlexAccount(config.username, config.password, session=self._http_session, timeout=5)
                resource = account.resource(config.server_name)
                # resource.connect() can return while its fast-connect threads still
                # use the session. Keep all dialing inside our tracked executor job.
                server = connect_resource(
                    resource, PlexApiServer, self._http_session, require_secure=config.require_secure
                )
            _LOG.info(
                "[%s] Plex server connected in %.2fs (baseurl=%s)",
                self.identifier,
                time.perf_counter() - t0,
                server._baseurl,
            )
            return server
        except Exception as ex:
            _LOG.error(
                "[%s] Cannot connect to %s after %.2fs: %s",
                self.identifier,
                url,
                time.perf_counter() - t0,
                ex,
            )
            return None

    def get_state(self) -> MediaStates:
        """Get state of device."""
        return self._attributes.get(MediaPlayerAttrs.STATE, MediaStates.OFF)

    def _reset_state(self) -> None:
        self._active_session_key = None
        self._session = None
        self._session_revision += 1
        self._session_notification = None
        # Reset state attributes to defaults
        self._attributes = {
            MediaPlayerAttrs.STATE: MediaStates.UNKNOWN,
            MediaPlayerAttrs.VOLUME: 0,
            MediaPlayerAttrs.MUTED: False,
            MediaPlayerAttrs.MEDIA_DURATION: 0,
            MediaPlayerAttrs.MEDIA_POSITION: 0,
            MediaPlayerAttrs.MEDIA_IMAGE_URL: "",
            MediaPlayerAttrs.MEDIA_TITLE: "",
            MediaPlayerAttrs.MEDIA_ARTIST: "",
            MediaPlayerAttrs.MEDIA_ALBUM: "",
            MediaPlayerAttrs.REPEAT: RepeatMode.OFF,
            MediaPlayerAttrs.SHUFFLE: False,
            MediaPlayerAttrs.PLAY_MEDIA_ACTION: list(MediaPlayAction),
        }

    def _plex_ws_updates(self, msgtype: str, data: Any, error: Any) -> None:
        """Handle WS Messages from PlexWebsocket."""
        if not getattr(self, "_accept_work", True):
            return
        # Handle connection state change signals from PlexWebsocket
        if msgtype == SIGNAL_CONNECTION_STATE:
            if data == STATE_CONNECTED:
                self._websocket_ready.set()
            else:
                self._websocket_ready.clear()
            _LOG.info("[%s] WebSocket connection state: %s", self.identifier, data)
            return

        # _LOG.debug("[%s] WebSocket message received: type=%s", self.identifier, msgtype)

        payload = None

        if msgtype == "playing":
            match data["type"]:
                case "playing" | "paused":
                    if data["PlaySessionStateNotification"]:
                        for item in data["PlaySessionStateNotification"]:
                            if item["clientIdentifier"] == self.device_config.identifier and self._follows_session(
                                item
                            ):
                                payload = item
                                break

                        if payload:
                            # Position-only events must not invalidate every HTTP fetch:
                            # on a slow server that would prevent metadata ever arriving.
                            notification = (
                                str(payload.get("sessionKey") or ""),
                                str(payload.get("ratingKey") or ""),
                                payload["state"],
                            )
                            if notification != self._session_notification or payload["state"] == "stopped":
                                self._session_revision += 1
                                self._session_notification = notification
                            revision = self._session_revision
                            # Update state immediately from websocket data
                            play_state = payload["state"]
                            view_offset = payload.get("viewOffset", 0)
                            _LOG.debug(
                                "[%s] Session update: state=%s, position=%.1fs",
                                self.identifier,
                                play_state,
                                view_offset / 1000,
                            )

                            if play_state == "stopped":
                                self._attributes[MediaPlayerAttrs.STATE] = MediaStates.OFF
                                self.push_update()
                                self._create_task(self._show_idle_after_delay(revision))
                            elif play_state == "paused":
                                media_position = view_offset / 1000
                                self._attributes[MediaPlayerAttrs.STATE] = MediaStates.PAUSED
                                self._set_media_position(media_position)
                                self._create_task(self._fetch_session_details(payload, self.identifier, revision))
                            elif play_state in ("playing", "buffering"):
                                media_position = view_offset / 1000
                                self._attributes[MediaPlayerAttrs.STATE] = MediaStates.PLAYING
                                self._set_media_position(media_position)
                                self._create_task(self._fetch_session_details(payload, self.identifier, revision))

        if error:
            _LOG.warning("[%s] WebSocket error: %s", self.identifier, error)

    def _follows_session(self, payload: dict) -> bool:
        """
        Decide whether a websocket notification is about the session the remote shows.

        Plex can keep a previous session listed on the same player (e.g. the song before
        a TV show) and may still send a late paused/stopped notification for it. Acting
        on that would flip the remote back to the old item or switch it off while the
        new one plays. So a different session is only adopted when it starts playing or
        buffering, or when nothing is active; its pause/stop notifications are ignored.
        """
        key = str(payload.get("sessionKey") or "")
        state = payload.get("state")
        if not key or key == self._active_session_key or self._active_session_key is None:
            # Retain the stopped key so late notifications cannot adopt an old session.
            self._active_session_key = key or self._active_session_key
            return True
        if state in ("playing", "buffering"):
            self._active_session_key = key
            return True
        _LOG.debug(
            "[%s] Ignoring %s for session %s (showing session %s)",
            self.identifier,
            state,
            key,
            self._active_session_key,
        )
        return False

    async def _fetch_session_details(self, payload: dict, identifier: str, revision: int) -> None:
        """Fetch full session details without blocking the event loop."""
        t0 = time.perf_counter()
        _LOG.debug("[%s] Fetching session details...", identifier)
        try:
            # Run blocking Plex HTTP call in a thread pool executor
            session = await self.run_blocking(
                self.get_session_by_client_id,
                self.device_config.identifier,
                payload,
            )

            if revision != self._session_revision:
                return

            if not session:
                _LOG.debug(
                    "[%s] No session found (%.2fs)",
                    identifier,
                    time.perf_counter() - t0,
                )
                return

            _LOG.debug(
                "[%s] Session details fetched in %.2fs: %s",
                identifier,
                time.perf_counter() - t0,
                getattr(session, "title", "unknown"),
            )

            self._session = session

            media_type = media_content_type(session)

            # Build updated data with safe attribute access
            duration = getattr(session, "duration", 0)
            title = getattr(session, "title", "")
            duration_seconds = int(duration / 1000 if isinstance(duration, (int, float)) else 0)

            # Update attributes dict
            self._attributes[MediaPlayerAttrs.MEDIA_DURATION] = duration_seconds
            self._attributes[MediaPlayerAttrs.MEDIA_TYPE] = media_type
            self._attributes[MediaPlayerAttrs.MEDIA_TITLE] = title

            # Always (re)set, so switching to something without these (a movie, or a live TV
            # programme without episode numbers) clears the previous item's labels.
            artist, album = artist_album_labels(session)
            self._attributes[MediaPlayerAttrs.MEDIA_ARTIST] = artist
            self._attributes[MediaPlayerAttrs.MEDIA_ALBUM] = album

            # Get artwork URL
            url = self.get_artwork_url(session)
            self._attributes[MediaPlayerAttrs.MEDIA_IMAGE_URL] = url

            # Notify entities that state changed
            self.push_update()

        except Exception as ex:
            _LOG.error(
                "Failed to fetch session details for %s: %s",
                identifier,
                ex,
                exc_info=True,
            )

    def _get_artwork_url(self, session: Any) -> str:
        """Get artwork URL based on configuration, falling back to the next best image."""
        try:
            if session.type == "episode":
                path = episode_artwork_path(session, self._device_config.tv_selection)
                return self.build_plex_url(path) if path else ""
            if session.type == "movie":
                path = movie_artwork_path(session, self._device_config.movie_selection)
                return self.build_plex_url(path) if path else ""
            # Movie preferences do not apply to music. Prefer the track/album cover.
            for attribute in ("thumb", "parentThumb", "grandparentThumb", "art"):
                path = getattr(session, attribute, None)
                if path:
                    return self.build_plex_url(path)
            return ""
        except (AttributeError, KeyError) as ex:
            _LOG.debug("Error getting artwork URL, using fallback: %s", ex)
            # Fallback to default artwork
            try:
                if session.type == "episode":
                    return self.build_plex_url(session.grandparentThumb)
                else:
                    return session.posterUrl
            except (AttributeError, KeyError):
                return ""

    def get_artwork_url(self, item: Any) -> str:
        """Get configured artwork, optionally falling back to a media placeholder."""
        url = self._get_artwork_url(item)
        if not url and getattr(self._device_config, "show_placeholders", True):
            return placeholder_image(item)
        return url or ""

    def build_image_url(self, path: str, size: int) -> str:
        """Use Plex's image transcoder to bound artwork size without cropping."""
        if path.startswith("data:"):
            return resized_placeholder(path, size)
        if self._plex:
            return self._plex.transcodeImage(path, height=size, width=size, minSize=False, upscale=False)
        return self.build_plex_url(path)

    def build_plex_url(self, path: str) -> str:
        """Build a plex url from config and supplied path."""
        if not path:
            _LOG.warning("Empty path provided to build_plex_url")
            return ""
        # Some metadata (e.g. Live TV guide artwork) is an absolute URL on another host;
        # use it as-is rather than prefixing the server address or sending it the token.
        if path.startswith(("http://", "https://")):
            return path

        if self._plex is not None:
            # Preserve the discovered HTTPS hostname and resource-specific token.
            return self._plex.url(path, includeToken=True)
        config = self._device_config
        address = server_url(config.address, config.port, require_secure=config.require_secure)
        separator = "&" if "?" in path else "?"
        return f"{address}{path}{separator}X-Plex-Token={config.auth_token}"

    def get_players(self) -> list[Any]:
        """Get active players from session."""
        self._players = []
        if self._plex:
            for session in self._plex.sessions():
                for player in session.players:
                    self._players.append(player)
        return self._players

    def get_session_by_client_id(self, identifier: str, payload: dict | None = None) -> PlexSession | None:
        """
        Get the session playing on this client.

        Plex can list more than one session for the same player for a while (e.g. the
        previous song after switching to a TV show), so taking the first match can show
        the old item. When the websocket notification is supplied, its sessionKey (then
        ratingKey) picks the right one; otherwise a playing session is preferred.
        """
        if not self._plex:
            return None
        t0 = time.perf_counter()
        try:
            sessions = self._plex.sessions()
            elapsed = time.perf_counter() - t0
            _LOG.debug(
                "[%s] Fetched %d session(s) from Plex in %.2fs",
                identifier,
                len(sessions),
                elapsed,
            )
            matches = [
                session
                for session in sessions
                if any(p.machineIdentifier == identifier and p.local is True for p in session.players)
            ]
            return pick_session(matches, payload)
        except Exception as ex:
            _LOG.error(
                "[%s] Failed to fetch sessions after %.2fs: %s",
                identifier,
                time.perf_counter() - t0,
                ex,
            )
            raise

    def get_plex_client(self) -> PlexClient | None:
        """Get client from session for sending playback commands."""
        if self._session:
            try:
                self._plex_client = self._session.player
                self._plex_client.proxyThroughServer(True, self._plex)

                return self._plex_client
            except Exception as ex:
                _LOG.error(
                    "Unable to connect to client (%s) %s",
                    self._session.player.device,
                    ex,
                )
        # self.events.emit(DeviceEvents.UPDATE, self.identifier, {MediaAttr.STATE: self.get_state()})
        return None

    async def resolve_client(self, *, refresh: bool = False) -> PlexClient | None:
        """Prefer an advertised Companion endpoint, even when the player is idle.

        Session players only carry enough information for server-proxied commands.
        Discovery is read-only; failed commands are never retried on another route
        because a timeout can occur after the player has already acted.
        """
        if not self._accept_work or self._plex is None:
            raise ConnectionError("Plex server is unavailable")
        if self._plex_client is not None and not refresh:
            return self._plex_client
        plex = self._plex
        try:
            clients = await self.run_blocking(plex.clients)
        except (requests.RequestException, PlexApiException) as ex:
            _LOG.debug("[%s] Client discovery unavailable: %s", self.identifier, ex)
            clients = []
        if not self._accept_work or self._plex is not plex:
            raise ConnectionError("Plex resources changed during discovery")
        client = next((client for client in clients if client.machineIdentifier == self.identifier), None)
        # Do not reuse a stale advertised endpoint after a fresh discovery.
        self._plex_client = client if client is not None else self.get_plex_client()
        return self._plex_client

    async def async_play_media(
        self,
        media_id: int,
        action: str = MediaPlayAction.PLAY_NOW,
        media_type: str | None = None,
        playlist_id: int | None = None,
    ) -> None:
        """Play library media, or insert it into the configured player's current queue."""
        if action not in tuple(MediaPlayAction):
            raise ValueError("Invalid play action")
        client = await self.resolve_client(refresh=True)
        plex = self._plex
        if client is None or plex is None:
            raise ConnectionError("No Companion player available; open Plex and enable remote control")

        def play() -> None:
            item = plex.fetchItem(f"/playlists/{media_id}" if media_type == "playlist" else media_id)
            if item.type not in ("movie", "episode", "track", "album", "artist", "playlist"):
                raise Unsupported("This library item cannot be played")
            if action != MediaPlayAction.PLAY_NOW:
                # Require a fresh player response, never a cached session/queue ID.
                timeline = self._read_timeline(client, include_stopped=True)
                if timeline is not None:
                    mtype = getattr(item, "playlistType", None) or item.listType
                    mtype = "music" if mtype == "audio" else mtype
                    if mtype != timeline.type:
                        raise Unsupported("Cannot mix media types in the active play queue")
                    queue = self._player_queue(plex, timeline)
                    if queue is None:
                        raise Unsupported("The player did not report an editable play queue")
                    queue.addItem(item, playNext=action == MediaPlayAction.PLAY_NEXT)
                    client.refreshPlayQueue(queue.playQueueID, timeline.type)
                    return
                # An idle player has no queue: enqueue starts a new one.
            if item.type == "track":
                # Preserve the album/playlist order and selected track instead of a
                # one-song queue. Passing a PlayQueue to playMedia avoids a second queue.
                source = plex.fetchItem(f"/playlists/{playlist_id}") if playlist_id else item.album()
                if playlist_id and (
                    source.playlistType != "audio" or not any(t.ratingKey == item.ratingKey for t in source.items())
                ):
                    raise Unsupported("The track is no longer in this music playlist")
                queue = plex.createPlayQueue(source, startItem=item)
                client.playMedia(queue, offset=0)
            else:
                client.playMedia(item, offset=0)

        await self.run_blocking(self._mutate_queue, play)

    def _mutate_queue(self, function: Callable[[], _T]) -> _T:
        with self._queue_lock:
            return function()

    @staticmethod
    def _player_queue(plex: PlexApiServer, timeline: ClientTimeline) -> PlayQueue | None:
        """Only edit a queue belonging to this server and reported by this player."""
        if timeline.machineIdentifier and timeline.machineIdentifier != plex.machineIdentifier:
            raise Unsupported("The player is using a different Plex server")
        if not timeline.playQueueID:
            return None
        return PlayQueue.get(plex, timeline.playQueueID, own=True)

    async def async_clear_playlist(self) -> None:
        """Stop playback and remove every item from the player's queue, not a saved playlist."""
        client = await self.resolve_client()
        plex = self._plex
        if client is None or plex is None:
            raise ConnectionError("No Companion player available")

        def clear() -> None:
            timeline = self._read_timeline(client, include_stopped=True)
            if timeline is None:
                return
            queue = self._player_queue(plex, timeline)
            if queue is None:
                raise Unsupported("The player did not report an editable play queue")
            client.stop(timeline.type)
            queue.clear()
            client.refreshPlayQueue(queue.playQueueID, timeline.type)

        await self.run_blocking(self._mutate_queue, clear)

    @staticmethod
    def _read_timeline(client: PlexClient, include_stopped: bool = False) -> ClientTimeline | None:
        """Poll without PlexAPI's one-second timeline cache."""
        timelines = client.sendCommand(ClientTimeline.key, wait=0)
        stopped = None
        for data in timelines if timelines is not None else []:
            timeline = ClientTimeline(client, data)
            if timeline.type in ("video", "music", "photo") and timeline.state != "stopped":
                return timeline
            if include_stopped and timeline.playQueueID and timeline.type in ("video", "music", "photo"):
                stopped = timeline
        return stopped

    async def _player_timeline(self, client: PlexClient) -> ClientTimeline | None:
        try:
            timeline = await asyncio.wait_for(
                self.run_blocking(self._read_timeline, client), timeout=PLAYER_STATE_TIMEOUT
            )
        except Exception as ex:
            _LOG.debug("[%s] Player timeline unavailable, using cached state: %s", self.identifier, ex)
            return None
        if timeline is not None:
            if timeline.repeat in (0, 1, 2):
                self._attributes[MediaPlayerAttrs.REPEAT] = {0: RepeatMode.OFF, 1: RepeatMode.ONE, 2: RepeatMode.ALL}[
                    timeline.repeat
                ]
            if timeline.shuffle is not None:
                self._attributes[MediaPlayerAttrs.SHUFFLE] = timeline.shuffle
            self.push_update()
        return timeline

    def _playback_type(self, timeline: ClientTimeline | None) -> str:
        mtype = getattr(timeline, "type", None)
        if mtype in ("video", "music", "photo"):
            return mtype
        return "music" if getattr(self._session, "type", None) == "track" else "video"

    async def async_player_command(self, method: str, *args: Any) -> None:
        """Send a transport command using the active media type, including music."""
        client = await self.resolve_client()
        if client is None:
            raise ConnectionError("No Companion player available")
        timeline = await self._player_timeline(client)
        await self.run_blocking(getattr(client, method), *args, self._playback_type(timeline))
        if method == "setRepeat":
            self._attributes[MediaPlayerAttrs.REPEAT] = {0: RepeatMode.OFF, 1: RepeatMode.ONE, 2: RepeatMode.ALL}[
                args[0]
            ]
        elif method == "setShuffle":
            self._attributes[MediaPlayerAttrs.SHUFFLE] = bool(args[0])
        self.push_update()

    # ─────────────────────────────────────────────────────────────────
    # Properties
    # ─────────────────────────────────────────────────────────────────

    @property
    def identifier(self) -> str:
        """Return device identifier."""
        return self._device_config.identifier

    @property
    def name(self) -> str:
        """Return device name."""
        return self._device_config.name

    @property
    def address(self) -> str:
        """Return device address."""
        return self._device_config.address

    @property
    def log_id(self) -> str:
        """Return log identifier for this device."""
        return f"PlexServer[{self.identifier}]"

    @property
    def available(self) -> bool:
        """Return True if device is available (connected)."""
        return self.is_connected

    @property
    def is_on(self) -> bool | None:
        """Whether the player is on (has active session)."""
        state = self._attributes.get(MediaPlayerAttrs.STATE)
        return state not in [MediaStates.OFF, MediaStates.UNKNOWN, None]

    @property
    def play_state(self) -> str | None:
        """Return the play state of the device."""
        state = self._attributes.get(MediaPlayerAttrs.STATE)
        if state == MediaStates.PLAYING:
            return "playing"
        elif state == MediaStates.BUFFERING:
            return "buffering"
        elif state == MediaStates.PAUSED:
            return "paused"
        elif state == MediaStates.OFF:
            return "stopped"
        return None

    async def async_toggle_play_pause(self) -> None:
        """
        Pause if the player is playing, otherwise play.

        The cached state can lag the player (a connect, buffering, or a change made with the
        TV's own remote), and acting on a stale state needed a second press. So the player's
        own timeline is asked first, with a short timeout, falling back to the cached state.
        Unknown states play. The media type from the timeline is passed along too: plexapi
        defaults play()/pause() to "video", which some players ignore during music.
        """
        client = await self.resolve_client()
        if client is None:
            raise ConnectionError("No Companion player available")

        timeline = await self._player_timeline(client)
        state = getattr(timeline, "state", None) or self.play_state
        mtype = self._playback_type(timeline)
        action = client.pause if state in ("playing", "buffering") else client.play
        _LOG.debug("[%s] Play/pause: player state %s -> %s (%s)", self.identifier, state, action.__name__, mtype)
        await self.run_blocking(lambda: action(mtype))

    @property
    def device_config(self) -> PlexConfig:
        """Return device configuration."""
        return self._device_config

    @property
    def host(self) -> str:
        """Return the host of the device as string."""
        return self._device_config.identifier

    @property
    def state(self) -> MediaStates:
        """Return the cached state of the device."""
        return self.get_state()

    @property
    def is_volume_muted(self) -> bool:
        """Return boolean if volume is currently muted."""
        return self._attributes.get(MediaPlayerAttrs.MUTED, False)

    @property
    def volume_level(self) -> float:
        """Volume level of the media player (0..100)."""
        return self._attributes.get(MediaPlayerAttrs.VOLUME, 0)

    @property
    def media_image_url(self) -> str:
        """Image url of current playing media."""
        return self._attributes.get(MediaPlayerAttrs.MEDIA_IMAGE_URL, "")

    @property
    def client(self) -> PlexClient | None:
        """Return Plex Client for sending playback commands."""
        if not self._plex_client:
            self._plex_client = self.get_plex_client()
        return self._plex_client

    def get_media_player_attributes(self) -> dict:
        """
        Return current device state as a dict keyed by MediaPlayer Attributes enum.

        Entities call this inside ``sync_state()`` to pull fresh state from the device.

        Whenever nothing is playing (OFF) and no artwork is set, the idle placeholder is
        filled in here. Every update to the remote passes through this method, so this
        covers every path to that state (stop, startup, a reconnect that resets the
        attributes) rather than relying on each one to set it. Not while UNKNOWN: the
        remote doesn't show artwork then, and since only changed attributes are sent, an
        image sent during UNKNOWN wouldn't be re-sent when the state then becomes OFF.

        :return: Shallow copy of the current attributes dict.
        """
        attrs = dict(self._attributes)
        # Without a duration (Live TV reports position 0 on every update) a timestamp would make
        # the remote count up from 0 and snap back with each update, so clear it without one.
        if not attrs.get(MediaPlayerAttrs.MEDIA_DURATION):
            # Updates merge attributes: omission (or None, filtered by the framework)
            # would leave the previous item's timestamp on the remote.
            attrs[MediaPlayerAttrs.MEDIA_POSITION_UPDATED_AT] = ""
        if (
            attrs.get(MediaPlayerAttrs.STATE) == MediaStates.OFF
            and not attrs.get(MediaPlayerAttrs.MEDIA_IMAGE_URL)
            and getattr(self._device_config, "show_placeholders", True)
        ):
            attrs[MediaPlayerAttrs.MEDIA_IMAGE_URL] = PLACEHOLDER_IDLE
        image = attrs.get(MediaPlayerAttrs.MEDIA_IMAGE_URL) or ""
        for attribute, size in IMAGE_SIZES.items():
            attrs[attribute] = self.build_image_url(image, size) if image else ""
        if image:
            attrs[MediaPlayerAttrs.MEDIA_IMAGE_URL] = self.build_image_url(image, 480)
        return attrs
