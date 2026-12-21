"""Unit tests for the combined entrypoint of the agent: the operator, the status reporter and the operation loop."""

import asyncio
from unittest.mock import MagicMock

import pytest


class TestOnStartup:
    @pytest.mark.anyio
    async def test_configures_peering(self) -> None:
        from styrmin_backend.entrypoint.combined import on_startup

        settings = MagicMock()
        settings.peering = MagicMock()

        await on_startup(settings=settings)

        assert settings.peering.name == "styrmin-operator"
        assert settings.peering.mandatory is True
        assert settings.peering.priority == 100


class TestOnCleanup:
    @pytest.mark.anyio
    async def test_sets_shutdown_event(self) -> None:
        from styrmin_backend.entrypoint import combined

        combined._shutdown = asyncio.Event()
        assert not combined._shutdown.is_set()

        await combined.on_cleanup()

        assert combined._shutdown.is_set()
