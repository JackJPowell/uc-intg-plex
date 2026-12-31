"""
Remote entity functions.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging
from typing import Any

from plexapi.exceptions import Unsupported
from requests import RequestException
from ucapi import EntityTypes, StatusCodes
from ucapi.media_player import Commands as MediaPlayerCommands
from ucapi.media_player import States as MediaStates
from ucapi.remote import Attributes, Features
from ucapi.remote import States as RemoteStates
from ucapi_framework import create_entity_id
from ucapi_framework.entities import RemoteEntity

from const import (
    PLEX_REMOTE_BUTTONS_MAPPING,
    PLEX_REMOTE_SIMPLE_COMMANDS,
    PLEX_REMOTE_UI_PAGES,
    PlexConfig,
)
from plex import PlexServer

_LOG = logging.getLogger(__name__)


PLEX_REMOTE_STATE_MAPPING = {
    MediaStates.OFF: RemoteStates.OFF,
    MediaStates.ON: RemoteStates.ON,
    MediaStates.STANDBY: RemoteStates.ON,
    MediaStates.PLAYING: RemoteStates.ON,
    MediaStates.PAUSED: RemoteStates.ON,
}


class PlexRemote(RemoteEntity):
    """Representation of a Plex Remote entity."""

    def __init__(self, config_device: PlexConfig, device: PlexServer):
        """Initialize the class."""
        self._device: PlexServer = device
        _LOG.debug("PlexRemote init")
        entity_id = create_entity_id(EntityTypes.REMOTE, config_device.identifier)
        features = [Features.SEND_CMD, Features.ON_OFF]
        attributes = {Attributes.STATE: RemoteStates.UNKNOWN}
        super().__init__(
            entity_id,
            config_device.name,
            features,
            attributes,
            simple_commands=PLEX_REMOTE_SIMPLE_COMMANDS,
            button_mapping=PLEX_REMOTE_BUTTONS_MAPPING,
            ui_pages=PLEX_REMOTE_UI_PAGES,
            cmd_handler=self.command_handler,
        )

        # Subscribe to device push updates — sync_state() is called on every push_update()
        self.subscribe_to_device(device)

    async def sync_state(self) -> None:
        """
        Sync remote state from device.

        Maps the shared MediaPlayer state from the device to a RemoteState and
        pushes the change to the Remote. Called automatically on push_update() or reconnect.
        """
        device_state = self._device.get_state()
        remote_state = PLEX_REMOTE_STATE_MAPPING.get(device_state, RemoteStates.UNKNOWN)
        self.set_state(remote_state, update=True)

    def get_int_param(self, param: str, params: dict[str, Any] | None, default: int) -> int:
        """Get parameter in integer format."""
        if params is None:
            return default
        value = params.get(param, default)
        if isinstance(value, str) and len(value) > 0:
            return int(float(value))
        return default

    async def command_handler(
        self,
        _entity: RemoteEntity,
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

        repeat = self.get_int_param("repeat", params, 1)

        for _i in range(repeat):
            status = await self.handle_command(cmd_id, params)
            if status != StatusCodes.OK:
                return status
        return StatusCodes.OK

    async def handle_command(self, cmd_id: str, params: dict[str, Any] | None = None) -> StatusCodes:
        """Handle command."""
        params = params or {}
        # hold = self.get_int_param("hold", params, 0)
        delay = self.get_int_param("delay", params, 0)
        command = params.get("command", "")

        client = self._device.client
        if client is None:
            _LOG.warning("No Plex client available for entity: %s", self.id)
            return StatusCodes.SERVICE_UNAVAILABLE

        try:
            if command == MediaPlayerCommands.VOLUME:
                await self._device.async_player_command("setVolume", params.get("volume", 0))
            elif command == MediaPlayerCommands.PLAY_PAUSE:
                await self._device.async_toggle_play_pause()
            elif command == MediaPlayerCommands.MUTE:
                await self._device.async_player_command("setVolume", 0)
            elif command == MediaPlayerCommands.STOP:
                await self._device.async_player_command("stop")
            elif command == MediaPlayerCommands.NEXT:
                await self._device.async_player_command("skipNext")
            elif command == MediaPlayerCommands.PREVIOUS:
                await self._device.async_player_command("skipPrevious")
            elif command == MediaPlayerCommands.CURSOR_RIGHT:
                await self._device.run_blocking(client.moveRight)
            elif command == MediaPlayerCommands.CURSOR_LEFT:
                await self._device.run_blocking(client.moveLeft)
            elif command == MediaPlayerCommands.CURSOR_UP:
                await self._device.run_blocking(client.moveUp)
            elif command == MediaPlayerCommands.CURSOR_DOWN:
                await self._device.run_blocking(client.moveDown)
            elif command == MediaPlayerCommands.CURSOR_ENTER:
                await self._device.run_blocking(client.select)
            elif command == MediaPlayerCommands.HOME:
                await self._device.run_blocking(client.goToHome)
            elif command == MediaPlayerCommands.FAST_FORWARD:
                await self._device.async_player_command("stepForward")
            elif command == MediaPlayerCommands.REWIND:
                await self._device.async_player_command("stepBack")
            elif command == MediaPlayerCommands.SEEK:
                media_position = params.get("media_position", 0)
                await self._device.async_player_command("seekTo", media_position * 1000)
            elif command == MediaPlayerCommands.MENU or command == MediaPlayerCommands.BACK:
                await self._device.run_blocking(client.goBack)
            elif command == MediaPlayerCommands.CONTEXT_MENU:
                await self._device.run_blocking(client.contextMenu)
            elif (
                command == MediaPlayerCommands.FUNCTION_YELLOW
                or command == MediaPlayerCommands.FUNCTION_GREEN
                or command == MediaPlayerCommands.FUNCTION_BLUE
                or command == MediaPlayerCommands.FUNCTION_RED
                or command == MediaPlayerCommands.CHANNEL_DOWN
                or command == MediaPlayerCommands.CHANNEL_UP
            ):
                return StatusCodes.OK
            else:
                return StatusCodes.NOT_IMPLEMENTED

            if delay > 0:
                await asyncio.sleep(delay)
            return StatusCodes.OK
        except Unsupported:
            return StatusCodes.NOT_IMPLEMENTED
        except (ConnectionError, RequestException):
            return StatusCodes.SERVICE_UNAVAILABLE
        except Exception as ex:
            _LOG.warning("Plex remote command %s failed: %s", command, ex)
            return StatusCodes.SERVER_ERROR
