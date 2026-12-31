"""Companion routing and browse-to-play tests without a Plex server or player."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.etree.ElementTree import fromstring

import pytest
import requests
from plexapi.client import PlexClient
from plexapi.exceptions import NotFound, Unsupported
from plexapi.playqueue import PlayQueue
from ucapi import StatusCodes
from ucapi.media_player import Commands

import browser
from const import PlexConfig
from media_player import PlexMediaPlayer
from plex import PlexServer


@pytest.fixture
def config():
    return PlexConfig(
        identifier="target",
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


def make_device(config):
    device = PlexServer(config)
    device._plex = Mock(clients=Mock(return_value=[]))
    return device


@pytest.mark.parametrize("media_type,list_type", [("movie", "video"), ("episode", "video"), ("track", "audio")])
@pytest.mark.parametrize("server_scheme", ["http", "https"])
def test_browsed_item_starts_on_idle_advertised_client_with_one_queue(config, media_type, list_type, server_scheme):
    async def scenario():
        device = make_device(config)
        plex = device._plex
        # Use the real installed playMedia implementation: mocking it would hide
        # the old duplicate-queue bug and the invalid playQueue HTTP parameter.
        client = PlexClient(
            server=plex,
            baseurl="http://player:32500",
            connect=False,
            data=fromstring('<Player machineIdentifier="target" protocolCapabilities="playback"/>'),
        )
        client.sendCommand = Mock()
        plex.clients.return_value = [SimpleNamespace(machineIdentifier="other"), client]
        plex._baseurl = f"{server_scheme}://server:32400"
        plex.machineIdentifier = "server-id"
        plex.createToken.return_value = "delegation-token"
        plex.createPlayQueue.return_value = SimpleNamespace(playQueueID=7)
        item = SimpleNamespace(
            _server=plex,
            type=media_type,
            listType=list_type,
            key="/library/metadata/42",
            ratingKey=42,
            title="Selected",
            thumb=None,
        )
        album = SimpleNamespace(type="album", listType="audio", key="/library/metadata/40")
        item.album = Mock(return_value=album)
        if media_type == "track":
            queue = PlayQueue.__new__(PlayQueue)
            queue._server = plex
            queue._data = fromstring("<MediaContainer/>")
            queue.items = [item]
            queue.selectedItem = item
            queue.playQueueID = 7
            plex.createPlayQueue.return_value = queue
        plex.fetchItem.return_value = item
        entity = PlexMediaPlayer(config, device)
        try:
            # Remote browse IDs must pass through the public entity command handler.
            media_class, content_type, can_play, can_browse = browser._classify_item(item)
            entry = browser._make_item(
                str(item.ratingKey),
                item.title,
                media_class=media_class,
                media_type=content_type,
                can_play=can_play,
                can_browse=can_browse,
            )
            assert entry.can_play
            status = await entity.command_handler(
                entity, Commands.PLAY_MEDIA, {"media_id": entry.media_id, "media_type": entry.media_type}
            )
            assert status == StatusCodes.OK
            assert device._session is None
            plex.fetchItem.assert_called_once_with(42)
            if media_type == "track":
                plex.createPlayQueue.assert_called_once_with(album, startItem=item)
            else:
                plex.createPlayQueue.assert_called_once_with(item)
            client.sendCommand.assert_called_once()
            (command,) = client.sendCommand.call_args.args
            params = client.sendCommand.call_args.kwargs
            assert command == "playback/playMedia"
            assert params["containerKey"] == "/playQueues/7?window=100&own=1"
            assert params["key"] == item.key
            assert params["protocol"] == server_scheme
            assert params["address"] == "server"
            assert params["port"] == "32400"
            assert params["type"] == ("music" if list_type == "audio" else "video")
            assert "playQueue" not in params
            assert not client._proxyThroughServer
            assert client._session is plex._session
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("discovery_error", [None, requests.ConnectionError("offline"), NotFound("no clients")])
def test_session_proxy_fallback_and_stale_endpoint_replacement(config, discovery_error):
    async def scenario():
        device = make_device(config)
        player = Mock()
        device._session = SimpleNamespace(player=player)
        device._plex_client = Mock()  # An earlier endpoint must not survive refresh.
        device._plex.clients.side_effect = discovery_error
        try:
            assert await device.resolve_client(refresh=True) is player
            player.proxyThroughServer.assert_called_once_with(True, device._plex)
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("media_id", [None, "", "root", "https://example.org", "-1", "0", "1.5", "１２", 42])
def test_invalid_browse_id_is_rejected_before_network_work(config, media_id):
    async def scenario():
        device = make_device(config)
        entity = PlexMediaPlayer(config, device)
        try:
            assert (
                await entity.command_handler(entity, Commands.PLAY_MEDIA, {"media_id": media_id})
                == StatusCodes.BAD_REQUEST
            )
            device._plex.clients.assert_not_called()
            device._plex.fetchItem.assert_not_called()
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure,expected",
    [
        (None, StatusCodes.SERVICE_UNAVAILABLE),
        (Unsupported("unsupported"), StatusCodes.NOT_IMPLEMENTED),
        (requests.Timeout("timeout"), StatusCodes.SERVICE_UNAVAILABLE),
        (NotFound("404"), StatusCodes.SERVER_ERROR),
    ],
)
def test_playback_failures_are_reported_without_retrying(config, failure, expected):
    async def scenario():
        device = make_device(config)
        client = Mock(machineIdentifier="target")
        device._plex.fetchItem.return_value = SimpleNamespace(type="movie")
        if failure is not None:
            device._plex.clients.return_value = [client]
            client.playMedia.side_effect = failure
        entity = PlexMediaPlayer(config, device)
        try:
            assert await entity.command_handler(entity, Commands.PLAY_MEDIA, {"media_id": "42"}) == expected
            assert client.playMedia.call_count == (0 if failure is None else 1)
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_commands_run_off_event_loop_and_report_failures(config):
    async def scenario():
        device = make_device(config)
        client = Mock(machineIdentifier="target")
        device._plex.clients.return_value = [client]
        main_thread = threading.get_ident()
        threads = []
        client.sendCommand.return_value = fromstring("<MediaContainer/>")
        client.stop.side_effect = lambda *_args: threads.append(threading.get_ident())
        entity = PlexMediaPlayer(config, device)
        try:
            assert await entity.command_handler(entity, Commands.STOP, None) == StatusCodes.OK
            assert len(threads) == 1 and threads[0] != main_thread
            client.stop.side_effect = NotFound("not a control endpoint")
            assert await entity.command_handler(entity, Commands.STOP, None) == StatusCodes.SERVER_ERROR
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_cancelled_playback_is_drained_before_disconnect_closes_http(config):
    async def scenario():
        device = make_device(config)
        client = Mock(machineIdentifier="target")
        device._plex.fetchItem.return_value = SimpleNamespace(type="movie")
        device._plex.clients.return_value = [client]
        http = device._http_session = Mock()
        started, cleaning = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        cleanup = device.cleanup_resources

        def play(*_args, **_kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5), "test did not release playback"

        async def observed_cleanup():
            cleaning.set()
            await cleanup()

        client.playMedia.side_effect = play
        entity = PlexMediaPlayer(config, device)
        with patch.object(device, "cleanup_resources", side_effect=observed_cleanup):
            request = asyncio.create_task(entity.command_handler(entity, Commands.PLAY_MEDIA, {"media_id": "42"}))
            stop = None
            try:
                await asyncio.wait_for(started.wait(), 2)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
                stop = asyncio.create_task(device.disconnect())
                await asyncio.wait_for(cleaning.wait(), 2)
                http.close.assert_not_called()
                assert not stop.done()
            finally:
                release.set()
                await asyncio.gather(request, return_exceptions=True)
                if stop is not None:
                    await asyncio.wait_for(stop, 2)
                else:
                    await device.disconnect()
        http.close.assert_called_once()
        assert device._plex_client is None
        assert device._executor_futures == set()

    asyncio.run(scenario())


def test_discovery_finishing_during_disconnect_cannot_restore_client(config):
    async def scenario():
        device = make_device(config)
        client = Mock(machineIdentifier="target")
        started, cleaning = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        cleanup = device.cleanup_resources

        def discover():
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5), "test did not release discovery"
            return [client]

        async def observed_cleanup():
            cleaning.set()
            await cleanup()

        device._plex.clients.side_effect = discover
        with patch.object(device, "cleanup_resources", side_effect=observed_cleanup):
            request = asyncio.create_task(device.resolve_client())
            stop = None
            try:
                await asyncio.wait_for(started.wait(), 2)
                stop = asyncio.create_task(device.disconnect())
                await asyncio.wait_for(cleaning.wait(), 2)
                release.set()
                with pytest.raises(ConnectionError):
                    await request
            finally:
                release.set()
                await asyncio.gather(request, return_exceptions=True)
                if stop is not None:
                    await asyncio.wait_for(stop, 2)
                else:
                    await device.disconnect()
        assert device._plex_client is None
        assert device._plex is None

    asyncio.run(scenario())
