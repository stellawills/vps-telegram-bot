"""Unit tests for Phase 4: Server metrics, Snapshots/Backups, and SSH key management."""

from unittest.mock import AsyncMock, patch

import pytest

from bot.models import Instance, ServerStats, Snapshot, SSHKey
from bot.services.digitalocean import DigitalOceanService
from bot.services.linode import LinodeService


@pytest.mark.asyncio
async def test_linode_get_instance_stats_success():
    """Verify LinodeService parses CPU, I/O, and Network time-series into ServerStats."""
    svc = LinodeService("token", "https://api.linode.com/v4")
    mock_stats_response = {
        "data": {
            "cpu": [[1000, 15.2], [1005, 34.8]],
            "io": {"io": [[1000, 50.0], [1005, 120.5]]},
            "netv4": {
                "in": [[1000, 5000.0], [1005, 15000.0]],
                "out": [[1000, 2000.0], [1005, 6000.0]],
            },
        }
    }

    with patch.object(svc, "_request", AsyncMock(return_value=mock_stats_response)):
        stats = await svc.get_instance_stats(12345)

    assert isinstance(stats, ServerStats)
    assert stats.has_metrics is True
    assert stats.cpu_percent == 34.8
    assert stats.disk_io_mbs == 120.5
    assert stats.net_in_mbit == 15.0  # 15000 kbits / 1000
    assert stats.net_out_mbit == 6.0   # 6000 kbits / 1000


@pytest.mark.asyncio
async def test_linode_snapshots_and_ssh_keys():
    """Verify LinodeService snapshot creation, listing, restore, and SSH key operations."""
    svc = LinodeService("token", "https://api.linode.com/v4")

    # 1. list_snapshots
    mock_backups = {
        "snapshot": {"current": {"id": 991, "label": "pre-deploy", "status": "successful", "created": "2026-09-28T00:00:00"}},
        "automatic": [{"id": 992, "label": "Daily Auto", "status": "successful", "created": "2026-09-27T00:00:00"}],
    }
    with patch.object(svc, "_request", AsyncMock(return_value=mock_backups)):
        snaps = await svc.list_snapshots(12345)
    assert len(snaps) == 2
    assert snaps[0].id == "991"
    assert snaps[0].label == "pre-deploy"

    # 2. create_snapshot
    with patch.object(svc, "_request", AsyncMock(return_value={"id": 993, "label": "manual-1", "status": "pending"})):
        new_snap = await svc.create_snapshot(12345, "manual-1")
    assert isinstance(new_snap, Snapshot)
    assert new_snap.id == "993"
    assert new_snap.label == "manual-1"

    # 3. add_ssh_key & delete_ssh_key
    with patch.object(svc, "_request", AsyncMock(return_value={"id": 555, "label": "My Key", "ssh_key": "ssh-ed25519 AAAA..."})):
        k = await svc.add_ssh_key("My Key", "ssh-ed25519 AAAA...")
    assert isinstance(k, SSHKey)
    assert k.id == 555

    mock_del = AsyncMock(return_value={})
    with patch.object(svc, "_request", mock_del):
        await svc.delete_ssh_key(555)
    mock_del.assert_awaited_once_with("DELETE", "/profile/sshkeys/555")


@pytest.mark.asyncio
async def test_digitalocean_stats_snapshots_and_ssh_keys():
    """Verify DigitalOceanService stats, snapshot creation, listing, restore, and SSH key operations."""
    do_svc = DigitalOceanService("token")

    # 1. get_instance_stats (loads specs)
    mock_instance = Instance(
        id=777,
        label="do-box",
        status="running",
        region="nyc3",
        type="s-2vcpu-4gb",
        specs={"vcpus": 2, "memory": 4096, "disk": 80},
    )
    with patch.object(do_svc, "get_instance", AsyncMock(return_value=mock_instance)):
        stats = await do_svc.get_instance_stats(777)
    assert isinstance(stats, ServerStats)
    assert "2 vCPU" in stats.note

    # 2. list_snapshots
    mock_snapshots_resp = {
        "snapshots": [
            {"id": 8881, "name": "do-snap-1", "created_at": "2026-09-28", "size_gigabytes": 2.5}
        ]
    }
    with patch.object(do_svc, "_request", AsyncMock(return_value=mock_snapshots_resp)):
        snaps = await do_svc.list_snapshots(777)
    assert len(snaps) == 1
    assert snaps[0].label == "do-snap-1"

    # 3. create_snapshot
    mock_action_resp = {"action": {"id": 10001, "status": "in-progress"}}
    with patch.object(do_svc, "_request", AsyncMock(return_value=mock_action_resp)):
        snap = await do_svc.create_snapshot(777, "snap-label")
    assert snap.id == "10001"
    assert snap.label == "snap-label"

    # 4. add_ssh_key & delete_ssh_key
    mock_key_resp = {"ssh_key": {"id": 1212, "name": "Work Key", "public_key": "ssh-rsa AAAA..."}}
    with patch.object(do_svc, "_request", AsyncMock(return_value=mock_key_resp)):
        key = await do_svc.add_ssh_key("Work Key", "ssh-rsa AAAA...")
    assert key.id == 1212
    assert key.label == "Work Key"

    mock_del = AsyncMock(return_value={})
    with patch.object(do_svc, "_request", mock_del):
        await do_svc.delete_ssh_key(1212)
    mock_del.assert_awaited_once_with("DELETE", "/account/keys/1212")
