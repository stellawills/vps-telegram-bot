"""Unit tests for High-Value Features: Cost Estimator, Search/Filter, Password Reset,
Firewalls, Audit Log, Quick Deploy Templates, Hetzner Cloud, and Vultr."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from bot.handlers.common import _switch_button
from bot.handlers.firewalls import _format_firewall
from bot.handlers.history import _format_history
from bot.handlers.servers import _filter_instances
from bot.models import Firewall, Instance, LinodeType
from bot.repositories import SQLiteRepository
from bot.services.base import CloudService
from bot.services.digitalocean import DigitalOceanService
from bot.services.errors import LinodeError
from bot.services.hetzner import HetznerService, _server_to_instance
from bot.services.linode import LinodeService
from bot.services.vultr import VultrService, _inst_to_instance
from bot.utils.cost import compute_monthly_cost


def test_all_four_providers_implement_cloud_service():
    """Verify Linode, DigitalOcean, Hetzner, and Vultr all satisfy CloudService ABC."""
    services = [
        LinodeService("t", "https://api.linode.com/v4"),
        DigitalOceanService("t"),
        HetznerService("t"),
        VultrService("t"),
    ]
    for svc in services:
        assert isinstance(svc, CloudService)
        assert svc.provider_key in {"linode", "do", "hetzner", "vultr"}


def test_monthly_cost_estimator():
    """Verify compute_monthly_cost totals server monthly costs and running counts."""
    instances = [
        Instance(id=1, label="web-1", status="running", region="us-east", type="g6-nanode-1"),
        Instance(id=2, label="api-1", status="running", region="eu-central", type="g6-standard-2"),
        Instance(id=3, label="dev-1", status="offline", region="us-east", type="g6-nanode-1"),
    ]
    plans = [
        LinodeType(id="g6-nanode-1", label="Nanode 1GB", memory=1024, disk=25600, vcpus=1, price={"monthly": 5}),
        LinodeType(id="g6-standard-2", label="Linode 4GB", memory=4096, disk=81920, vcpus=2, price={"monthly": 24}),
    ]
    summary = compute_monthly_cost(instances, plans)
    assert summary.total_monthly == 34.0
    assert summary.instance_count == 3
    assert summary.running_count == 2
    assert summary.priced_count == 3


def test_server_search_and_status_filter():
    """Verify server filtering by status and keyword across label, region, tag, and IP."""
    instances = [
        Instance(id=1, label="prod-web", status="running", region="eu-central", type="t1", ipv4=["192.0.2.10"], tags=["web", "prod"]),
        Instance(id=2, label="staging-db", status="offline", region="us-east", type="t1", ipv4=["198.51.100.5"], tags=["db"]),
    ]
    assert len(_filter_instances(instances, "all", "")) == 2
    assert [i.id for i in _filter_instances(instances, "running", "")] == [1]
    assert [i.id for i in _filter_instances(instances, "offline", "")] == [2]
    assert [i.id for i in _filter_instances(instances, "all", "staging")] == [2]
    assert [i.id for i in _filter_instances(instances, "all", "eu-central")] == [1]
    assert [i.id for i in _filter_instances(instances, "all", "198.51")] == [2]
    assert [i.id for i in _filter_instances(instances, "all", "prod")] == [1]


@pytest.mark.asyncio
async def test_sqlite_audit_logs_and_templates(tmp_path: Path):
    """Verify SQLite persistence for audit logs and deploy templates."""
    repo = SQLiteRepository(tmp_path / "test.sqlite3")
    await repo.initialize()

    # Audit log
    await repo.log_action(1001, "linode", "create_vps", "prod-web", "eu-central · g6-nanode-1")
    await repo.log_action(1001, "hetzner", "firewall_create", "web-fw", "web")
    logs = await repo.get_audit_logs(1001, limit=10)
    assert len(logs) == 2
    assert logs[0]["action"] == "firewall_create"
    assert logs[1]["action"] == "create_vps"
    rendered = _format_history(logs)
    assert "web-fw" in rendered
    assert "prod-web" in rendered

    # Deploy templates (no password stored)
    tpl_id = await repo.save_template(
        telegram_id=1001,
        name="EU Ubuntu Box",
        provider="hetzner",
        region="fsn1",
        image="ubuntu-24.04",
        plan="cx22",
        backups_enabled=True,
        private_ip=False,
        firewall_id=55,
        ssh_key_id=77,
        tags=["prod", "eu"],
    )
    templates = await repo.list_templates(1001, provider="hetzner")
    assert len(templates) == 1
    assert templates[0]["name"] == "EU Ubuntu Box"
    assert templates[0]["tags"] == ["prod", "eu"]
    assert "password" not in templates[0]

    fetched = await repo.get_template(1001, tpl_id)
    assert fetched is not None
    assert fetched["plan"] == "cx22"

    await repo.delete_template(1001, tpl_id)
    assert await repo.list_templates(1001, provider="hetzner") == []


@pytest.mark.asyncio
async def test_reset_root_password_across_providers():
    """Verify root password reset behavior across Linode, DO, Hetzner, and Vultr."""
    linode = LinodeService("t", "https://api.linode.com/v4")
    mock_l = AsyncMock(return_value={})
    with patch.object(linode, "_request", mock_l):
        msg = await linode.reset_root_password(123, "NewStrongPass123!")
    mock_l.assert_awaited_once_with("POST", "/linode/instances/123/password", {"root_pass": "NewStrongPass123!"})
    assert "updated" in msg.lower()

    do_svc = DigitalOceanService("t")
    mock_do = AsyncMock(return_value={"action": {"id": 1}})
    with patch.object(do_svc, "_request", mock_do):
        msg = await do_svc.reset_root_password(456)
    mock_do.assert_awaited_once_with("POST", "/droplets/456/actions", {"type": "password_reset"})
    assert "email" in msg.lower()

    hetzner = HetznerService("t")
    mock_hz = AsyncMock(return_value={"root_password": "GeneratedPass999!"})
    with patch.object(hetzner, "_request", mock_hz):
        msg = await hetzner.reset_root_password(789)
    assert "GeneratedPass999!" in msg
    assert "<tg-spoiler>" in msg

    vultr = VultrService("t")
    with pytest.raises(LinodeError, match="does not support"):
        await vultr.reset_root_password("uuid-1")


@pytest.mark.asyncio
async def test_hetzner_adapter_mapping_and_firewalls():
    """Verify Hetzner server parsing, disk/memory units, and firewall preset creation."""
    server_json = {
        "id": 4242,
        "name": "hz-node",
        "status": "running",
        "public_net": {"ipv4": {"ip": "203.0.113.42"}, "ipv6": {"ip": "2001:db8::1/64"}},
        "server_type": {"name": "cx22", "cores": 2, "memory": 4.0, "disk": 40},
        "datacenter": {"location": {"name": "fsn1"}},
        "image": {"name": "ubuntu-24.04"},
        "labels": {"env": "prod"},
    }
    inst = _server_to_instance(server_json)
    assert inst.id == 4242
    assert inst.specs["memory"] == 4096
    assert inst.specs["disk"] == 40 * 1024
    assert inst.ipv4 == ["203.0.113.42"]

    hz = HetznerService("t")
    mock_req = AsyncMock(
        return_value={
            "firewall": {
                "id": 99,
                "name": "web-fw",
                "rules": [
                    {"direction": "in", "protocol": "tcp", "port": "22", "description": "SSH"},
                    {"direction": "in", "protocol": "tcp", "port": "80", "description": "HTTP"},
                    {"direction": "in", "protocol": "tcp", "port": "443", "description": "HTTPS"},
                ],
                "applied_to": [],
            }
        }
    )
    with patch.object(hz, "_request", mock_req):
        fw = await hz.create_firewall("web-fw", "web")
    assert isinstance(fw, Firewall)
    assert len(fw.inbound) == 3
    text = _format_firewall(fw)
    assert "web-fw" in text
    assert "443" in text


@pytest.mark.asyncio
async def test_vultr_adapter_mapping_and_firewalls():
    """Verify Vultr UUID instance parsing and firewall operations."""
    vultr_json = {
        "id": "cb676a46-66fd-4dfb-b839-443f2e6c0b60",
        "label": "vultr-edge",
        "status": "active",
        "power_status": "running",
        "region": "ewr",
        "plan": "vc2-1c-1gb",
        "os": "Ubuntu 24.04 LTS x64",
        "main_ip": "198.51.100.77",
        "ram": 1024,
        "disk": 25,
        "vcpu_count": 1,
        "tags": ["edge"],
    }
    inst = _inst_to_instance(vultr_json)
    assert inst.id == "cb676a46-66fd-4dfb-b839-443f2e6c0b60"
    assert inst.status == "running"
    assert inst.specs["disk"] == 25 * 1024

    vultr = VultrService("t")
    mock_req = AsyncMock(return_value={})
    with patch.object(vultr, "_request", mock_req):
        await vultr.attach_firewall("fw-uuid", inst.id)
    mock_req.assert_awaited_once_with(
        "PATCH", f"/instances/{inst.id}", {"firewall_group_id": "fw-uuid"}
    )


def test_menu_switch_cycles_multiple_providers():
    """Verify quick-switch cycles cleanly across 3+ configured providers."""
    fsm = {"linode_token": "a", "do_token": "b", "hetzner_token": "c", "active_provider": "do"}
    assert _switch_button(fsm) == ("⇄ Switch to 🔴 Hetzner", "menu:switch:hetzner")
    fsm["active_provider"] = "hetzner"
    assert _switch_button(fsm) == ("⇄ Switch to 🔷 Linode", "menu:switch:linode")


def test_friendly_api_error_surfaces_400_reason_but_keeps_401_safe():
    """Verify 400/422 validation reasons are surfaced while 401/403/404 stay sanitized."""
    from bot.services.errors import friendly_api_error

    err400 = friendly_api_error(400, "Instance must be powered off to reset password.")
    assert "powered off" in err400.message

    err401 = friendly_api_error(401, "secret backend details")
    assert "secret" not in err401.message


@pytest.mark.asyncio
async def test_hetzner_list_types_filters_out_arm():
    """Verify Hetzner list_types excludes ARM plans so they match x86 images."""
    hz = HetznerService("t")
    mock_data = [
        {"name": "cx22", "cores": 2, "memory": 4, "disk": 40, "architecture": "x86", "deprecated": False, "prices": []},
        {"name": "cax11", "cores": 2, "memory": 4, "disk": 40, "architecture": "arm", "deprecated": False, "prices": []},
    ]
    with patch.object(hz, "_paginated", AsyncMock(return_value=mock_data)):
        types = await hz.list_types()
    assert [t.id for t in types] == ["cx22"]


@pytest.mark.asyncio
async def test_update_outer_middlewares_unwrap_callback_query():
    """Verify AccessMiddleware and ThrottlingMiddleware unwrap aiogram Update objects cleanly."""
    from unittest.mock import MagicMock

    from aiogram.types import CallbackQuery, Update, User

    from bot.middlewares.auth import AccessMiddleware
    from bot.middlewares.throttling import ThrottlingMiddleware

    cb = MagicMock(spec=CallbackQuery)
    cb.answer = AsyncMock()
    upd = MagicMock(spec=Update)
    upd.callback_query = cb
    upd.message = None
    user = User(id=777, is_bot=False, first_name="Guest")

    # AccessMiddleware rejects unauthorized Update without crashing on Update.answer
    repo = AsyncMock()
    auth = AccessMiddleware({999}, repo)
    handler = AsyncMock()
    res = await auth(handler, upd, {"event_from_user": user})
    assert res is None
    handler.assert_not_awaited()
    cb.answer.assert_awaited_once_with("This bot is private.", show_alert=True)

    # ThrottlingMiddleware answers Update.callback_query when burst exceeded
    cb.answer.reset_mock()
    throttle = ThrottlingMiddleware(rate_limit_per_second=1.0, burst_limit=1)
    assert await throttle(handler, upd, {"event_from_user": user}) is not None or handler.await_count == 1
    res2 = await throttle(handler, upd, {"event_from_user": user})
    assert res2 is None
    cb.answer.assert_awaited_once_with("⏳ Please slow down! Too many requests.", show_alert=False)


def test_rfc1918_public_ip_selection():
    """Verify first_public_ip skips 10.x / 172.16.x / 192.168.x private IPs."""
    from bot.utils.text import country_display, first_public_ip

    assert first_public_ip(["10.0.0.5", "172.16.1.2", "203.0.113.99"]) == "203.0.113.99"
    assert first_public_ip([]) == "Pending"
    assert country_display("fi") == "🇫🇮 Finland"
