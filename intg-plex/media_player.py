"""
Media-player entity functions.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from typing import Any

from plexapi.exceptions import Unsupported
from requests import RequestException
from ucapi import (
    BrowseOptions,
    BrowseResults,
    SearchOptions,
    SearchResults,
    StatusCodes,
    media_player,
)
from ucapi.media_player import Commands, DeviceClasses, Options
from ucapi_framework import create_entity_id
from ucapi_framework.entities import MediaPlayerEntity

import browser as plex_browser
from const import PLEX_FEATURES, PLEX_SIMPLE_COMMANDS, PlexConfig
from plex import PlexServer

_LOG = logging.getLogger(__name__)


class PlexMediaPlayer(MediaPlayerEntity):
    """Representation of a Plex Media Player entity."""

    def __init__(self, config_device: PlexConfig, device: PlexServer):
        """Initialize the class."""
        self._device: PlexServer = device
        _LOG.debug("PlexMediaPlayer init")

        entity_id = create_entity_id(media_player.EntityTypes.MEDIA_PLAYER, config_device.identifier)
        options = {Options.SIMPLE_COMMANDS: list(PLEX_SIMPLE_COMMANDS.keys())}
        super().__init__(
            entity_id,
            config_device.name,
            PLEX_FEATURES,
            {
                media_player.Attributes.STATE: media_player.States.UNKNOWN,
                media_player.Attributes.VOLUME: 0,
                media_player.Attributes.MEDIA_DURATION: 0,
                media_player.Attributes.MEDIA_POSITION: 0,
                media_player.Attributes.MEDIA_IMAGE_URL: "",
                media_player.Attributes.MEDIA_TITLE: "",
                media_player.Attributes.MEDIA_ARTIST: "",
                media_player.Attributes.MEDIA_ALBUM: "",
            },
            device_class=DeviceClasses.SPEAKER,
            options=options,
            cmd_handler=self.command_handler,
        )

        # Subscribe to device push updates — sync_state() is called on every push_update()
        self.subscribe_to_device(device)

    async def sync_state(self) -> None:
        """
        Sync entity state from device.

        Called automatically when the device calls push_update() or on reconnect.
        Reads fresh state from the device and pushes changes to the Remote.
        """
        attrs = self._device.get_media_player_attributes()
        self.update(attrs)

    async def command_handler(
        self,
        _entity: MediaPlayerEntity,
        cmd_id: str,
        params: dict[str, Any] | None,
        _: Any | None = None,
    ) -> StatusCodes:
        """
        Media-player entity command handler.

        Called by the integration-API if a command is sent to a configured media-player entity.

        :param cmd_id: command
        :param params: optional command parameters
        :return: status code of the command request
        """
        _LOG.info("Got %s command request: %s %s", self.id, cmd_id, params)

        if self._device is None:
            _LOG.warning("No Plex instance for entity: %s", self.id)
            return StatusCodes.SERVICE_UNAVAILABLE

        # Browse-to-play must also work while the target player is idle.
        if cmd_id == Commands.PLAY_MEDIA:
            return await self._handle_play_media(params)

        try:
            client = await self._device.resolve_client()
            if client is None:
                return StatusCodes.SERVICE_UNAVAILABLE
            if cmd_id == Commands.VOLUME:
                if params:
                    volume = params.get("volume")
                    await self._device.run_blocking(client.setVolume, volume)
                    self.set_muted(False)
                    self.set_volume(volume, update=True)
            elif cmd_id == Commands.PLAY_PAUSE or cmd_id == Commands.CURSOR_ENTER:
                await self._device.async_toggle_play_pause()
            elif cmd_id == Commands.MUTE:
                await self._device.run_blocking(client.setVolume, 0)
                self.set_muted(True, update=True)
            elif cmd_id == Commands.STOP:
                await self._device.run_blocking(client.stop)
            elif cmd_id in [Commands.NEXT, Commands.CURSOR_RIGHT]:
                await self._device.run_blocking(client.moveRight)
            elif cmd_id in [Commands.PREVIOUS, Commands.CURSOR_LEFT]:
                await self._device.run_blocking(client.stepBack)
            elif cmd_id == Commands.HOME:
                await self._device.run_blocking(client.goToHome)
            elif cmd_id == Commands.FAST_FORWARD:
                await self._device.run_blocking(client.skipNext)
            elif cmd_id == Commands.REWIND:
                await self._device.run_blocking(client.skipPrevious)
            elif cmd_id == Commands.SEEK:
                if params:
                    media_position = params.get("media_position", 0)
                    await self._device.run_blocking(client.seekTo, media_position * 1000)
            elif cmd_id in [Commands.MENU, Commands.BACK]:
                await self._device.run_blocking(client.goBack)
            elif cmd_id == Commands.CONTEXT_MENU:
                await self._device.run_blocking(client.contextMenu)
            # elif cmd_id == Commands.CURSOR_ENTER:
            #     client.select()
            elif (
                cmd_id == Commands.FUNCTION_YELLOW
                or cmd_id == Commands.FUNCTION_GREEN
                or cmd_id == Commands.FUNCTION_BLUE
                or cmd_id == Commands.FUNCTION_RED
                or cmd_id == Commands.CHANNEL_DOWN
                or cmd_id == Commands.CHANNEL_UP
            ):
                return StatusCodes.OK
            else:
                return StatusCodes.NOT_IMPLEMENTED
            return StatusCodes.OK
        except Unsupported:
            return StatusCodes.NOT_IMPLEMENTED
        except (ConnectionError, RequestException) as ex:
            _LOG.warning("Plex player unavailable: %s", ex)
            return StatusCodes.SERVICE_UNAVAILABLE
        except Exception as ex:
            _LOG.error("Plex command %s failed: %s", cmd_id, ex)
            return StatusCodes.SERVER_ERROR

    async def _handle_play_media(self, params: dict | None) -> StatusCodes:
        """Fetch the requested media item from Plex and start playback on the client."""
        if not params or not (media_id := params.get("media_id")):
            _LOG.warning("play_media called without media_id")
            return StatusCodes.BAD_REQUEST

        # Browse IDs are Plex library rating keys, never arbitrary URLs or commands.
        if not isinstance(media_id, str) or not media_id.isascii() or not media_id.isdecimal():
            return StatusCodes.BAD_REQUEST
        try:
            rating_key = int(media_id)
        except ValueError:
            return StatusCodes.BAD_REQUEST
        if rating_key <= 0:
            return StatusCodes.BAD_REQUEST

        try:
            await self._device.async_play_media(rating_key)
            return StatusCodes.OK
        except Unsupported:
            return StatusCodes.NOT_IMPLEMENTED
        except (ConnectionError, RequestException) as ex:
            _LOG.warning("play_media: player unavailable: %s", ex)
            return StatusCodes.SERVICE_UNAVAILABLE
        except Exception as ex:
            _LOG.error("play_media failed for media_id=%s: %s", media_id, ex)
            return StatusCodes.SERVER_ERROR

    async def browse(self, options: BrowseOptions) -> BrowseResults | StatusCodes:
        """
        Handle a browse_media request from the remote.

        Delegates to the browser module which translates the browse hierarchy
        into plexapi calls and returns BrowseResults.
        """
        if self._device is None or self._device._plex is None:
            _LOG.warning("browse called but no Plex device is connected")
            return StatusCodes.SERVICE_UNAVAILABLE

        return await plex_browser.browse(self._device, options)

    async def search(self, options: SearchOptions) -> SearchResults | StatusCodes:
        """
        Handle a search_media request from the remote.

        Delegates to the browser module which runs a Plex library search
        and returns SearchResults.
        """
        if self._device is None or self._device._plex is None:
            _LOG.warning("search called but no Plex device is connected")
            return StatusCodes.SERVICE_UNAVAILABLE

        return await plex_browser.search(self._device, options)
