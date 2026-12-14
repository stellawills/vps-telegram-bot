"""Unit tests for the Bugfix + UX Polish pass."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.handlers.common import _switch_button, _welcome
from bot.handlers.provisioning import _IN_FLIGHT_PROVISIONS, _summary, provision
from bot.models import Firewall
from bot.services.digitalocean import DigitalOceanService, _droplet_to_instance
from bot.services.errors import friendly_api_error
from bot.services.linode import LinodeService
from bot.utils.text import instance_text


@pytest.mark.asyncio
async def test_linode_ssh_key_endpoints_have_no_hyphen():
    """Verify LinodeService add/delete SSH keys hit /profile/sshkeys (not /profile/ssh-keys)."""
    svc = LinodeService("tok", "https://api.linode.com/v4")
    mock_req = AsyncMock(return_value={"id": 42, "label": "laptop", "ssh_key": "ssh-ed25519 AAAA"})
    with patch.object(svc, "_request", mock_req):
        await svc.add_ssh_key("laptop", "ssh-ed25519 AAAA")
    mock_req.assert_awaited_once_with(
        "POST", "/profile/sshkeys", {"label": "laptop", "ssh_key": "ssh-ed25519 AAAA"}
    )

    mock_del = AsyncMock(return_value={})
    with patch.object(svc, "_request", mock_del):
        await svc.delete_ssh_key(42)
    mock_del.assert_awaited_once_with("DELETE", "/profile/sshkeys/42")


@pytest.mark.asyncio
async def test_linode_catalogue_ttl_cache():
    """Verify list_regions caches results and avoids redundant API calls within TTL."""
    svc = LinodeService("tok", "https://api.linode.com/v4")
    mock_req = AsyncMock(
        return_value={"data": [{"id": "us-east", "label": "Newark, NJ", "country": "us", "status": "ok"}]}
    )
    with patch.object(svc, "_request", mock_req):
        r1 = await svc.list_regions()
        r2 = await svc.list_regions()
    assert len(r1) == 1
    assert r1 == r2
    assert mock_req.await_count == 1


def test_digitalocean_disk_converted_to_mb_for_display():
    """Verify DigitalOcean disk GB is converted to MB so instance_text displays GB, not MB."""
    droplet = {
        "id": 1001,
        "name": "do-app",
        "status": "active",
        "region": {"slug": "fra1"},
        "size_slug": "s-1vcpu-1gb",
        "image": {"slug": "ubuntu-24-04-x64"},
        "networks": {"v4": [{"ip_address": "203.0.113.10"}]},
        "memory": 1024,
        "disk": 25,  # 25 GB from DO API
        "vcpus": 1,
        "tags": [],
    }
    inst = _droplet_to_instance(droplet)
    assert inst.specs["disk"] == 25 * 1024
    rendered = instance_text(inst)
    assert "25 GB disk" in rendered
    assert "25 MB disk" not in rendered


@pytest.mark.asyncio
async def test_digitalocean_user_data_escapes_special_password_chars():
    """Verify passwords containing single quotes or shell metacharacters are safely quoted."""
    do_svc = DigitalOceanService("tok")
    mock_req = AsyncMock(
        return_value={
            "droplet": {
                "id": 2,
                "name": "safe-box",
                "status": "new",
                "region": {"slug": "nyc3"},
                "size_slug": "s-1vcpu-1gb",
                "image": {"slug": "ubuntu-24-04-x64"},
                "networks": {"v4": []},
                "memory": 1024,
                "disk": 25,
                "vcpus": 1,
                "tags": [],
            }
        }
    )
    tricky_pass = "pa'ss$word`123!"
    with patch.object(do_svc, "_request", mock_req):
        await do_svc.create_instance({
            "label": "safe-box",
            "region": "nyc3",
            "type": "s-1vcpu-1gb",
            "image": "ubuntu-24-04-x64",
            "root_pass": tricky_pass,
            "ssh_key_ids": [998877],
            "authorized_keys": ["ssh-ed25519 AAAA..."],
        })

    do_payload = mock_req.call_args[0][2]
    # ssh_keys should receive key IDs, never raw public key strings
    assert do_payload["ssh_keys"] == [998877]
    # Single quote inside password must be shell-escaped, not raw unescaped
    assert "echo 'root:pa'ss" not in do_payload["user_data"]
    assert "printf '%s\\n'" in do_payload["user_data"]
    assert "'\"'\"'" in do_payload["user_data"]


@pytest.mark.asyncio
async def test_digitalocean_uuid_firewalls_and_attach():
    """Verify DO UUID firewalls parse cleanly and attach_firewall hits the DO endpoint."""
    do_svc = DigitalOceanService("tok")
    fw_uuid = "fb6045f1-cf1d-4ca3-bfac-18832663025b"
    mock_list = AsyncMock(
        return_value={"firewalls": [{"id": fw_uuid, "name": "web-fw", "status": "succeeded"}], "meta": {"total": 1}}
    )
    with patch.object(do_svc, "_request", mock_list):
        fws = await do_svc.list_firewalls()
    assert len(fws) == 1
    assert isinstance(fws[0], Firewall)
    assert fws[0].id == fw_uuid
    assert mock_list.await_count == 1  # Pagination stops cleanly without extra page 2 call!

    mock_attach = AsyncMock(return_value={})
    with patch.object(do_svc, "_request", mock_attach):
        await do_svc.attach_firewall(fw_uuid, 123456)
    mock_attach.assert_awaited_once_with(
        "POST", f"/firewalls/{fw_uuid}/droplets", {"droplet_ids": [123456]}
    )


def test_provisioning_summary_uses_friendly_labels():
    """Verify review summary displays human-readable region, OS, plan price, firewall & SSH key."""
    data = {
        "hostname": "prod-api",
        "region": "eu-central",
        "regions": {"eu-central": {"id": "eu-central", "label": "Frankfurt, DE", "country": "de"}},
        "image": "linode/ubuntu24.04",
        "images": {"linode/ubuntu24.04": {"id": "linode/ubuntu24.04", "label": "Ubuntu 24.04 LTS"}},
        "plan": "g6-nanode-1",
        "plans": {
            "g6-nanode-1": {
                "id": "g6-nanode-1",
                "label": "Nanode 1GB",
                "memory": 1024,
                "disk": 25600,
                "vcpus": 1,
                "price": {"monthly": 5},
                "class": "nanode",
            }
        },
        "backups_enabled": True,
        "private_ip": False,
        "firewall_id": 77,
        "firewalls": {"77": {"id": 77, "label": "Production Web FW"}},
        "ssh_key_id": 88,
        "ssh_keys": {"88": {"id": 88, "label": "MacBook Pro"}},
        "tags": ["prod", "api"],
    }
    text = _summary(data)
    assert "Frankfurt, DE (eu-central)" in text
    assert "Ubuntu 24.04 LTS" in text
    assert "$5/mo" in text
    assert "Production Web FW" in text
    assert "MacBook Pro" in text


@pytest.mark.asyncio
async def test_provision_double_click_guard():
    """Verify rapid double-tap on provision:confirm does not create duplicate instances."""
    callback = MagicMock()
    callback.from_user.id = 99999
    callback.answer = AsyncMock()
    state = AsyncMock()
    cloud = AsyncMock()
    repo = AsyncMock()

    _IN_FLIGHT_PROVISIONS.add(99999)
    try:
        await provision(callback, state, cloud, repo)
    finally:
        _IN_FLIGHT_PROVISIONS.discard(99999)

    cloud.create_instance.assert_not_awaited()
    callback.answer.assert_awaited_once()


def test_menu_provider_badge_and_quick_switch():
    """Verify welcome message shows active cloud and quick switch appears when both tokens exist."""
    msg = _welcome("Alex", "🌊 DigitalOcean")
    assert "Active cloud: <b>🌊 DigitalOcean</b>" in msg

    assert _switch_button({"linode_token": "a", "do_token": None, "active_provider": "linode"}) is None
    assert _switch_button({"linode_token": "a", "do_token": "b", "active_provider": "linode"}) == (
        "⇄ Switch to 🌊 DigitalOcean",
        "menu:switch:do",
    )
    assert _switch_button({"linode_token": "a", "do_token": "b", "active_provider": "do"}) == (
        "⇄ Switch to 🔷 Linode",
        "menu:switch:linode",
    )


def test_friendly_401_error_points_to_settings():
    """Verify 401 error tells user to check Settings instead of asking an administrator."""
    err = friendly_api_error(401)
    assert "Settings" in err.message
    assert "administrator" not in err.message.lower()
