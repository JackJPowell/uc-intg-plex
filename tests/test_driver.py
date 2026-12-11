"""Entry-point cleanup must cover initialization failure and run cancellation."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import driver


class DriverTests(unittest.IsolatedAsyncioTestCase):
    async def test_initialization_failure_and_cancellation_await_shutdown(self):
        for fail_init in (True, False):
            with self.subTest(fail_init=fail_init):
                running = asyncio.Event()

                async def run():
                    running.set()
                    await asyncio.Event().wait()

                instance = SimpleNamespace(
                    api=SimpleNamespace(config_dir_path="/tmp", init=AsyncMock()),
                    register_all_device_instances=AsyncMock(),
                    run=AsyncMock(side_effect=run),
                    shutdown=AsyncMock(),
                    on_device_added=Mock(),
                    on_device_removed=Mock(),
                )
                if fail_init:
                    instance.api.init.side_effect = RuntimeError("API startup failed")
                with (
                    patch("driver.BaseIntegrationDriver") as factory,
                    patch("driver.BaseConfigManager"),
                    patch("driver.get_config_path", return_value="/tmp"),
                    patch("driver.PlexSetupFlow.create_handler"),
                ):
                    factory.__getitem__.return_value.return_value = instance
                    main = asyncio.create_task(driver.main())
                    if fail_init:
                        with self.assertRaisesRegex(RuntimeError, "API startup failed"):
                            await main
                        instance.run.assert_not_awaited()
                    else:
                        await asyncio.wait_for(running.wait(), 2)
                        main.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await main
                    instance.shutdown.assert_awaited_once()
