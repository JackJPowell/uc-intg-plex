"""Verified HTTPS selection and URL preservation across setup and runtime."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
import requests
from plexapi.server import PlexServer as PlexApiServer
from plexwebsocket import PlexWebsocket
from ucapi import RequestUserInput, SetupComplete, SetupError

from connection import connect_resource, server_url
from const import PlexConfig
from plex import PlexServer
from setup import PlexSetupFlow, get_server


@pytest.fixture
def config():
    return PlexConfig(
        identifier="player",
        name="Plex",
        address="https://server.plex.direct:32400",
        username="",
        password="",
        auth_token="test",
        server_name="Home",
        port="32400",
        tv_selection="tv-poster-series",
        movie_selection="movie-poster",
        require_secure=True,
    )


@pytest.mark.parametrize(
    "address,port,secure,expected",
    [
        ("plex.local", "", False, "http://plex.local:32400"),
        ("plex.local", "", True, "https://plex.local:32400"),
        ("https://server.plex.direct", "32400", True, "https://server.plex.direct:32400"),
        ("https://plex.example:443/", "32400", True, "https://plex.example:443"),
        ("https://plex.example", "443", False, "https://plex.example:443"),
        ("http://plex.local:12345", "32400", False, "http://plex.local:12345"),
        ("https://[::1]:32400", "443", True, "https://[::1]:32400"),
        ("[::1]", "32400", False, "http://[::1]:32400"),
    ],
)
def test_server_url_preserves_scheme_and_embedded_port(address, port, secure, expected):
    assert server_url(address, port, require_secure=secure) == expected


@pytest.mark.parametrize(
    "address,port",
    [
        ("http://plex.local", "32400"),
        ("ftp://plex.local", "32400"),
        ("", "32400"),
        ("https://user:password@plex.local", "32400"),
        ("https://plex.local?token=secret", "32400"),
        ("https://plex.local#fragment", "32400"),
        ("https://plex.local", "invalid"),
        ("https://plex.local", "65536"),
    ],
)
def test_secure_policy_rejects_insecure_or_invalid_addresses(address, port):
    with pytest.raises(ValueError):
        server_url(address, port, require_secure=True)


def test_resource_selection_uses_library_https_filter_and_never_falls_back_to_http():
    resource = Mock(accessToken="resource-token")
    resource.preferred_connections.return_value = [
        "https://first:32400",
        "http://fallback:32400",
        "https://second:32400",
    ]
    factory = Mock(side_effect=requests.exceptions.SSLError("invalid certificate"))
    with requests.Session() as session:
        with pytest.raises(ConnectionError, match="HTTPS"):
            connect_resource(resource, factory, session, require_secure=True)
        assert session.verify is True
    resource.preferred_connections.assert_called_once_with(ssl=True)
    assert [call.kwargs["baseurl"] for call in factory.call_args_list] == [
        "https://first:32400",
        "https://second:32400",
    ]
    resource.connect.assert_not_called()


def test_runtime_direct_https_connection_preserves_endpoint_and_session(config):
    async def scenario():
        device = PlexServer(config)
        with requests.Session() as session, patch("plex.PlexApiServer") as factory:
            device._http_session = session
            assert device._get_plex_server() is factory.return_value
            factory.assert_called_once_with(baseurl=config.address, token="test", timeout=5, session=session)
            assert session.verify is True

    asyncio.run(scenario())


def test_runtime_secure_account_discovery_uses_resource_token(config):
    async def scenario():
        device = PlexServer(config)
        device._device_config.auth_token = ""
        with (
            requests.Session() as session,
            patch("plex.MyPlexAccount") as account,
            patch("plex.PlexApiServer") as factory,
        ):
            device._http_session = session
            resource = account.return_value.resource.return_value
            resource.accessToken = "resource-token"
            resource.preferred_connections.return_value = [config.address]
            assert device._get_plex_server() is factory.return_value
            resource.preferred_connections.assert_called_once_with(ssl=True)
            factory.assert_called_once_with(baseurl=config.address, token="resource-token", timeout=5, session=session)

    asyncio.run(scenario())


def test_runtime_secure_direct_connection_rejects_http_without_request(config):
    async def scenario():
        config.address = "http://plex.local"
        device = PlexServer(config)
        with patch("plex.PlexApiServer") as factory:
            assert device._get_plex_server() is None
            factory.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("secure", [False, True])
def test_setup_retry_and_configuration_save_preserve_secure_policy(config, secure):
    async def scenario():
        manager = Mock()
        manager.all.return_value = []
        manager.contains.return_value = False
        flow = PlexSetupFlow(manager, driver=Mock())
        player = SimpleNamespace(machineIdentifier="player", local=True, product="Android", title="TV")
        server = SimpleNamespace(
            _baseurl=config.address, sessions=Mock(side_effect=[[], [SimpleNamespace(players=[player])]])
        )
        with patch("setup.get_server", return_value=server) as connect, patch("setup.requests.Session") as session:
            assert isinstance(await flow.query_device({"require_secure": secure, "server": "Home"}), RequestUserInput)
            assert isinstance(
                await flow.handle_additional_configuration_response(SimpleNamespace(input_values={"retry": True})),
                RequestUserInput,
            )
            assert all(call.kwargs["require_secure"] is secure for call in connect.call_args_list)
            assert session.return_value.__exit__.call_count == 2
        await flow.handle_additional_configuration_response(SimpleNamespace(input_values={"player": "player"}))
        assert flow._pending_device_config.require_secure is secure
        with patch.object(flow, "_await_setup_completion", new_callable=AsyncMock):
            result = await flow._handle_user_data_response(SimpleNamespace(input_values={"show_placeholders": True}))
        assert isinstance(result, SetupComplete)
        saved = manager.add_or_update.call_args.args[0]
        assert saved.require_secure is secure
        assert saved.address == config.address
        assert server_url(saved.address, saved.port, require_secure=secure) == config.address

    asyncio.run(scenario())


def test_setup_account_connection_only_tries_https(config):
    with requests.Session() as session, patch("setup.MyPlexAccount") as account, patch("setup.PlexServer") as factory:
        resource = account.return_value.resource.return_value
        resource.preferred_connections.return_value = [config.address]
        result = get_server("Home", "user", "password", "", require_secure=True, session=session)
        assert result is factory.return_value
        resource.preferred_connections.assert_called_once_with(ssl=True)
        resource.connect.assert_not_called()
        account.assert_called_once_with("user", "password", session=session, timeout=5)


def test_setup_does_not_retry_certificate_failure_without_verification(config):
    with patch("setup.PlexServer", side_effect=requests.exceptions.SSLError("bad certificate")) as factory:
        result = get_server("", "", "", "token", config.address, require_secure=True)
        assert isinstance(result, SetupError)
        assert factory.call_count == 1
        assert "verify" not in factory.call_args.kwargs


def test_websocket_and_artwork_use_connected_https_endpoint_and_resource_token(config):
    async def scenario():
        api = PlexApiServer.__new__(PlexApiServer)
        api._baseurl = "https://discovered.plex.direct:32400"
        api._token = "resource-token"
        device = PlexServer(config)
        device._plex = api
        assert device.build_plex_url("/photo?width=100") == (
            "https://discovered.plex.direct:32400/photo?width=100&X-Plex-Token=resource-token"
        )
        assert device.build_plex_url("https://external.example/art") == "https://external.example/art"
        with_session = aiohttp.ClientSession()
        try:
            websocket = PlexWebsocket(api, callback=Mock(), session=with_session)
            assert (
                websocket.uri
                == "wss://discovered.plex.direct:32400/:/websockets/notifications?X-Plex-Token=resource-token"
            )
            assert websocket._ssl is None  # aiohttp verifies TLS with its default SSL context.
        finally:
            await with_session.close()
        device._plex = None
        assert device.build_plex_url("/art") == f"{config.address}/art?X-Plex-Token=test"

    asyncio.run(scenario())


def test_legacy_configuration_defaults_to_allowing_http(config):
    values = vars(config).copy()
    del values["require_secure"]
    assert not PlexConfig(**values).require_secure
