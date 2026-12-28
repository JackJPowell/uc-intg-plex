"""Plex browser approval, setup routing, token persistence, and cancellation."""

import asyncio
import threading
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from plexapi.exceptions import Unauthorized
from ucapi import (
    AbortDriverSetup,
    DriverSetupRequest,
    IntegrationSetupError,
    RequestUserInput,
    SetupComplete,
    SetupError,
    UserDataResponse,
)

from const import PlexConfig
from plex import PlexServer
from plex_auth import PlexSignIn, account_servers
from setup import PlexSetupFlow, get_server


def flow():
    manager = Mock()
    manager.all.return_value = []
    manager.contains.return_value = False
    return PlexSetupFlow(manager, driver=Mock())


def fields(screen):
    assert isinstance(screen, RequestUserInput)
    return {field["id"]: field for field in screen.settings}


async def start_setup(setup):
    await setup.handle_driver_setup(DriverSetupRequest(reconfigure=False, setup_data={}))
    return await setup.handle_driver_setup(UserDataResponse({"restore_from_backup": False}))


def config(**kwargs):
    values = dict(
        identifier="player",
        name="TV",
        address="https://server.plex.direct:32400",
        username="",
        password="",
        auth_token="",
        server_name="server-id",
        port="32400",
        tv_selection="tv-poster-series",
        movie_selection="movie-poster",
        require_secure=True,
        myplex_token="account-token",
    )
    return PlexConfig(**(values | kwargs))


def test_library_browser_flow_uses_same_client_identifier_and_checks_only_on_continue():
    async def scenario():
        with (
            patch(
                "plex_auth.requests.post", return_value=Mock(ok=True, text='<pin id="123" code="browser-code"/>')
            ) as post,
            patch(
                "plex_auth.requests.get",
                side_effect=[
                    Mock(ok=True, text='<pin id="123"/>'),
                    Mock(ok=True, text='<pin id="123" authToken="account-token"/>'),
                ],
            ) as get,
        ):
            post.__name__ = "post"
            get.__name__ = "get"
            signin = PlexSignIn()
            assert not post.called and not get.called
            url = await signin.start()
            fragment = urlsplit(url).fragment
            params = parse_qs(fragment.split("?", 1)[1])
            assert url.startswith("https://app.plex.tv/auth/")
            assert params["code"] == ["browser-code"]
            assert post.call_args.kwargs["params"] == {"strong": True}
            assert params["clientID"] == [post.call_args.kwargs["headers"]["X-Plex-Client-Identifier"]]
            assert post.call_args.kwargs["headers"]["X-Plex-Product"] == "Unfolded Circle Plex"
            assert post.call_args.kwargs["timeout"] == 5
            assert not get.called
            assert await signin.check() is None
            assert await signin.check() == "account-token"
            assert get.call_args.args[0] == "https://plex.tv/api/v2/pins/123"
            assert get.call_args.kwargs["headers"]["X-Plex-Client-Identifier"] == params["clientID"][0]
            assert signin._login._thread is None

    asyncio.run(scenario())


def test_account_discovery_only_returns_servers_and_no_tokens():
    resources = [
        SimpleNamespace(provides="server", clientIdentifier="first", name="Home", accessToken="secret1"),
        SimpleNamespace(provides="client,player", clientIdentifier="tv", name="TV", accessToken="secret2"),
        SimpleNamespace(provides=None, clientIdentifier="unknown", name="Unknown"),
        SimpleNamespace(provides="server", clientIdentifier="second", name="Home", accessToken="secret3"),
    ]
    with patch("plex_auth.MyPlexAccount") as account, patch("plex_auth.requests.Session") as session:
        account.return_value.resources.return_value = resources
        assert account_servers("account-token") == [{"id": "first", "name": "Home"}, {"id": "second", "name": "Home"}]
        account.assert_called_once_with(
            token="account-token", session=session.return_value.__enter__.return_value, timeout=5
        )
        session.return_value.__exit__.assert_called_once()


def test_local_branch_has_no_plex_password_fields_or_browser_authorization():
    async def scenario():
        setup = flow()
        with patch("setup.PlexSignIn") as signin, patch("setup.get_server") as connect:
            choice = fields(await start_setup(setup))
            assert set(item["id"] for item in choice["connection_method"]["field"]["dropdown"]["items"]) == {
                "local",
                "myplex",
            }
            form = fields(await setup.handle_driver_setup(UserDataResponse({"connection_method": "local"})))
            assert set(form) == {"address", "port", "auth_token", "require_secure"}
            assert "password" in form["auth_token"]["field"]
            signin.assert_not_called()
            # Missing direct credentials must not accidentally invoke account/password login.
            assert isinstance(
                await setup.handle_driver_setup(UserDataResponse({"address": "plex.local"})), RequestUserInput
            )
            connect.assert_not_called()

    asyncio.run(scenario())


def test_browser_setup_pending_approval_server_selection_retry_and_save():
    async def scenario():
        setup = flow()
        player = SimpleNamespace(machineIdentifier="player", local=True, product="Android", title="TV")
        api = SimpleNamespace(
            _baseurl="https://server.plex.direct:32400",
            sessions=Mock(side_effect=[[], [SimpleNamespace(players=[player])]]),
        )
        signin = SimpleNamespace(
            start=AsyncMock(return_value="https://app.plex.tv/auth/#!?code=one"),
            url="https://app.plex.tv/auth/#!?code=one",
            check=AsyncMock(side_effect=[None, "account-token"]),
            cancel=Mock(),
        )
        with (
            patch("setup.PlexSignIn", return_value=signin),
            patch("setup.account_servers", return_value=[{"id": "server-id", "name": "Home"}]),
            patch("setup.get_server", return_value=api) as connect,
            patch.object(setup, "_await_setup_completion", new_callable=AsyncMock),
        ):
            await start_setup(setup)
            form = fields(await setup.handle_driver_setup(UserDataResponse({"connection_method": "myplex"})))
            assert "plex_signin_link" in form
            assert "password" not in form
            form = fields(await setup.handle_driver_setup(UserDataResponse({"plex_signin_action": "continue"})))
            assert "plex_signin_link" in form
            connect.assert_not_called()
            setup.config.add_or_update.assert_not_called()
            form = fields(await setup.handle_driver_setup(UserDataResponse({"plex_signin_action": "continue"})))
            assert form["server"]["field"]["dropdown"]["items"][0]["id"] == "server-id"
            assert form["require_secure"]["field"]["checkbox"]["value"] is True
            assert set(form) == {"server", "require_secure"}
            assert "account-token" not in repr(form)
            form = fields(
                await setup.handle_driver_setup(
                    UserDataResponse(
                        {
                            "server": "server-id",
                            "require_secure": True,
                        }
                    )
                )
            )
            assert "retry" in form
            form = fields(await setup.handle_driver_setup(UserDataResponse({"retry": True})))
            assert "player" in form
            assert connect.call_count == 2
            assert all(call.kwargs["myplex_token"] == "account-token" for call in connect.call_args_list)
            assert all(call.kwargs["password"] == "" for call in connect.call_args_list)
            await setup.handle_driver_setup(UserDataResponse({"player": "player"}))
            result = await setup.handle_driver_setup(UserDataResponse({"show_placeholders": True}))
            assert isinstance(result, SetupComplete)
            saved = setup.config.add_or_update.call_args.args[0]
            assert saved.myplex_token == "account-token"
            assert saved.server_name == "server-id"
            assert not saved.password and not saved.username and not saved.auth_token
            assert saved.require_secure
            assert setup._myplex_token == "" and setup._sign_in is None
            assert setup._pending_server_config is None

    asyncio.run(scenario())


def test_signin_restart_invalidates_previous_attempt_and_abort_clears_state():
    async def scenario():
        setup = flow()
        first = SimpleNamespace(start=AsyncMock(), check=AsyncMock(), url="https://app.plex.tv/first", cancel=Mock())
        second = SimpleNamespace(start=AsyncMock(), check=AsyncMock(), url="https://app.plex.tv/second", cancel=Mock())
        with patch("setup.PlexSignIn", side_effect=[first, second]):
            await start_setup(setup)
            await setup.handle_driver_setup(UserDataResponse({"connection_method": "myplex"}))
            form = await setup.handle_driver_setup(UserDataResponse({"plex_signin_action": "restart"}))
            first.cancel.assert_called_once()
            assert "second" in repr(form)
            setup._myplex_token = "temporary-token"
            await setup.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
            second.cancel.assert_called_once()
            assert setup._sign_in is None and setup._myplex_token == ""
            setup.config.add_or_update.assert_not_called()
            first.check.assert_not_awaited()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [ConnectionError("expired"), requests.Timeout("offline")])
def test_failed_check_offers_restart_without_saving(failure):
    async def scenario():
        setup = flow()
        signin = SimpleNamespace(
            start=AsyncMock(), check=AsyncMock(side_effect=failure), url="https://app.plex.tv/link", cancel=Mock()
        )
        with patch("setup.PlexSignIn", return_value=signin):
            await start_setup(setup)
            await setup.handle_driver_setup(UserDataResponse({"connection_method": "myplex"}))
            form = fields(await setup.handle_driver_setup(UserDataResponse({"plex_signin_action": "continue"})))
            assert "restart" in repr(form)
            setup.config.add_or_update.assert_not_called()
            assert not setup._myplex_token

    asyncio.run(scenario())


def test_expired_or_cancelled_attempt_never_makes_another_http_call():
    async def scenario():
        signin = PlexSignIn()
        with patch("plex_auth.requests.get") as get:
            signin._deadline = 0
            with pytest.raises(ConnectionError):
                await signin.check()
            signin = PlexSignIn()
            signin.cancel()
            with pytest.raises(ConnectionError):
                await signin.check()
            get.assert_not_called()

    asyncio.run(scenario())


def test_cancelled_request_drains_its_http_job():
    async def scenario():
        signin = PlexSignIn()
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        ended = threading.Event()

        def create_link():
            loop.call_soon_threadsafe(started.set)
            try:
                assert release.wait(5)
                return "https://app.plex.tv/link"
            finally:
                ended.set()

        with patch.object(signin._login, "oauthUrl", side_effect=create_link):
            request = asyncio.create_task(signin.start())
            try:
                await asyncio.wait_for(started.wait(), 2)
                request.cancel()
                signin.cancel()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert ended.is_set()
            assert signin.url == ""

    asyncio.run(scenario())


def test_setup_and_reconnect_use_account_token_then_server_resource_token():
    async def scenario():
        cfg = config()
        device = PlexServer(cfg)
        for module, connect in (
            (
                "setup",
                lambda: get_server(
                    cfg.server_name,
                    "",
                    "",
                    "",
                    myplex_token=cfg.myplex_token,
                    require_secure=True,
                ),
            ),
            ("plex", device._get_plex_server),
        ):
            factory_name = "PlexServer" if module == "setup" else "PlexApiServer"
            with patch(f"{module}.MyPlexAccount") as account, patch(f"{module}.{factory_name}") as factory:
                resource = account.return_value.resource.return_value
                resource.accessToken = "server-token"
                resource.preferred_connections.return_value = [cfg.address]
                assert connect() is factory.return_value
                assert account.call_args.kwargs["token"] == "account-token"
                account.return_value.resource.assert_called_once_with("server-id")
                assert factory.call_args.kwargs["token"] == "server-token"
                assert factory.call_args.kwargs["baseurl"] == cfg.address
                resource.preferred_connections.assert_called_once_with(ssl=True)

    asyncio.run(scenario())


def test_revoked_account_token_does_not_fall_back_to_password_login():
    with patch("setup.MyPlexAccount", side_effect=Unauthorized("revoked")) as account:
        result = get_server("server-id", "", "", "", myplex_token="revoked-token")
        assert isinstance(result, SetupError)
        account.assert_called_once()
        assert account.call_args.kwargs["token"] == "revoked-token"


def test_new_token_fields_are_optional_for_existing_configs_and_hidden_in_repr():
    cfg = config(password="password-secret", auth_token="direct-token")
    assert "password-secret" not in repr(cfg)
    assert "direct-token" not in repr(cfg)
    assert "account-token" not in repr(cfg)
    values = asdict(cfg)
    del values["myplex_token"]
    legacy = PlexConfig(**values)
    assert legacy.myplex_token == ""


def test_signin_creation_failure_offers_new_link_without_server_requests():
    async def scenario():
        setup = flow()
        signin = SimpleNamespace(start=AsyncMock(side_effect=requests.Timeout("offline")), cancel=Mock())
        with patch("setup.PlexSignIn", return_value=signin), patch("setup.get_server") as connect:
            await start_setup(setup)
            form = fields(await setup.handle_driver_setup(UserDataResponse({"connection_method": "myplex"})))
            assert "plex_signin_link" not in form
            assert form["plex_signin_action"]["field"]["dropdown"]["value"] == "restart"
            assert setup._sign_in is None
            signin.cancel.assert_called_once()
            connect.assert_not_called()

    asyncio.run(scenario())


def test_empty_account_discovery_can_be_retried_and_defaults_to_https():
    async def scenario():
        setup = flow()
        signin = SimpleNamespace(
            start=AsyncMock(),
            check=AsyncMock(return_value="account-token"),
            url="https://app.plex.tv/auth/",
            cancel=Mock(),
        )
        with (
            patch("setup.PlexSignIn", return_value=signin),
            patch(
                "setup.account_servers",
                side_effect=[requests.Timeout("offline"), [{"id": "server-id", "name": "Home"}]],
            ),
            patch(
                "setup.get_server",
                return_value=SimpleNamespace(_baseurl="https://server:32400", sessions=Mock(return_value=[])),
            ) as connect,
        ):
            await start_setup(setup)
            await setup.handle_driver_setup(UserDataResponse({"connection_method": "myplex"}))
            form = fields(await setup.handle_driver_setup(UserDataResponse({"plex_signin_action": "continue"})))
            assert "servers_info" in form and "server" not in form
            form = fields(await setup.handle_driver_setup(UserDataResponse({})))
            assert "server" in form
            await setup.handle_driver_setup(UserDataResponse({"server": "server-id"}))
            assert connect.call_args.kwargs["require_secure"] is True
            assert connect.call_args.kwargs["myplex_token"] == "account-token"

    asyncio.run(scenario())


@pytest.mark.parametrize("method", ["local", "myplex"])
@pytest.mark.parametrize("value,secure", [(False, False), ("false", False), (True, True), ("true", True)])
def test_setup_checkbox_values_select_protocol_and_persist_as_booleans(method, value, secure):
    async def scenario():
        setup = flow()
        setup._pre_discovery_data["connection_method"] = method
        if method == "myplex":
            setup._myplex_token = "account-token"
            setup._myplex_servers = [{"id": "server-id", "name": "Home"}]
        player = SimpleNamespace(machineIdentifier="player", local=True, product="Android", title="TV")
        api = SimpleNamespace(
            _baseurl=f"{'https' if secure else 'http'}://10.0.0.10:32400",
            sessions=Mock(return_value=[SimpleNamespace(players=[player])]),
        )
        with patch("setup.MyPlexAccount") as account, patch("setup.PlexServer", return_value=api) as factory:
            resource = account.return_value.resource.return_value
            resource.accessToken = "server-token"
            resource.preferred_connections.return_value = [api._baseurl]
            await setup.query_device(
                {
                    "address": "10.0.0.10",
                    "auth_token": "local-token",
                    "server": "server-id",
                    "require_secure": value,
                }
            )
            assert factory.call_args.kwargs["baseurl"] == api._baseurl
            assert setup._pending_device_config.require_secure is secure
            assert setup._pending_server_config["require_secure"] is secure
            assert factory.call_args.kwargs["token"] == ("server-token" if method == "myplex" else "local-token")
            if method == "myplex":
                if secure:
                    resource.preferred_connections.assert_called_once_with(ssl=True)
                else:
                    resource.preferred_connections.assert_called_once_with()

    asyncio.run(scenario())
