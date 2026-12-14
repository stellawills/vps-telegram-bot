"""Unit tests for Phase 3: Background task manager, VPS boot monitoring, and rebuild polling."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot

from bot.models import Instance
from bot.services.background import (
    _ACTIVE_TASKS,
    monitor_vps_boot,
    monitor_vps_rebuild,
    start_background_task,
    stop_all_background_tasks,
)
from bot.services.base import CloudService


@pytest.mark.asyncio
async def test_start_and_complete_background_task():
    """Verify background task is tracked while running and discarded when done."""
    executed = False

    async def sample_job():
        nonlocal executed
        await asyncio.sleep(0.01)
        executed = True

    task = start_background_task(sample_job())
    assert task in _ACTIVE_TASKS

    await task
    assert executed is True
    # Once finished, callback automatically discards the task from the tracking set
    assert task not in _ACTIVE_TASKS


@pytest.mark.asyncio
async def test_stop_all_background_tasks():
    """Verify stop_all_background_tasks cancels all running tasks cleanly."""
    async def infinite_job():
        await asyncio.sleep(100)

    task1 = start_background_task(infinite_job())
    task2 = start_background_task(infinite_job())

    assert len(_ACTIVE_TASKS) >= 2

    await stop_all_background_tasks()

    assert len(_ACTIVE_TASKS) == 0
    assert task1.cancelled()
    assert task2.cancelled()


@pytest.mark.asyncio
async def test_monitor_vps_boot_updates_message():
    """Verify monitor_vps_boot polls until running and edits message with live server details."""
    mock_bot = MagicMock(spec=Bot)
    mock_bot.edit_message_text = AsyncMock()
    mock_bot.send_message = AsyncMock()

    mock_cloud = AsyncMock(spec=CloudService)

    pending_instance = Instance(
        id=12345,
        label="prod-web",
        status="provisioning",
        region="us-east",
        type="g6-standard-1",
        image="linode/ubuntu22.04",
        ipv4=["203.0.113.50"],
        ipv6=None,
        specs={},
        created=None,
        tags=[],
    )
    running_instance = Instance(
        id=12345,
        label="prod-web",
        status="running",
        region="us-east",
        type="g6-standard-1",
        image="linode/ubuntu22.04",
        ipv4=["203.0.113.50"],
        ipv6=None,
        specs={},
        created=None,
        tags=[],
    )

    # First poll returns provisioning, second returns running
    mock_cloud.get_instance.side_effect = [pending_instance, running_instance]

    await monitor_vps_boot(
        bot=mock_bot,
        chat_id=111,
        message_id=222,
        cloud=mock_cloud,
        instance_id=12345,
        label="prod-web",
        region="us-east",
        has_firewall=True,
        max_attempts=5,
        interval_seconds=0.01,
    )

    mock_bot.edit_message_text.assert_awaited_once()
    call_args = mock_bot.edit_message_text.call_args[1]
    assert "203.0.113.50" in call_args["text"]
    assert "Running" in call_args["text"]
    assert "Firewall attached" in call_args["text"]


@pytest.mark.asyncio
async def test_monitor_vps_rebuild_updates_message():
    """Verify monitor_vps_rebuild polls until running and notifies completion."""
    mock_bot = MagicMock(spec=Bot)
    mock_bot.edit_message_text = AsyncMock()
    mock_bot.send_message = AsyncMock()

    mock_cloud = AsyncMock(spec=CloudService)

    rebuilding_instance = Instance(
        id=999,
        label="my-server",
        status="rebuilding",
        region="eu-central",
        type="s-1vcpu-1gb",
        image="ubuntu-22-04-x64",
        ipv4=["198.51.100.22"],
        ipv6=None,
        specs={},
        created=None,
        tags=[],
    )
    running_instance = Instance(
        id=999,
        label="my-server",
        status="running",
        region="eu-central",
        type="s-1vcpu-1gb",
        image="ubuntu-22-04-x64",
        ipv4=["198.51.100.22"],
        ipv6=None,
        specs={},
        created=None,
        tags=[],
    )

    mock_cloud.get_instance.side_effect = [rebuilding_instance, running_instance]

    await monitor_vps_rebuild(
        bot=mock_bot,
        chat_id=333,
        message_id=444,
        cloud=mock_cloud,
        instance_id=999,
        label="my-server",
        image_id="ubuntu-22-04-x64",
        max_attempts=5,
        interval_seconds=0.01,
    )

    mock_bot.edit_message_text.assert_awaited_once()
    call_args = mock_bot.edit_message_text.call_args[1]
    assert "Server rebuilt successfully" in call_args["text"]
    assert "198.51.100.22" in call_args["text"]
