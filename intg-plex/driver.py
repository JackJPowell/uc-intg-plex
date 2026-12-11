"""
This module implements a Remote Two integration driver for Plex.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio

from ucapi_framework import BaseConfigManager, BaseIntegrationDriver, get_config_path

from const import PlexConfig
from media_player import PlexMediaPlayer
from plex import PlexServer
from setup import PlexSetupFlow


async def main() -> None:
    """Start the Remote integration driver."""
    BaseIntegrationDriver.configure_logging()

    driver = BaseIntegrationDriver[PlexServer, PlexConfig](
        device_class=PlexServer,
        entity_classes=[PlexMediaPlayer],
        driver_id="plex_driver",
    )

    driver.config_manager = BaseConfigManager(
        get_config_path(driver.api.config_dir_path),
        driver.on_device_added,
        driver.on_device_removed,
        config_class=PlexConfig,
    )

    try:
        await driver.register_all_device_instances()
        setup_handler = PlexSetupFlow.create_handler(driver)
        await driver.api.init("driver.json", setup_handler)
        await driver.run()
    finally:
        await driver.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
