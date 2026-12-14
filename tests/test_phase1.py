"""Unit tests for Phase 1 fixes: DO resize, cloud-init auth, and ApiKeyMiddleware lifecycle."""

from unittest.mock import AsyncMock, patch

import pytest

from bot.middlewares.apikey import ApiKeyMiddleware
from bot.services.base import CloudService
from bot.services.digitalocean import DigitalOceanService
from bot.services.linode import LinodeService


def test_cloud_service_interface_compliance():
    """Verify that both LinodeService and DigitalOceanService implement all CloudService abstract methods."""
    linode_svc = LinodeService("dummy-token", "https://api.linode.com/v4")
    do_svc = DigitalOceanService("dummy-token")

    assert isinstance(linode_svc, CloudService)
    assert isinstance(do_svc, CloudService)

    # Check resize_instance is callable on both
    assert callable(linode_svc.resize_instance)
    assert callable(do_svc.resize_instance)


@pytest.mark.asyncio
async def test_digitalocean_resize_instance():
    """Verify that DigitalOceanService.resize_instance calls the correct DO action endpoint."""
    do_svc = DigitalOceanService("dummy-token")
    mock_request = AsyncMock(return_value={"action": {"id": 12345, "status": "in-progress"}})

    with patch.object(do_svc, "_request", mock_request):
        await do_svc.resize_instance(instance_id=98765, type_id="s-2vcpu-4gb")

    mock_request.assert_awaited_once_with(
        "POST",
        "/droplets/98765/actions",
        {"type": "resize", "size": "s-2vcpu-4gb", "disk": False},
    )


@pytest.mark.asyncio
async def test_digitalocean_create_instance_cloud_init_and_image():
    """Verify cloud-init user_data enables PasswordAuthentication & root login, and handles numeric image IDs."""
    do_svc = DigitalOceanService("dummy-token")
    mock_request = AsyncMock(return_value={
        "droplet": {
            "id": 111,
            "name": "my-droplet",
            "status": "active",
            "region": {"slug": "nyc3"},
            "size_slug": "s-1vcpu-1gb",
            "image": {"slug": "ubuntu-22-04-x64"},
            "networks": {"v4": [{"ip_address": "192.0.2.1"}]},
            "tags": [],
            "memory": 1024,
            "disk": 25,
            "vcpus": 1,
        }
    })

    payload = {
        "label": "test-vps",
        "region": "nyc3",
        "type": "s-1vcpu-1gb",
        "image": "14567890",  # Numeric string
        "root_pass": "SuperSecretPass123!",
        "backups_enabled": False,
        "tags": ["web"],
    }

    with patch.object(do_svc, "_request", mock_request):
        instance = await do_svc.create_instance(payload)

    assert instance.id == 111
    assert instance.label == "my-droplet"

    call_args = mock_request.call_args[0]
    method, endpoint, do_payload = call_args[0], call_args[1], call_args[2]

    assert method == "POST"
    assert endpoint == "/droplets"
    # Verify image ID was cast to integer
    assert do_payload["image"] == 14567890
    # Verify user_data configures SSH password authentication
    user_data = do_payload["user_data"]
    assert "SuperSecretPass123!" in user_data
    assert "PasswordAuthentication yes" in user_data
    assert "PermitRootLogin yes" in user_data


@pytest.mark.asyncio
async def test_digitalocean_rebuild_instance_numeric_image():
    """Verify rebuild_instance converts numeric image IDs to integer."""
    do_svc = DigitalOceanService("dummy-token")
    mock_request = AsyncMock(return_value={"action": {"id": 999}})

    with patch.object(do_svc, "_request", mock_request):
        await do_svc.rebuild_instance(12345, "55443322", "dummy-root-pass")

    mock_request.assert_awaited_once_with(
        "POST",
        "/droplets/12345/actions",
        {"type": "rebuild", "image": 55443322},
    )


@pytest.mark.asyncio
async def test_apikey_middleware_lifecycle_and_close():
    """Verify ApiKeyMiddleware closes cached client sessions properly."""
    middleware = ApiKeyMiddleware(linode_base_url="https://api.linode.com/v4", max_cache_size=2)

    mock_service_1 = AsyncMock(spec=CloudService)
    mock_service_2 = AsyncMock(spec=CloudService)

    middleware._cache[101] = ("linode", "token1", mock_service_1)
    middleware._cache[102] = ("do", "token2", mock_service_2)

    await middleware.close()

    assert len(middleware._cache) == 0
    mock_service_1.close.assert_awaited_once()
    mock_service_2.close.assert_awaited_once()
