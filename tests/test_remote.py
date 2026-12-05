"""Verify optional command parameters are safe at the remote API boundary."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ucapi import StatusCodes

from remote import PlexRemote


class RemoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_parameters_do_not_raise(self):
        remote = PlexRemote.__new__(PlexRemote)
        remote._device = SimpleNamespace(client=Mock())
        self.assertEqual(await remote.handle_command("remote.send", None), StatusCodes.NOT_IMPLEMENTED)
