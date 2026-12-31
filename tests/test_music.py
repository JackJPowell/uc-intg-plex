"""Music browsing and Companion controls, with real PlexAPI wire serialization."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree.ElementTree import fromstring

import pytest
import requests
from plexapi.client import PlexClient
from plexapi.playqueue import PlayQueue
from ucapi import BrowseOptions, Paging, SearchOptions, StatusCodes
from ucapi.media_player import Attributes, Commands, MediaPlayAction, RepeatMode

from const import PlexConfig
from media_player import PlexMediaPlayer
from plex import PlexServer
from remote import PlexRemote


def make_device():
    config = PlexConfig(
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
    device = PlexServer(config)
    api = Mock()
    api.machineIdentifier = "server"
    api._baseurl = "http://server:32400"
    api.createToken.return_value = "delegation-token"
    api.library.identifier = "com.plexapp.plugins.library"
    api.query.return_value = queue_xml()
    client = PlexClient(
        server=api,
        baseurl="http://player:32500",
        connect=False,
        data=fromstring('<Player machineIdentifier="target" protocolCapabilities="playback,navigation"/>'),
    )
    client.sendCommand = Mock(
        side_effect=lambda command, **_kwargs: timeline_xml() if command == "timeline/poll" else None
    )
    api.clients.return_value = [client]
    device._plex = api
    device._plex_client = client
    entity = PlexMediaPlayer(config, device)
    entity._api = Mock()
    entity._api.configured_entities.get.return_value = entity
    return device, client, entity


def timeline_xml(mtype="music", state="playing", server="server", queue=7):
    return fromstring(
        f'<MediaContainer><Timeline type="{mtype}" state="{state}" machineIdentifier="{server}" '
        f'playQueueID="{queue}" repeat="2" shuffle="1"/></MediaContainer>'
    )


def queue_xml():
    return fromstring(
        '<MediaContainer playQueueID="7" playQueueSelectedItemOffset="0" playQueueTotalCount="1">'
        '<Track type="track" ratingKey="42" key="/library/metadata/42" title="Song" playQueueItemID="1"/>'
        "</MediaContainer>"
    )


@pytest.mark.parametrize(
    "command,params,wire,extra",
    [
        (Commands.NEXT, None, "skipNext", {}),
        (Commands.PREVIOUS, None, "skipPrevious", {}),
        (Commands.FAST_FORWARD, None, "stepForward", {}),
        (Commands.REWIND, None, "stepBack", {}),
        (Commands.STOP, None, "stop", {}),
        (Commands.SEEK, {"media_position": 12}, "seekTo", {"offset": 12000}),
        (Commands.VOLUME, {"volume": 38}, "setParameters", {"volume": 38}),
        (Commands.MUTE, None, "setParameters", {"volume": 0}),
        (Commands.REPEAT, {"repeat": "ONE"}, "setParameters", {"repeat": 1}),
        (Commands.SHUFFLE, {"shuffle": False}, "setParameters", {"shuffle": 0}),
    ],
)
@pytest.mark.parametrize("mtype", ["music", "video"])
def test_transport_commands_use_active_type(command, params, wire, extra, mtype):
    async def scenario():
        device, client, entity = make_device()
        client.sendCommand.side_effect = lambda cmd, **_kwargs: timeline_xml(mtype) if cmd == "timeline/poll" else None
        try:
            assert await entity.command_handler(entity, command, params) == StatusCodes.OK
            assert client.sendCommand.call_args.args == (f"playback/{wire}",)
            assert client.sendCommand.call_args.kwargs == {"type": mtype, **extra}
            attrs = device.get_media_player_attributes()
            assert attrs[Attributes.REPEAT] == (RepeatMode.ONE if command == Commands.REPEAT else RepeatMode.ALL)
            assert attrs[Attributes.SHUFFLE] is (command != Commands.SHUFFLE)
            assert attrs[Attributes.PLAY_MEDIA_ACTION] == list(MediaPlayAction)
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_timeline_failure_uses_music_session_without_retrying_mutation():
    async def scenario():
        device, client, entity = make_device()
        device._session = SimpleNamespace(type="track")
        client.sendCommand.side_effect = requests.Timeout("offline")
        try:
            assert await entity.command_handler(entity, Commands.NEXT, None) == StatusCodes.SERVICE_UNAVAILABLE
            assert client.sendCommand.call_count == 2  # one read, one mutation
            assert client.sendCommand.call_args.args == ("playback/skipNext",)
            assert client.sendCommand.call_args.kwargs == {"type": "music"}
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "command,wire",
    [
        (Commands.CURSOR_RIGHT, "moveRight"),
        (Commands.CURSOR_LEFT, "moveLeft"),
        (Commands.CURSOR_UP, "moveUp"),
        (Commands.CURSOR_DOWN, "moveDown"),
        (Commands.CURSOR_ENTER, "select"),
    ],
)
def test_directional_commands_remain_navigation(command, wire):
    async def scenario():
        device, client, entity = make_device()
        try:
            assert await entity.command_handler(entity, command, None) == StatusCodes.OK
            client.sendCommand.assert_called_once_with(f"navigation/{wire}")
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "command,params",
    [
        (Commands.REPEAT, {"repeat": "INVALID"}),
        (Commands.REPEAT, None),
        (Commands.SHUFFLE, {"shuffle": "false"}),
        (Commands.SHUFFLE, None),
        (Commands.SEEK, {"media_position": -1}),
        (Commands.SEEK, {"media_position": float("inf")}),
        (Commands.VOLUME, {"volume": 101}),
        (Commands.VOLUME, {"volume": True}),
        (Commands.PLAY_MEDIA, {"media_id": "42", "action": "INVALID"}),
        (Commands.PLAY_MEDIA, {"media_id": "playlist:5:42", "media_type": "album"}),
        (Commands.PLAY_MEDIA, {"media_id": "playlist:0:42", "media_type": "track"}),
        (Commands.PLAY_MEDIA, {"media_id": "playlist:5:https://example.org", "media_type": "track"}),
    ],
)
def test_invalid_music_parameters_do_not_send_commands(command, params):
    async def scenario():
        device, client, entity = make_device()
        try:
            assert await entity.command_handler(entity, command, params) == StatusCodes.BAD_REQUEST
            client.sendCommand.assert_not_called()
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("action", [MediaPlayAction.PLAY_NEXT, MediaPlayAction.ADD_TO_QUEUE])
@pytest.mark.parametrize("item_type", ["track", "album", "playlist"])
def test_enqueue_changes_only_reported_player_queue(action, item_type):
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        item = SimpleNamespace(
            type=item_type,
            ratingKey=42,
            key="/library/metadata/42",
            listType="audio",
            playlistType="audio" if item_type == "playlist" else None,
            section=lambda: SimpleNamespace(uuid="music-library"),
        )
        api.fetchItem.return_value = item
        try:
            assert (
                await entity.command_handler(
                    entity, Commands.PLAY_MEDIA, {"media_id": "42", "media_type": item_type, "action": action}
                )
                == StatusCodes.OK
            )
            api.fetchItem.assert_called_once_with("/playlists/42" if item_type == "playlist" else 42)
            paths = [call.args[0] for call in api.query.call_args_list]
            assert paths[0].startswith("/playQueues/7?")
            assert "own=1" in paths[0]
            assert len(paths) == 3  # get, refresh, add
            assert paths[-1].startswith("/playQueues/7?")
            assert ("next=1" in paths[-1]) == (action == MediaPlayAction.PLAY_NEXT)
            assert ("playlistID=42" in paths[-1]) == (item_type == "playlist")
            api.createPlayQueue.assert_not_called()
            client.sendCommand.assert_any_call("playback/refreshPlayQueue", playQueueID=7, type="music")
            assert all(call.args[0] != "playback/playMedia" for call in client.sendCommand.call_args_list)
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["other_server", "wrong_type", "missing_queue", "offline"])
def test_queue_edits_reject_unverified_or_incompatible_targets(failure):
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        api.fetchItem.return_value = SimpleNamespace(type="track", listType="audio", playlistType=None)
        if failure == "offline":
            client.sendCommand.side_effect = requests.Timeout()
        else:
            client.sendCommand.return_value = timeline_xml(
                server="other" if failure == "other_server" else "server",
                mtype="video" if failure == "wrong_type" else "music",
                queue=0 if failure == "missing_queue" else 7,
            )
            client.sendCommand.side_effect = None
        try:
            status = await entity.command_handler(
                entity, Commands.PLAY_MEDIA, {"media_id": "42", "action": "PLAY_NEXT"}
            )
            assert status == (StatusCodes.SERVICE_UNAVAILABLE if failure == "offline" else StatusCodes.NOT_IMPLEMENTED)
            assert not any(call.kwargs.get("method") == api._session.put for call in api.query.call_args_list)
            api.createPlayQueue.assert_not_called()
            assert client.sendCommand.call_count == 1
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("state", ["playing", "paused", "stopped"])
def test_clear_stops_player_and_clears_queue_without_deleting_saved_playlist(state):
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        client.sendCommand.side_effect = lambda cmd, **_kwargs: (
            timeline_xml(state=state) if cmd == "timeline/poll" else None
        )
        try:
            assert await entity.command_handler(entity, Commands.CLEAR_PLAYLIST, None) == StatusCodes.OK
            paths = [call.args[0] for call in api.query.call_args_list]
            assert paths[-1] == "/playQueues/7/items"
            assert api.query.call_args.kwargs["method"] == api._session.delete
            assert all(path.startswith("/playQueues/7") for path in paths)
            client.sendCommand.assert_any_call("playback/stop", type="music")
            client.sendCommand.assert_any_call("playback/refreshPlayQueue", playQueueID=7, type="music")
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("item_type", ["album", "artist", "playlist"])
@pytest.mark.parametrize("action", list(MediaPlayAction))
def test_music_containers_start_with_one_queue_when_idle(item_type, action):
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        client.sendCommand.side_effect = lambda cmd, **_kwargs: fromstring("<MediaContainer/>")
        api.createPlayQueue.return_value = SimpleNamespace(playQueueID=8)
        item = SimpleNamespace(
            _server=api,
            type=item_type,
            listType="audio",
            key="/library/metadata/42",
            playlistType="audio" if item_type == "playlist" else None,
        )
        if item_type != "playlist":
            del item.playlistType
        api.fetchItem.return_value = item
        try:
            assert (
                await entity.command_handler(
                    entity, Commands.PLAY_MEDIA, {"media_id": "42", "media_type": item_type, "action": action}
                )
                == StatusCodes.OK
            )
            api.createPlayQueue.assert_called_once_with(item)
            assert client.sendCommand.call_args.args == ("playback/playMedia",)
            assert client.sendCommand.call_args.kwargs["type"] == "music"
            assert client.sendCommand.call_args.kwargs["containerKey"] == "/playQueues/8?window=100&own=1"
        finally:
            await device.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "command,wire",
    [
        (Commands.NEXT, "skipNext"),
        (Commands.PREVIOUS, "skipPrevious"),
        (Commands.FAST_FORWARD, "stepForward"),
        (Commands.REWIND, "stepBack"),
    ],
)
def test_optional_remote_uses_same_music_transport(command, wire):
    async def scenario():
        device, client, _entity = make_device()
        remote = PlexRemote.__new__(PlexRemote)
        remote._device = device
        try:
            assert await remote.handle_command("remote.send", {"command": command}) == StatusCodes.OK
            client.sendCommand.assert_any_call(f"playback/{wire}", type="music")
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def item(item_type, key, **kwargs):
    return SimpleNamespace(type=item_type, ratingKey=key, title=f"{item_type} {key}", thumb=None, **kwargs)


def test_music_browse_exposes_playable_containers_and_compilation_artist():
    async def scenario():
        device, _client, entity = make_device()
        api = device._plex
        track = item("track", 42, index=1, originalTitle="Guest", grandparentTitle="Various", parentTitle="Album")
        album = item("album", 40, tracks=lambda: [track])
        artist = item("artist", 30, albums=lambda: [album])
        playlist = item("playlist", 50, playlistType="audio", items=lambda: [track])
        api.library.sections.return_value = [SimpleNamespace(type="artist", key=1, title="Music", thumb=None)]
        api.playlists.return_value = [playlist]
        try:
            root = await entity.browse(BrowseOptions())
            playlists = next(entry for entry in root.media.items if entry.media_type == "music_playlists")
            result = await entity.browse(BrowseOptions(media_id=playlists.media_id, media_type=playlists.media_type))
            assert result.media.items[0].can_play and result.media.items[0].can_browse
            api.fetchItem.return_value = playlist
            result = await entity.browse(BrowseOptions(media_id="50", media_type="playlist"))
            api.fetchItem.assert_called_with("/playlists/50")
            assert result.media.can_play
            assert result.media.items[0].artist == "Guest"
            assert result.media.items[0].media_id == "playlist:50:42"
            api.fetchItem.return_value = artist
            result = await entity.browse(BrowseOptions(media_id="30", media_type="artist"))
            assert result.media.can_play and result.media.items[0].can_play
            api.fetchItem.return_value = album
            result = await entity.browse(BrowseOptions(media_id="40", media_type="album"))
            assert result.media.can_play and result.media.media_type == "album"
            assert result.media.items[0].can_play
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_playlist_track_playback_preserves_playlist_order_with_one_queue():
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        track = item("track", 42)
        playlist = item("playlist", 50, playlistType="audio", items=lambda: [track])
        api.fetchItem.side_effect = lambda key: playlist if key == "/playlists/50" else track
        api.createPlayQueue.return_value = PlayQueue(api, queue_xml(), initpath="/playQueues/7")
        try:
            assert (
                await entity.command_handler(
                    entity, Commands.PLAY_MEDIA, {"media_id": "playlist:50:42", "media_type": "track"}
                )
                == StatusCodes.OK
            )
            api.createPlayQueue.assert_called_once_with(playlist, startItem=track)
            client.sendCommand.assert_called_once()
            assert client.sendCommand.call_args.args == ("playback/playMedia",)
            assert client.sendCommand.call_args.kwargs["type"] == "music"
            assert client.sendCommand.call_args.kwargs["containerKey"] == "/playQueues/7?window=100&own=1"
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_removed_playlist_track_is_not_replaced_by_unrelated_playback():
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        api.fetchItem.side_effect = [item("track", 42), item("playlist", 50, playlistType="audio", items=lambda: [])]
        try:
            assert (
                await entity.command_handler(
                    entity, Commands.PLAY_MEDIA, {"media_id": "playlist:50:42", "media_type": "track"}
                )
                == StatusCodes.NOT_IMPLEMENTED
            )
            api.createPlayQueue.assert_not_called()
            client.sendCommand.assert_not_called()
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_queue_mutations_remain_serialized_after_caller_cancellation():
    async def scenario():
        device, client, entity = make_device()
        api = device._plex
        api.fetchItem.return_value = item("movie", 42)
        started, second_waiting = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        mutations = []
        original = device._mutate_queue

        def mutate(function):
            mutations.append(function)
            if len(mutations) == 2:
                loop.call_soon_threadsafe(second_waiting.set)
            return original(function)

        def play(*_args, **_kwargs):
            if not started.is_set():
                loop.call_soon_threadsafe(started.set)
                assert release.wait(5)

        device._mutate_queue = mutate
        client.playMedia = Mock(side_effect=play)
        first = asyncio.create_task(entity.command_handler(entity, Commands.PLAY_MEDIA, {"media_id": "42"}))
        second = None
        try:
            await asyncio.wait_for(started.wait(), 2)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(entity.command_handler(entity, Commands.PLAY_MEDIA, {"media_id": "43"}))
            await asyncio.wait_for(second_waiting.wait(), 2)
            assert api.fetchItem.call_count == 1
            assert client.playMedia.call_count == 1
            release.set()
            assert await asyncio.wait_for(second, 2) == StatusCodes.OK
            assert client.playMedia.call_count == 2
        finally:
            release.set()
            await asyncio.gather(first, *([second] if second is not None else []), return_exceptions=True)
            await device.disconnect()

    asyncio.run(scenario())


def test_music_search_queries_every_level_and_paginates_beyond_200_without_duplicates():
    async def scenario():
        device, _client, entity = make_device()
        api = device._plex
        tracks = [item("track", key, originalTitle="Guest", grandparentTitle="Various") for key in range(300)]
        section = Mock(type="artist")
        section.search.side_effect = lambda **kwargs: {
            "artist": [item("artist", 500)],
            "album": [item("album", 501)],
            "track": tracks + [tracks[0]],
        }[kwargs["libtype"]]
        api.library.sectionByID.return_value = section
        api.library.sections.return_value = [section]
        api.playlists.return_value = [item("playlist", 600)]
        try:
            result = await entity.search(
                SearchOptions(
                    query="song",
                    media_id="1",
                    media_type="music_library",
                    paging=Paging(page=3, limit=100),
                )
            )
            assert result.pagination.count == 302
            assert len(result.media) == 100
            assert result.media[0].media_id == "198"
            assert result.media[0].artist == "Guest"
            assert {call.kwargs["libtype"] for call in section.search.call_args_list} == {"artist", "album", "track"}
            api.playlists.assert_not_called()
            result = await entity.search(SearchOptions(query="song", paging=Paging(page=4, limit=100)))
            assert result.pagination.count == 303
            assert result.media[-1].media_type == "playlist" and result.media[-1].can_play
            result = await entity.search(
                SearchOptions(query="song", media_id="music_playlists", media_type="music_playlists")
            )
            assert result.pagination.count == 1
            assert result.media[0].media_id == "600"
        finally:
            await device.disconnect()

    asyncio.run(scenario())


def test_failed_scoped_search_does_not_return_other_libraries():
    async def scenario():
        device, _client, entity = make_device()
        api = device._plex
        api.library.sectionByID.side_effect = requests.ConnectionError("offline")
        try:
            result = await entity.search(SearchOptions(query="song", media_id="1", media_type="music_library"))
            assert result.media == []
            api.library.sections.assert_not_called()
            api.library.search.assert_not_called()
            api.playlists.assert_not_called()
        finally:
            await device.disconnect()

    asyncio.run(scenario())
