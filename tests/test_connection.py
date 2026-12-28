"""Behavioral coverage of Plex hooks against the installed framework lifecycle."""

import asyncio
import threading
import unittest
from unittest.mock import Mock, patch

import requests
from plexwebsocket import SIGNAL_CONNECTION_STATE, STATE_CONNECTED
from ucapi import media_player
from ucapi.media_player import Attributes, States
from ucapi_framework import BaseIntegrationDriver, DeviceEvents, create_entity_id

from const import PlexConfig
from media_player import PlexMediaPlayer
from plex import PlexServer


def config():
    return PlexConfig(
        identifier="player",
        name="Plex",
        address="localhost",
        username="",
        password="",
        auth_token="test",
        server_name="",
        port="32400",
        tv_selection="tv-poster-series",
        movie_selection="movie-poster",
    )


class Websocket:
    """Controlled library boundary; deliberately leaves state stale after listen exits."""

    def __init__(self, *, callback, session, **_kwargs):
        self.callback = callback
        self.session = session
        self.state = None
        self.started = asyncio.Event()
        self.allow_connection = asyncio.Event()
        self.allow_connection.set()
        self.exit = asyncio.Event()
        self.ended = asyncio.Event()
        self.close = Mock(side_effect=self.stop)

    def stop(self):
        self.state = "stopped"
        self.callback(SIGNAL_CONNECTION_STATE, self.state, None)
        self.exit.set()

    async def listen(self):
        self.started.set()
        try:
            await self.allow_connection.wait()
            self.state = STATE_CONNECTED
            self.callback(SIGNAL_CONNECTION_STATE, self.state, None)
            await self.exit.wait()
        finally:
            self.ended.set()


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.device = PlexServer(config())
        self.device._watchdog_interval = 3600
        self.device._reconnect_delay = 0
        self.clients = []
        self.server = Mock(sessions=Mock(return_value=[]))
        self.factory = Mock(side_effect=self.make_client)
        self.server_patch = patch.object(self.device, "_get_plex_server", return_value=self.server)
        self.factory_patch = patch("plex.PlexWebsocket", self.factory)
        self.server_patch.start()
        self.factory_patch.start()
        self.addCleanup(self.server_patch.stop)
        self.addCleanup(self.factory_patch.stop)
        self.addAsyncCleanup(self.device.disconnect)
        # Never let a failed assertion leave a test hung in a controlled event wait.
        self.device._enable_watchdog = False
        self.events = []
        self.device.events.on(DeviceEvents.CONNECTED, lambda *_: self.events.append("connected"))
        self.device.events.on(DeviceEvents.DISCONNECTED, lambda *_: self.events.append("disconnected"))

    def make_client(self, **kwargs):
        client = Websocket(**kwargs)
        self.clients.append(client)
        return client

    async def connect(self):
        self.assertTrue(await asyncio.wait_for(self.device.connect(), 2))
        return self.clients[-1]

    async def test_connect_disconnect_reconnect_and_idle_power(self):
        first = await self.connect()
        http = self.device._http_session
        with patch.object(http, "close", wraps=http.close) as close:
            self.assertTrue(self.device.is_connected)
            self.assertFalse(self.device.is_on)
            self.assertEqual(self.device.state, States.OFF)
            await self.device.disconnect()
            close.assert_called_once()
        self.assertTrue(first.session.closed)
        self.assertTrue(first.ended.is_set())
        self.assertIsNone(self.device._plex)
        self.assertFalse(self.device.is_connected)
        second = await self.connect()
        self.assertIsNot(first, second)
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual(self.events, ["connected", "disconnected", "connected"])

    async def test_overlapping_connects_wait_for_required_snapshot(self):
        fetching, release = asyncio.Event(), asyncio.Event()

        async def snapshot():
            fetching.set()
            await release.wait()
            self.device._attributes[Attributes.MEDIA_TITLE] = "Ready"

        with patch.object(self.device, "_update_session_state", side_effect=snapshot) as refresh:
            first = asyncio.create_task(self.device.connect())
            await asyncio.wait_for(fetching.wait(), 2)
            second = asyncio.create_task(self.device.connect())
            try:
                self.assertFalse(self.device.is_connected)
                self.assertEqual(self.events, [])
            finally:
                release.set()
            self.assertEqual(await asyncio.gather(first, second), [True, True])
            self.assertEqual(self.device._attributes[Attributes.MEDIA_TITLE], "Ready")
            refresh.assert_awaited_once()
            self.assertEqual(self.factory.call_count, 1)
            self.assertEqual(self.events, ["connected"])
            self.assertTrue(await self.device.connect())
            self.assertEqual(self.factory.call_count, 1)

    async def test_initial_snapshot_failure_is_not_idle_success(self):
        self.server.sessions.side_effect = ConnectionError("sessions unavailable")
        self.assertFalse(await self.device.connect())
        self.assertFalse(self.device.is_connected)
        self.assertEqual(self.events, [])
        self.assertTrue(self.clients[0].session.closed)
        self.assertTrue(self.clients[0].ended.is_set())
        self.assertIsNone(self.device._http_session)
        self.server.sessions.side_effect = None
        await self.connect()

    async def test_websocket_constructor_failure_closes_pre_return_resources(self):
        sessions = []

        def fail(**kwargs):
            sessions.append(kwargs["session"])
            raise ValueError("invalid websocket URI")

        self.factory.side_effect = fail
        with patch("plex.requests.Session") as session:
            self.assertFalse(await self.device.connect())
            session.return_value.close.assert_called_once()
        self.assertTrue(sessions[0].closed)
        self.assertIsNone(self.device._plex)

    async def test_cancelled_startup_propagates_and_closes_sessions(self):
        fetching = asyncio.Event()

        async def snapshot():
            fetching.set()
            await asyncio.Event().wait()

        with patch.object(self.device, "_update_session_state", side_effect=snapshot):
            startup = asyncio.create_task(self.device.connect())
            await asyncio.wait_for(fetching.wait(), 2)
            startup.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await startup
        self.assertEqual(self.events, [])
        self.assertTrue(self.clients[0].session.closed)
        self.assertTrue(self.clients[0].ended.is_set())
        self.assertIsNone(self.device._http_session)
        await self.connect()

    async def test_cancelled_creation_stays_cancelled_when_resource_close_fails(self):
        started, cleaning = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        http = Mock(close=Mock(side_effect=RuntimeError("HTTP close failed")))
        cleanup = self.device.cleanup_resources

        def blocking_server():
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise TimeoutError("test did not release server creation")
            return self.server

        async def observed_cleanup():
            cleaning.set()
            await cleanup()

        with (
            patch.object(self.device, "_get_plex_server", side_effect=blocking_server),
            patch.object(self.device, "cleanup_resources", side_effect=observed_cleanup),
            patch("plex.requests.Session", return_value=http),
        ):
            startup = asyncio.create_task(self.device.connect())
            try:
                await asyncio.wait_for(started.wait(), 2)
                startup.cancel()
                await asyncio.wait_for(cleaning.wait(), 2)
                http.close.assert_not_called()
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await startup
        http.close.assert_called_once()
        self.assertIsNone(self.device._http_session)
        self.assertIsNone(self.device._plex)
        self.assertEqual(self.events, [])
        self.assertEqual(self.factory.call_count, 0)
        await self.connect()

    async def test_creation_error_is_preserved_when_resource_close_also_fails(self):
        errors = []
        self.device.events.on(DeviceEvents.ERROR, lambda _identifier, error: errors.append(error))
        self.factory.side_effect = ValueError("invalid websocket URI")
        http = Mock(close=Mock(side_effect=RuntimeError("HTTP close failed")))
        with patch("plex.requests.Session", return_value=http):
            self.assertFalse(await self.device.connect())
        self.assertEqual(errors, ["invalid websocket URI"])
        self.assertIsNone(self.device._http_session)
        self.assertIsNone(self.device._websocket_session)
        http.close.assert_called_once()

    async def test_disconnect_during_threaded_creation_drains_before_reconnect(self):
        started, cleaning = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        http = Mock()

        def blocking_server():
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return self.server

        cleanup = self.device.cleanup_resources

        async def observed_cleanup():
            cleaning.set()
            await cleanup()

        with (
            patch.object(self.device, "_get_plex_server", side_effect=blocking_server),
            patch.object(self.device, "cleanup_resources", side_effect=observed_cleanup),
            patch("plex.requests.Session", return_value=http),
        ):
            startup = asyncio.create_task(self.device.connect())
            await asyncio.wait_for(started.wait(), 2)
            stop = asyncio.create_task(self.device.disconnect())
            await asyncio.wait_for(cleaning.wait(), 2)
            reconnect = asyncio.create_task(self.device.connect())
            try:
                http.close.assert_not_called()
                self.assertFalse(stop.done())
                self.assertEqual(self.factory.call_count, 0)
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await startup
            await asyncio.wait_for(stop, 2)
            self.assertTrue(await asyncio.wait_for(reconnect, 2))
            self.assertEqual(self.factory.call_count, 1)
            http.close.assert_called()

    async def test_listener_exit_fails_startup_even_with_connected_state(self):
        def exiting(**kwargs):
            client = self.make_client(**kwargs)
            client.exit.set()
            return client

        self.factory.side_effect = exiting
        self.assertFalse(await self.device.connect())
        self.assertFalse(self.device.is_connected)
        self.assertEqual(self.events, [])
        self.assertTrue(self.clients[0].session.closed)

    async def test_timeout_is_a_failed_connection_with_cleanup(self):
        with patch.object(self.device, "_wait_for_websocket_connection", side_effect=TimeoutError):
            self.assertFalse(await self.device.connect())
        self.assertTrue(self.clients[0].session.closed)
        self.assertIsNone(self.device._listen_task)
        self.assertIsNone(self.device._http_session)

    async def test_watchdog_recovers_terminated_listener_and_closes_old_session(self):
        self.device._enable_watchdog = True
        tick, waiting, recovered = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def controlled_tick():
            waiting.set()
            await tick.wait()
            tick.clear()
            raise TimeoutError

        self.device.events.on(DeviceEvents.CONNECTED, lambda *_: recovered.set())
        with patch.object(self.device._stop_watchdog, "wait", side_effect=controlled_tick):
            first = await self.connect()
            await asyncio.wait_for(waiting.wait(), 2)
            recovered.clear()
            first.exit.set()
            await asyncio.wait_for(first.ended.wait(), 2)
            self.assertFalse(self.device.is_connected)
            tick.set()
            await asyncio.wait_for(recovered.wait(), 2)
            self.assertTrue(self.device.is_connected)
            self.assertTrue(first.session.closed)
            self.assertEqual(self.factory.call_count, 2)
            self.assertEqual(self.events, ["connected", "disconnected", "connected"])
            await self.device.disconnect()
            self.assertIsNone(self.device._watchdog_task)

    async def test_initial_network_failure_recovers(self):
        self.device._enable_watchdog = True
        recovered = asyncio.Event()
        self.device.events.on(DeviceEvents.CONNECTED, lambda *_: recovered.set())
        with patch.object(self.device, "_get_plex_server", side_effect=[ConnectionError("offline"), self.server]):
            self.assertFalse(await self.device.connect())
            await asyncio.wait_for(recovered.wait(), 2)
            self.assertTrue(self.device.is_connected)
            self.assertEqual(self.factory.call_count, 1)

    async def test_recovery_and_explicit_connect_share_required_initialization(self):
        self.device._enable_watchdog = True
        tick, waiting = asyncio.Event(), asyncio.Event()
        initializing, release = asyncio.Event(), asyncio.Event()

        async def controlled_tick():
            waiting.set()
            await tick.wait()
            tick.clear()
            raise TimeoutError

        async def snapshot():
            initializing.set()
            await release.wait()

        with patch.object(self.device._stop_watchdog, "wait", side_effect=controlled_tick):
            first = await self.connect()
            await asyncio.wait_for(waiting.wait(), 2)
            with patch.object(self.device, "_update_session_state", side_effect=snapshot) as refresh:
                first.exit.set()
                await asyncio.wait_for(first.ended.wait(), 2)
                tick.set()
                await asyncio.wait_for(initializing.wait(), 2)
                explicit = asyncio.create_task(self.device.connect())
                try:
                    self.assertFalse(self.device.is_connected)
                    self.assertEqual(self.events, ["connected", "disconnected"])
                    self.assertEqual(self.factory.call_count, 2)
                finally:
                    release.set()
                self.assertTrue(await asyncio.wait_for(explicit, 2))
                refresh.assert_awaited_once()
            self.assertTrue(first.session.closed)
            self.assertTrue(self.device.is_connected)
            self.assertEqual(self.factory.call_count, 2)
            self.assertEqual(self.events, ["connected", "disconnected", "connected"])

    async def test_framework_retry_backoff_is_capped_and_disconnect_stops_it(self):
        self.device._enable_watchdog = True
        self.device._reconnect_delay = 0.5
        self.device._reconnect_max_delay = 0.75
        recovered, waiting = asyncio.Event(), asyncio.Event()
        original_wait = self.device._stop_watchdog.wait
        original_wait_for = asyncio.wait_for
        delays = []

        async def retry_wait():
            if len(delays) <= 3:
                raise TimeoutError
            waiting.set()
            return await original_wait()

        async def timed_wait(awaitable, timeout):
            # Only the watchdog/retry event waits use these timeouts. Test
            # deadlines continue using the real wait_for implementation.
            if timeout in (0.5, 0.75, self.device._watchdog_interval):
                delays.append(timeout)
            return await original_wait_for(awaitable, timeout)

        self.device.events.on(DeviceEvents.CONNECTED, lambda *_: recovered.set())
        with (
            patch.object(
                self.device, "_get_plex_server", side_effect=[ConnectionError("offline")] * 3 + [self.server]
            ) as server,
            patch.object(self.device._stop_watchdog, "wait", side_effect=retry_wait),
            patch("ucapi_framework.device.asyncio.wait_for", side_effect=timed_wait),
        ):
            self.assertFalse(await self.device.connect())
            await asyncio.wait_for(recovered.wait(), 2)
            await asyncio.wait_for(waiting.wait(), 2)
            self.assertEqual(delays, [0.5, 0.75, 0.75, self.device._watchdog_interval])
            self.assertEqual(server.call_count, 4)
            self.assertEqual(self.factory.call_count, 1)
            await self.device.disconnect()
            self.assertIsNone(self.device._watchdog_task)
            self.assertEqual(server.call_count, 4)

    async def test_standby_cancels_pending_recovery(self):
        self.device._enable_watchdog = True
        self.device._reconnect_delay = 3600
        retrying = asyncio.Event()
        original = self.device._stop_watchdog.wait

        async def wait_for_retry():
            retrying.set()
            return await original()

        with (
            patch.object(self.device, "_get_plex_server", side_effect=ConnectionError("offline")) as server,
            patch.object(self.device._stop_watchdog, "wait", side_effect=wait_for_retry),
        ):
            self.assertFalse(await self.device.connect())
            await asyncio.wait_for(retrying.wait(), 2)
            await asyncio.wait_for(self.device.disconnect(), 2)
            self.assertIsNone(self.device._watchdog_task)
            self.assertEqual(server.call_count, 1)
            self.assertIsNone(self.device._http_session)

    async def test_cleanup_failure_does_not_skip_http_close_and_state_reset(self):
        client = await self.connect()
        http = self.device._http_session
        close_websocket = client.session.close

        async def close_then_fail():
            await close_websocket()
            raise RuntimeError("close failure")

        with (
            patch.object(client.session, "close", side_effect=close_then_fail),
            patch.object(http, "close", wraps=http.close) as close,
        ):
            await self.device.disconnect()
            close.assert_called_once()
        self.assertIsNone(self.device._plex)
        self.assertIsNone(self.device._websocket_session)
        await self.connect()

    async def test_background_work_stops_before_resource_close(self):
        client = await self.connect()
        started, stopped = asyncio.Event(), asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.assertFalse(client.session.closed)
                stopped.set()

        self.device._create_task(worker())
        await started.wait()
        await self.device.shutdown()
        self.assertTrue(stopped.is_set())
        self.assertTrue(client.session.closed)
        self.assertEqual(self.device._background_tasks, set())
        self.device._plex_ws_updates("playing", {}, None)
        self.assertEqual(self.device._background_tasks, set())
        with self.assertRaises(ConnectionError):
            await self.device.run_blocking(Mock())

    async def test_disconnect_cancellation_preserves_cleanup_and_reconnect_waits(self):
        client = await self.connect()
        closing, release = asyncio.Event(), asyncio.Event()
        close = client.session.close

        async def blocked_close():
            closing.set()
            await release.wait()
            await close()

        with patch.object(client.session, "close", side_effect=blocked_close):
            stop = asyncio.create_task(self.device.disconnect())
            await asyncio.wait_for(closing.wait(), 2)
            stop.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await stop
            reconnect = asyncio.create_task(self.device.connect())
            try:
                self.assertFalse(client.session.closed)
                self.assertEqual(self.factory.call_count, 1)
            finally:
                release.set()
            self.assertTrue(await asyncio.wait_for(reconnect, 2))
            self.assertTrue(client.session.closed)
            self.assertEqual(self.factory.call_count, 2)

    async def test_account_dialing_uses_owned_session_and_endpoint_preference(self):
        self.server_patch.stop()
        self.device._device_config.auth_token = ""
        resource = Mock(accessToken="resource-token")
        resource.preferred_connections.return_value = ["https://first", "http://second"]
        server = Mock(sessions=Mock(return_value=[]))
        with (
            patch("plex.MyPlexAccount") as account,
            patch("plex.PlexApiServer", side_effect=[requests.ConnectionError("offline"), server]) as api,
        ):
            account.return_value.resource.return_value = resource
            await self.connect()
            account.assert_called_once_with("", "", session=self.device._http_session, timeout=5)
            self.assertEqual(
                [call.kwargs["baseurl"] for call in api.call_args_list], ["https://first", "http://second"]
            )
            self.assertTrue(all(call.kwargs["session"] is self.device._http_session for call in api.call_args_list))
            resource.connect.assert_not_called()

    def make_driver(self):
        driver = BaseIntegrationDriver(
            device_class=PlexServer, entity_classes=[PlexMediaPlayer], driver_id="plex_driver"
        )
        driver._device_instances[self.device.identifier] = self.device
        driver.setup_device_event_handlers(self.device)
        driver.register_available_entities(self.device.device_config, self.device)
        self.addAsyncCleanup(driver.shutdown)
        entity_id = create_entity_id(media_player.EntityTypes.MEDIA_PLAYER, self.device.identifier)
        return driver, entity_id

    async def test_driver_wake_subscribe_overlap_and_retained_definitions(self):
        driver, entity_id = self.make_driver()
        connected = asyncio.Event()
        self.device.events.on(DeviceEvents.CONNECTED, lambda *_: connected.set())
        definition = driver.api.available_entities.get(entity_id)
        await driver.on_subscribe_entities([entity_id])
        await asyncio.wait_for(connected.wait(), 2)
        await driver.on_r2_enter_standby()
        self.assertFalse(self.device.is_connected)
        self.assertIs(driver.api.available_entities.get(entity_id), definition)
        self.assertIn(entity_id, driver._entity_subscriptions)
        await driver.on_subscribe_entities([entity_id])
        self.assertEqual(self.factory.call_count, 1)
        connected.clear()
        await asyncio.gather(driver.on_r2_exit_standby(), driver.on_subscribe_entities([entity_id]))
        await asyncio.wait_for(connected.wait(), 2)
        self.assertEqual(self.factory.call_count, 2)
        self.assertTrue(self.device.is_connected)
        self.assertIsNotNone(driver.api.configured_entities.get(entity_id))
        await driver.on_r2_disconnect_cmd()
        self.assertIn(entity_id, driver._entity_subscriptions)
        connected.clear()
        await driver.on_r2_connect_cmd()
        await asyncio.wait_for(connected.wait(), 2)
        self.assertEqual(self.factory.call_count, 3)
        await driver.shutdown()
        await driver.on_r2_exit_standby()
        self.assertFalse(self.device.is_connected)
        self.assertTrue(all(client.session.closed for client in self.clients))

    async def test_unsubscribe_and_removal_cleanup(self):
        driver, entity_id = self.make_driver()
        first = await self.connect()
        await driver.on_r2_enter_standby()
        await driver.on_subscribe_entities([entity_id])
        await driver.on_unsubscribe_entities([entity_id])
        await driver.on_r2_exit_standby()
        self.assertNotIn(entity_id, driver._entity_subscriptions)
        self.assertNotIn(self.device.identifier, driver._device_instances)
        self.assertTrue(first.session.closed)
        self.assertEqual(self.factory.call_count, 1)

    async def test_removal_closes_connected_device(self):
        driver, entity_id = self.make_driver()
        client = await self.connect()
        driver.on_device_removed(self.device.device_config)
        await driver.shutdown()
        self.assertTrue(client.session.closed)
        self.assertIsNone(driver.api.available_entities.get(entity_id))
        self.assertFalse(self.device.is_connected)

    async def test_cancelled_runtime_request_is_drained_before_session_close(self):
        await self.connect()
        started, cleaning = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        http = self.device._http_session
        cleanup = self.device.cleanup_resources

        def command():
            loop.call_soon_threadsafe(started.set)
            release.wait(5)

        async def observed_cleanup():
            cleaning.set()
            await cleanup()

        with (
            patch.object(http, "close", wraps=http.close) as close,
            patch.object(self.device, "cleanup_resources", side_effect=observed_cleanup),
        ):
            request = asyncio.create_task(self.device.run_blocking(command))
            await asyncio.wait_for(started.wait(), 2)
            request.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await request
            stop = asyncio.create_task(self.device.disconnect())
            await asyncio.wait_for(cleaning.wait(), 2)
            try:
                close.assert_not_called()
                self.assertFalse(stop.done())
                with self.assertRaises(ConnectionError):
                    await self.device.run_blocking(Mock())
            finally:
                release.set()
            await asyncio.wait_for(stop, 2)
            close.assert_called_once()
            self.assertEqual(self.device._executor_futures, set())

    async def test_client_disconnect_withdraws_only_its_pending_subscriptions(self):
        driver, entity_id = self.make_driver()
        await driver.on_r2_enter_standby()
        first, second = object(), object()
        await driver._on_subscribe_entities([entity_id], first)
        await driver._on_subscribe_entities([entity_id], second)
        driver._on_subscription_client_disconnected(first)
        self.assertEqual(driver._entity_subscriptions[entity_id], {second})
        driver._on_subscription_client_disconnected(second)
        self.assertNotIn(entity_id, driver._entity_subscriptions)
        connected = asyncio.Event()
        self.device.events.on(DeviceEvents.CONNECTED, lambda *_: connected.set())
        await driver.on_r2_exit_standby()
        await asyncio.wait_for(connected.wait(), 2)
        self.assertIsNone(driver.api.configured_entities.get(entity_id))
        self.assertIsNotNone(driver.api.available_entities.get(entity_id))
