"""Exercise server details and typed device configuration across setup screens."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from ucapi import IntegrationSetupError, RequestUserInput, SetupComplete, SetupError

from const import PlexConfig
from setup import PlexSetupFlow


class SetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = Mock()
        config.all.return_value = []
        config.contains.return_value = False
        self.flow = PlexSetupFlow(config, driver=Mock())

    async def test_retry_and_client_selection_preserve_myplex_server_details(self):
        player = SimpleNamespace(machineIdentifier="player", local=True, product="Android", title="Living Room")
        server = SimpleNamespace(
            _baseurl="http://plex.test",
            sessions=Mock(side_effect=[[], [SimpleNamespace(players=[player])]]),
        )
        with patch("setup.get_server", return_value=server) as connect:
            form = await self.flow.query_device({"username": "user", "password": "secret", "server": "Home Plex"})
            self.assertIsInstance(form, RequestUserInput)
            self.assertIsInstance(self.flow._pending_device_config, PlexConfig)
            self.flow.config.add_or_update.assert_not_called()

            form = await self.flow._handle_user_data_response(SimpleNamespace(input_values={"retry": True}))
            self.assertIsInstance(form, RequestUserInput)
            self.assertEqual(connect.call_args.kwargs["server_name"], "Home Plex")
            self.assertEqual(connect.call_args.kwargs["username"], "user")
            self.assertEqual(connect.call_args.kwargs["password"], "secret")

        form = await self.flow._handle_user_data_response(SimpleNamespace(input_values={"player": "player"}))
        self.assertIsInstance(form, RequestUserInput)
        self.assertIsInstance(self.flow._pending_device_config, PlexConfig)
        with patch.object(self.flow, "_await_setup_completion", new_callable=AsyncMock):
            completed = await self.flow._handle_user_data_response(
                SimpleNamespace(input_values={"tv_selection": "tv-poster-episode", "show_placeholders": False})
            )
        self.assertIsInstance(completed, SetupComplete)
        result = self.flow.config.add_or_update.call_args.args[0]
        self.assertIsInstance(result, PlexConfig)
        self.assertEqual(result.identifier, "player")
        self.assertEqual(result.server_name, "Home Plex")
        self.assertEqual(result.address, "http://plex.test")
        self.assertEqual(result.tv_selection, "tv-poster-episode")
        self.assertFalse(result.show_placeholders)

    async def test_connection_error_is_returned_without_reading_server_attributes(self):
        error = SetupError(error_type=IntegrationSetupError.CONNECTION_REFUSED)
        with patch("setup.get_server", return_value=error):
            self.assertIs(await self.flow.query_device({"address": "plex.test", "auth_token": "token"}), error)
        self.assertIsNone(self.flow._pending_device_config)

    async def test_final_player_identity_conflict_is_rejected_without_saving(self):
        player = SimpleNamespace(machineIdentifier="player", local=True, product="Android", title="Living Room")
        server = SimpleNamespace(_baseurl="http://plex.test", sessions=Mock(return_value=[]))
        server.sessions.return_value = [SimpleNamespace(players=[player])]
        with patch("setup.get_server", return_value=server):
            await self.flow.query_device({"address": "plex.test", "auth_token": "token"})
        await self.flow._handle_user_data_response(SimpleNamespace(input_values={"player": "player"}))
        self.flow.config.contains.side_effect = lambda identifier: identifier == "player"
        with patch.object(self.flow, "_await_setup_completion", new_callable=AsyncMock) as complete:
            result = await self.flow._handle_user_data_response(
                SimpleNamespace(input_values={"show_placeholders": True})
            )
        self.assertIsInstance(result, SetupError)
        self.flow.config.contains.assert_called_with("player")
        self.flow.config.add_or_update.assert_not_called()
        complete.assert_not_awaited()
        self.assertIsNone(self.flow._pending_device_config)

    async def test_response_without_pending_configuration_returns_setup_error(self):
        for values in ({"retry": True}, {"tv_selection": "tv-poster-series"}):
            with self.subTest(values=values):
                result = await self.flow.handle_additional_configuration_response(SimpleNamespace(input_values=values))
                self.assertIsInstance(result, SetupError)
