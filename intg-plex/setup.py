"""
Setup flow for Plex integration.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from typing import Any, cast

import requests
from packaging.version import Version
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer
from ucapi import (
    IntegrationSetupError,
    RequestUserInput,
    SetupAction,
    SetupError,
    UserDataResponse,
)
from ucapi_framework import (
    BaseConfigManager,
    BaseDiscovery,
    BaseIntegrationDriver,
    BaseSetupFlow,
    EntityMigrationMapping,
    MigrationData,
)

from connection import connect_resource, server_url
from const import PlexConfig

_LOG = logging.getLogger(__name__)


class PlexSetupFlow(BaseSetupFlow[PlexConfig]):
    """Plex integration setup flow handler."""

    def __init__(
        self,
        config_manager: BaseConfigManager[PlexConfig],
        *,
        driver: BaseIntegrationDriver[Any, PlexConfig],
        discovery: BaseDiscovery | None = None,
        device_class: type | None = None,
    ) -> None:
        """Initialize setup flow with state tracking."""
        super().__init__(
            config_manager,
            discovery=discovery,
            driver=driver,
            device_class=device_class,
        )
        self._available_clients: list[dict[str, Any]] = []
        self._pending_server_config: dict[str, Any] | None = None

    def get_manual_entry_form(self) -> RequestUserInput:
        """Get the manual entry form for Plex server connection."""
        return RequestUserInput(
            {"en": "Connection Details"},
            [
                {
                    "id": "info",
                    "label": {
                        "en": "There are two options for establishing a connection to your Plex server. Please fill out one",
                    },
                    "field": {
                        "label": {
                            "value": {
                                "en": "Local Direct",
                            }
                        }
                    },
                },
                {
                    "field": {"text": {"value": ""}},
                    "id": "address",
                    "label": {
                        "en": "Server address (https://hostname for secure connections)",
                        "de": "IP-Adresse",
                        "fr": "Adresse IP",
                    },
                },
                {
                    "field": {"text": {"value": ""}},
                    "id": "port",
                    "label": {"en": "Server port (default 32400)", "fr": "Port du serveur (32400 par défaut)"},
                },
                {
                    "field": {"text": {"value": ""}},
                    "id": "auth_token",
                    "label": {"en": "Auth Token"},
                },
                {
                    "id": "require_secure",
                    "label": {"en": "Require secure server connections (HTTPS only)"},
                    "field": {"checkbox": {"value": False}},
                },
                {
                    "id": "info2",
                    "label": {
                        "en": "Internet Required",
                    },
                    "field": {
                        "label": {
                            "value": {
                                "en": "MyPlex",
                            }
                        }
                    },
                },
                {
                    "field": {"text": {"value": ""}},
                    "id": "server",
                    "label": {"en": "Plex Server Name"},
                },
                {
                    "field": {"text": {"value": ""}},
                    "id": "username",
                    "label": {"en": "Username", "fr": "Utilisateur"},
                },
                {
                    "field": {"text": {"value": ""}},
                    "id": "password",
                    "label": {"en": "Password", "fr": "Mot de passe"},
                },
            ],
        )

    async def query_device(self, input_values: dict[str, Any]) -> RequestUserInput | SetupError:
        """
        Validate server connection and return a form for client selection.

        This method is called after the user fills in server connection details.
        It connects to the Plex server and returns a screen listing available clients for selection.
        """
        address = input_values.get("address", "")
        port = input_values.get("port", "") or "32400"
        username = input_values.get("username", "")
        password = input_values.get("password", "")
        auth_token = input_values.get("auth_token", "")
        server_name = input_values.get("server", "")

        require_secure = cast(bool, input_values.get("require_secure", False))

        try:
            with requests.Session() as http_session:
                server = get_server(
                    server_name=server_name,
                    username=username,
                    password=password,
                    auth_token=auth_token,
                    url=address,
                    port=port,
                    require_secure=require_secure,
                    session=http_session,
                )

                if isinstance(server, SetupError):
                    return server

                address = server._baseurl

                # Store server config for later use
                self._pending_server_config = {
                    "address": address,
                    "port": port,
                    "username": username,
                    "password": password,
                    "auth_token": auth_token,
                    "server": server_name,
                    "require_secure": require_secure,
                }

                # The framework routes further screens only while a typed config is pending.
                # Client identity is filled in after selection, before this can be saved.
                self._pending_device_config = PlexConfig(
                    identifier="",
                    name="",
                    address=address,
                    port=port,
                    username=username,
                    password=password,
                    auth_token=auth_token,
                    server_name=server_name,
                    tv_selection="",
                    movie_selection="",
                    require_secure=require_secure,
                )

                # Get list of active clients
                self._available_clients = []

                for session in server.sessions():
                    for player in session.players:
                        if (
                            player.machineIdentifier not in [d.identifier for d in self.config.all()]
                            and player.local is True
                            and "plex web" not in (player.product or "").lower()
                        ):
                            self._available_clients.append(
                                {
                                    "id": player.machineIdentifier,
                                    "label": {"en": f"{player.title} ({player.product})"},
                                    "title": player.title,
                                    "product": player.product,
                                }
                            )

                if not self._available_clients:
                    # No clients found, show message and ask to try again
                    return RequestUserInput(
                        {"en": "No Active Sessions"},
                        [
                            {
                                "id": "info",
                                "label": {
                                    "en": "No active Plex clients found. Please start playing something on a client and try again.",
                                },
                                "field": {
                                    "label": {
                                        "value": {
                                            "en": "Make sure the client is actively playing media and on the same network.",
                                        }
                                    }
                                },
                            },
                            {
                                "id": "retry",
                                "label": {"en": "Try Again"},
                                "field": {"checkbox": {"value": True}},
                            },
                        ],
                    )

                # Return client selection screen
                return RequestUserInput(
                    {"en": "Select Plex Client"},
                    [
                        {
                            "id": "info",
                            "label": {
                                "en": "Client Selection",
                            },
                            "field": {
                                "label": {
                                    "value": {
                                        "en": "Please select the Plex Client you would like to control.",
                                    }
                                }
                            },
                        },
                        {
                            "id": "player",
                            "label": {"en": "Available Players"},
                            "field": {
                                "dropdown": {
                                    "value": self._available_clients[0]["id"],
                                    "items": [{"id": c["id"], "label": c["label"]} for c in self._available_clients],
                                }
                            },
                        },
                    ],
                )
        except Exception as ex:
            _LOG.error("Cannot connect to server %s: %s", address, ex)
            return SetupError(error_type=IntegrationSetupError.CONNECTION_REFUSED)

    async def get_additional_configuration_screen(
        self, device_config: PlexConfig, previous_input: dict[str, Any]
    ) -> RequestUserInput:
        """
        Show artwork selection screen after client is selected.

        This is called after the client selection is made.
        """
        dropdown_tv_settings = [
            {"id": "tv-poster-series", "label": {"en": "Series Poster"}},
            {"id": "tv-poster-season", "label": {"en": "Season Poster"}},
            {"id": "tv-poster-episode", "label": {"en": "Episode Poster"}},
            {"id": "tv-poster-art", "label": {"en": "Series Background Art"}},
        ]

        dropdown_movie_settings = [
            {"id": "movie-poster", "label": {"en": "Movie Poster"}},
            {"id": "movie-art", "label": {"en": "Movie Background Art"}},
        ]

        dropdown_page_size = [
            {"id": "10", "label": {"en": "10 items per page"}},
            {"id": "20", "label": {"en": "20 items per page"}},
            {"id": "50", "label": {"en": "50 items per page"}},
            {"id": "100", "label": {"en": "100 items per page"}},
        ]

        dropdown_sort_order = [
            {"id": "titleSort:asc", "label": {"en": "Title (A → Z)"}},
            {"id": "titleSort:desc", "label": {"en": "Title (Z → A)"}},
            {"id": "year:desc", "label": {"en": "Year (newest first)"}},
            {"id": "addedAt:desc", "label": {"en": "Date Added (newest first)"}},
            {"id": "rating:desc", "label": {"en": "Rating (highest first)"}},
        ]

        # Current values (if editing an existing device)
        current_page_size = str(getattr(device_config, "page_size", 20) or 20)
        current_sort_order = getattr(device_config, "sort_order", "titleSort:asc") or "titleSort:asc"

        return RequestUserInput(
            {"en": "Artwork & Browse Settings"},
            [
                {
                    "id": "details",
                    "label": {"en": "Artwork Settings"},
                    "field": {
                        "label": {
                            "value": {
                                "en": "Choose which artwork to display for TV shows and movies.",
                            }
                        }
                    },
                },
                {
                    "id": "tv_selection",
                    "label": {"en": "TV Shows"},
                    "field": {
                        "dropdown": {
                            "value": device_config.tv_selection or dropdown_tv_settings[0]["id"],
                            "items": dropdown_tv_settings,
                        }
                    },
                },
                {
                    "id": "movie_selection",
                    "label": {"en": "Movies"},
                    "field": {
                        "dropdown": {
                            "value": device_config.movie_selection or dropdown_movie_settings[0]["id"],
                            "items": dropdown_movie_settings,
                        }
                    },
                },
                {
                    "id": "show_placeholders",
                    "label": {"en": "Show Placeholder Artwork"},
                    "field": {"checkbox": {"value": getattr(device_config, "show_placeholders", True)}},
                },
                {
                    "id": "browse_settings",
                    "label": {"en": "Media Browse Settings"},
                    "field": {
                        "label": {
                            "value": {
                                "en": "Configure pagination and sort order for media browsing.",
                            }
                        }
                    },
                },
                {
                    "id": "page_size",
                    "label": {"en": "Items per Page"},
                    "field": {
                        "dropdown": {
                            "value": current_page_size,
                            "items": dropdown_page_size,
                        }
                    },
                },
                {
                    "id": "sort_order",
                    "label": {"en": "Sort Order"},
                    "field": {
                        "dropdown": {
                            "value": current_sort_order,
                            "items": dropdown_sort_order,
                        }
                    },
                },
            ],
        )

    async def handle_additional_configuration_response(
        self, msg: UserDataResponse
    ) -> SetupAction | RequestUserInput | PlexConfig:
        """
        Handle the artwork selection response and complete setup.

        This is called after user selects artwork preferences.
        """
        # Check if user clicked retry on "no clients" screen
        if "retry" in msg.input_values and "player" not in msg.input_values:
            # Return to manual entry to re-scan for clients
            if self._pending_server_config is None:
                return SetupError(error_type=IntegrationSetupError.OTHER)
            return await self.query_device(self._pending_server_config)

        # Server connection details stay separate from the framework's pending PlexConfig.
        if "player" in msg.input_values and self._pending_server_config is not None:
            # User selected a client, now we need to create device and show artwork screen
            machine_identifier = msg.input_values["player"]

            # Find the selected client
            selected_client = None
            for client in self._available_clients:
                if client["id"] == machine_identifier:
                    selected_client = client
                    break

            if not selected_client:
                _LOG.error("Selected client not found: %s", machine_identifier)
                return SetupError(error_type=IntegrationSetupError.OTHER)

            name = f"{selected_client.get('title', 'Unknown')} ({selected_client.get('product', 'Unknown')})"

            # Create device config with server details
            device = PlexConfig(
                identifier=machine_identifier,
                name=name,
                address=self._pending_server_config["address"],
                port=self._pending_server_config["port"],
                username=self._pending_server_config["username"],
                password=self._pending_server_config["password"],
                auth_token=self._pending_server_config["auth_token"],
                server_name=self._pending_server_config["server"],
                require_secure=self._pending_server_config["require_secure"],
                tv_selection="",  # Will be set in next screen
                movie_selection="",
            )

            # Store as pending and show artwork screen
            self._pending_device_config = device
            self._pending_server_config = None
            return await self.get_additional_configuration_screen(device, msg.input_values)

        # User completed artwork + browse settings selection
        pending_device = self._pending_device_config
        if pending_device is None or self._pending_server_config is not None:
            return SetupError(error_type=IntegrationSetupError.OTHER)

        tv_selection = msg.input_values.get(
            "tv_selection",
            pending_device.tv_selection or "tv-poster-series",
        )
        movie_selection = msg.input_values.get(
            "movie_selection",
            pending_device.movie_selection or "movie-poster",
        )
        page_size = int(msg.input_values.get("page_size", 20))
        sort_order = msg.input_values.get("sort_order", "titleSort:asc")

        # Update the pending device with artwork + browse selections
        return PlexConfig(
            identifier=pending_device.identifier,
            name=pending_device.name,
            address=pending_device.address,
            port=pending_device.port,
            username=pending_device.username,
            password=pending_device.password,
            auth_token=pending_device.auth_token,
            server_name=pending_device.server_name,
            require_secure=pending_device.require_secure,
            tv_selection=tv_selection,
            movie_selection=movie_selection,
            page_size=page_size,
            sort_order=sort_order,
            # The checkbox schema guarantees a bool; ucapi types all form values as str | bool.
            show_placeholders=cast(
                bool,
                msg.input_values.get(
                    "show_placeholders",
                    pending_device.show_placeholders,
                ),
            ),
        )

    async def is_migration_required(self, previous_version: str) -> bool:
        """
        Check if migration is required for existing configuration.

        :param previous_version: Previous version of the integration
        :return: True if migration is required, False otherwise
        """
        # Migrations required for versions 1.0.2 and below
        if Version(previous_version) <= Version("1.0.2"):
            return True
        return False

    async def get_migration_data(self, previous_version: str, current_version: str) -> MigrationData:
        """Generate entity ID mappings for migration.

        Returns:
            MigrationData with driver IDs and entity mappings
        """

        mappings: list[EntityMigrationMapping] = []

        # Iterate through all configured devices
        for device in self.config.all():
            mappings.append(
                {
                    "previous_entity_id": f"{device.identifier}",
                    "new_entity_id": f"media_player.{device.identifier}",
                }
            )

        return {
            "previous_driver_id": "plex_driver",
            "new_driver_id": "plex_driver",
            "entity_mappings": mappings,
        }


def get_server(
    server_name: str,
    username: str,
    password: str,
    auth_token: str,
    url: str = "",
    port: str = "",
    *,
    require_secure: bool = False,
    session: requests.Session | None = None,
) -> PlexServer | SetupError:
    """Connect using the same URL and HTTPS policy as runtime initialization."""
    try:
        if auth_token:
            address = server_url(url, port, require_secure=require_secure)
            server = PlexServer(baseurl=address, token=auth_token, timeout=5, session=session)
        else:
            account = MyPlexAccount(username, password, session=session, timeout=5)
            server = connect_resource(account.resource(server_name), PlexServer, session, require_secure=require_secure)
        _LOG.debug("Plex server connection succeeded")
    except Exception as ex:
        _LOG.warning("Cannot connect to Plex server: %s", ex)
        return SetupError(error_type=IntegrationSetupError.CONNECTION_REFUSED)

    return server
