"""Async, validated boundary around the Vultr REST API v2.

Maps Vultr instances, regions, OS images, plans, firewalls, snapshots, and SSH keys
to the shared CloudService models so all bot handlers work seamlessly.
"""

import asyncio
import base64
import shlex
import time
from typing import Any

import aiohttp
import structlog

from bot.models import (
    AccountInfo,
    Firewall,
    Image,
    Instance,
    LinodeType,
    Region,
    ServerStats,
    Snapshot,
    SSHKey,
    TransferInfo,
)
from bot.services.base import CloudService
from bot.services.errors import LinodeError

LOGGER = structlog.get_logger(__name__)


def _vultr_status(inst: dict[str, Any]) -> str:
    power = str(inst.get("power_status", "")).lower()
    status = str(inst.get("status", "")).lower()
    if status == "pending":
        return "provisioning"
    if power == "running":
        return "running"
    if power == "stopped":
        return "offline"
    return status or "offline"


def _inst_to_instance(i: dict[str, Any]) -> Instance:
    ipv4 = [i["main_ip"]] if i.get("main_ip") and i["main_ip"] != "0.0.0.0" else []
    if i.get("internal_ip"):
        ipv4.append(i["internal_ip"])
    ipv6 = i.get("v6_main_ip") or None
    return Instance(
        id=str(i["id"]),
        label=i.get("label") or i.get("hostname") or str(i["id"]),
        status=_vultr_status(i),
        region=i.get("region", ""),
        type=i.get("plan", ""),
        image=i.get("os") or str(i.get("os_id", "")),
        ipv4=ipv4,
        ipv6=ipv6,
        specs={
            "memory": int(i.get("ram", 0)),
            "disk": int(i.get("disk", 0)) * 1024,
            "vcpus": int(i.get("vcpu_count", 0)),
        },
        created=i.get("date_created"),
        tags=list(i.get("tags") or []),
    )


def _region_to_region(r: dict[str, Any]) -> Region:
    city = r.get("city", r["id"])
    return Region(
        id=r["id"],
        label=city,
        country=str(r.get("country", "")).lower(),
        status="ok",
        capabilities=list(r.get("options") or []),
    )


def _os_to_image(o: dict[str, Any]) -> Image:
    return Image(
        id=str(o["id"]),
        label=o.get("name", str(o["id"])),
        vendor=o.get("family", ""),
        deprecated=False,
        is_public=True,
    )


def _plan_to_type(p: dict[str, Any]) -> LinodeType:
    return LinodeType(
        id=p["id"],
        label=p["id"],
        memory=int(p.get("ram", 0)),
        disk=int(p.get("disk", 0)) * 1024,
        vcpus=int(p.get("vcpu_count", 0)),
        price={"monthly": float(p.get("monthly_cost", 0.0))},
        **{"class": "standard"},
    )


class VultrService(CloudService):
    """Vultr v2 REST API adapter."""

    BASE_URL = "https://api.vultr.com/v2"
    provider_key = "vultr"
    provider_name = "Vultr"
    provider_badge = "🟣 Vultr"
    supports_custom_password_reset = False
    CATALOGUE_TTL_SECONDS = 600.0

    def __init__(self, token: str) -> None:
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        self._timeout = aiohttp.ClientTimeout(total=None, connect=5.0, sock_read=8.0)
        self._session: aiohttp.ClientSession | None = None
        self._catalogue_cache: dict[str, tuple[float, list[Any]]] = {}

    def _cache_get(self, key: str) -> list[Any] | None:
        cache = getattr(self, "_catalogue_cache", None)
        if cache is None:
            return None
        entry = cache.get(key)
        if entry and (time.monotonic() - entry[0]) < self.CATALOGUE_TTL_SECONDS:
            return entry[1]
        return None

    def _cache_set(self, key: str, value: list[Any]) -> None:
        if not hasattr(self, "_catalogue_cache"):
            self._catalogue_cache = {}
        self._catalogue_cache[key] = (time.monotonic(), value)

    async def start(self) -> None:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=self._headers, timeout=self._timeout)

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def validate_token(self) -> bool:
        try:
            await self._request("GET", "/account")
            return True
        except (LinodeError, Exception):
            return False

    # ── Compute ───────────────────────────────────────────────────────────────

    async def list_instances(self) -> list[Instance]:
        payload = await self._request("GET", "/instances", params={"per_page": 100})
        return [_inst_to_instance(i) for i in (payload.get("instances") or [])]

    async def get_instance(self, instance_id: int | str) -> Instance:
        payload = await self._request("GET", f"/instances/{instance_id}")
        return _inst_to_instance(payload["instance"])

    async def create_instance(self, payload: dict[str, Any]) -> Instance:
        os_id = int(payload["image"]) if str(payload.get("image", "")).isdigit() else payload.get("image")
        body: dict[str, Any] = {
            "region": payload.get("region"),
            "plan": payload.get("type"),
            "os_id": os_id,
            "label": payload.get("label", "vultr-vps"),
            "hostname": payload.get("label", "vultr-vps"),
            "backups": "enabled" if payload.get("backups_enabled") else "disabled",
            "tags": payload.get("tags") or [],
        }
        if payload.get("ssh_key_ids"):
            body["sshkey_id"] = [str(k) for k in payload["ssh_key_ids"]]
        if payload.get("root_pass"):
            quoted_cred = shlex.quote(f"root:{payload['root_pass']}")
            script = (
                "#!/bin/bash\n"
                f"printf '%s\\n' {quoted_cred} | chpasswd\n"
                "sed -i 's/^#\\?PasswordAuthentication .*/PasswordAuthentication yes/' /etc/ssh/sshd_config\n"
                "sed -i 's/^#\\?PermitRootLogin .*/PermitRootLogin yes/' /etc/ssh/sshd_config\n"
                "systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null\n"
            )
            body["user_data"] = base64.b64encode(script.encode()).decode()
        result = await self._request("POST", "/instances", body)
        return _inst_to_instance(result["instance"])

    async def delete_instance(self, instance_id: int | str) -> None:
        await self._request("DELETE", f"/instances/{instance_id}")

    async def reboot_instance(self, instance_id: int | str) -> None:
        await self._request("POST", f"/instances/{instance_id}/reboot")

    async def power_on_instance(self, instance_id: int | str) -> None:
        await self._request("POST", f"/instances/{instance_id}/start")

    async def power_off_instance(self, instance_id: int | str) -> None:
        await self._request("POST", f"/instances/{instance_id}/halt")

    async def rebuild_instance(self, instance_id: int | str, image: str, root_pass: str) -> None:
        body: dict[str, Any] = {}
        if str(image).isdigit():
            body["os_id"] = int(image)
        await self._request("POST", f"/instances/{instance_id}/reinstall", body)

    async def rename_instance(self, instance_id: int | str, label: str) -> Instance:
        payload = await self._request("PATCH", f"/instances/{instance_id}", {"label": label})
        return _inst_to_instance(payload["instance"])

    async def resize_instance(self, instance_id: int | str, type_id: str) -> None:
        await self._request("PATCH", f"/instances/{instance_id}", {"plan": type_id})

    async def reset_root_password(self, instance_id: int | str, root_pass: str | None = None) -> str:
        raise LinodeError(
            "Vultr does not support resetting root passwords via API. Use Rebuild or the Vultr web console."
        )

    async def get_instance_stats(self, instance_id: int | str) -> ServerStats:
        try:
            inst = await self.get_instance(instance_id)
            specs = inst.specs
            vcpus = specs.get("vcpus", 1)
            mem_mb = specs.get("memory", 1024)
            disk_gb = round(specs.get("disk", 25600) / 1024)
            return ServerStats(
                has_metrics=False,
                note=(
                    f"Instance Specs: {vcpus} vCPU, {mem_mb} MB RAM, {disk_gb} GB SSD.\n"
                    "Vultr's API exposes daily bandwidth totals rather than live CPU telemetry."
                ),
            )
        except Exception as exc:
            return ServerStats(has_metrics=False, note=f"Unable to load stats: {exc}")

    async def list_snapshots(self, instance_id: int | str) -> list[Snapshot]:
        try:
            payload = await self._request("GET", "/snapshots", params={"per_page": 100})
            return [
                Snapshot(
                    id=str(s["id"]),
                    label=s.get("description") or str(s["id"]),
                    status=s.get("status", "complete"),
                    created=str(s.get("date_created", "")),
                    size_gb=round(float(s.get("size", 0)) / (1024**3), 2),
                )
                for s in (payload.get("snapshots") or [])
            ]
        except LinodeError:
            return []

    async def create_snapshot(self, instance_id: int | str, label: str) -> Snapshot:
        payload = await self._request(
            "POST",
            "/snapshots",
            {"instance_id": str(instance_id), "description": label},
        )
        s = payload.get("snapshot", payload)
        return Snapshot(
            id=str(s.get("id", "")),
            label=s.get("description") or label,
            status=s.get("status", "pending"),
            created=str(s.get("date_created", "")),
        )

    async def restore_snapshot(self, instance_id: int | str, snapshot_id: int | str) -> None:
        await self._request(
            "POST",
            f"/instances/{instance_id}/restore",
            {"snapshot_id": str(snapshot_id)},
        )

    # ── Catalogue & Networking ────────────────────────────────────────────────

    async def list_regions(self) -> list[Region]:
        cached = self._cache_get("regions")
        if cached is not None:
            return cached
        payload = await self._request("GET", "/regions", params={"per_page": 100})
        regions = [_region_to_region(r) for r in (payload.get("regions") or [])]
        self._cache_set("regions", regions)
        return regions

    async def list_images(self) -> list[Image]:
        cached = self._cache_get("images")
        if cached is not None:
            return cached
        payload = await self._request("GET", "/os", params={"per_page": 100})
        images = [
            _os_to_image(o)
            for o in (payload.get("os") or [])
            if str(o.get("family", "")).lower() not in {"snapshot", "iso", "backup", "application"}
        ]
        self._cache_set("images", images)
        return images

    async def list_types(self) -> list[LinodeType]:
        cached = self._cache_get("types")
        if cached is not None:
            return cached
        payload = await self._request("GET", "/plans", params={"type": "vc2", "per_page": 100})
        types = [_plan_to_type(p) for p in (payload.get("plans") or [])]
        self._cache_set("types", types)
        return types

    async def list_firewalls(self) -> list[Firewall]:
        try:
            payload = await self._request("GET", "/firewalls", params={"per_page": 100})
            return [
                Firewall(
                    id=str(f["id"]),
                    label=f.get("description") or str(f["id"]),
                    status="enabled",
                    attached_ids=[],
                )
                for f in (payload.get("firewall_groups") or [])
            ]
        except LinodeError:
            return []

    async def get_firewall(self, firewall_id: int | str) -> Firewall:
        fg_payload = await self._request("GET", f"/firewalls/{firewall_id}")
        fg = fg_payload.get("firewall_group", fg_payload)
        rules_payload = await self._request("GET", f"/firewalls/{firewall_id}/rules", params={"per_page": 100})
        inbound = [
            {
                "protocol": str(r.get("protocol", "tcp")).upper(),
                "ports": str(r.get("port", "")),
                "action": "ACCEPT",
                "label": r.get("notes") or "",
            }
            for r in (rules_payload.get("firewall_rules") or [])
        ]
        return Firewall(
            id=str(fg["id"]),
            label=fg.get("description") or str(fg["id"]),
            status="enabled",
            inbound_policy="DROP",
            outbound_policy="ACCEPT",
            inbound=inbound,
            outbound=[],
            attached_ids=[],
        )

    async def create_firewall(self, label: str, preset: str) -> Firewall:
        payload = await self._request("POST", "/firewalls", {"description": label})
        fg = payload.get("firewall_group", payload)
        fg_id = str(fg["id"])
        ports: list[str] = []
        if preset in {"ssh", "web"}:
            ports.append("22")
        if preset == "web":
            ports.extend(["80", "443"])
        for port in ports:
            await self._request(
                "POST",
                f"/firewalls/{fg_id}/rules",
                {"ip_type": "v4", "protocol": "tcp", "subnet": "0.0.0.0", "subnet_size": 0, "port": port},
            )
        return await self.get_firewall(fg_id)

    async def attach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "PATCH",
            f"/instances/{instance_id}",
            {"firewall_group_id": str(firewall_id)},
        )

    async def detach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "PATCH",
            f"/instances/{instance_id}",
            {"firewall_group_id": ""},
        )

    async def delete_firewall(self, firewall_id: int | str) -> None:
        await self._request("DELETE", f"/firewalls/{firewall_id}")

    async def list_ssh_keys(self) -> list[SSHKey]:
        try:
            payload = await self._request("GET", "/ssh-keys", params={"per_page": 100})
            return [
                SSHKey(id=str(k["id"]), label=k.get("name", str(k["id"])), ssh_key=k.get("ssh_key", ""))
                for k in (payload.get("ssh_keys") or [])
            ]
        except LinodeError:
            return []

    async def add_ssh_key(self, label: str, ssh_key: str) -> SSHKey:
        payload = await self._request("POST", "/ssh-keys", {"name": label, "ssh_key": ssh_key})
        k = payload.get("ssh_key", payload)
        return SSHKey(id=str(k["id"]), label=k.get("name", label), ssh_key=k.get("ssh_key", ssh_key))

    async def delete_ssh_key(self, key_id: int | str) -> None:
        await self._request("DELETE", f"/ssh-keys/{key_id}")

    # ── Account ───────────────────────────────────────────────────────────────

    async def get_account(self) -> AccountInfo:
        payload = await self._request("GET", "/account")
        acc = payload.get("account", payload)
        return AccountInfo(
            email=acc.get("email", ""),
            company=acc.get("name", ""),
            balance=float(acc.get("balance", 0.0)),
            balance_uninvoiced=float(acc.get("pending_charges", 0.0)),
        )

    async def get_transfer(self) -> TransferInfo:
        return TransferInfo(quota=0, used=0, bytes_in=0, bytes_out=0)

    # ── Internals ─────────────────────────────────────────────────────────────

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self.start()
        assert self._session is not None
        endpoint = f"{self.BASE_URL}{path}"
        for attempt in range(3):
            started = time.perf_counter()
            try:
                async with self._session.request(method, endpoint, json=body, params=params) as response:
                    elapsed_ms = round((time.perf_counter() - started) * 1000)
                    payload: dict[str, Any] = {}
                    if response.content_length != 0:
                        payload = await response.json(content_type=None)
                    if 200 <= response.status < 300:
                        LOGGER.info("vultr_api_call", endpoint=path, method=method, success=True, response_ms=elapsed_ms)
                        return payload
                    LOGGER.warning("vultr_api_call", endpoint=path, method=method, success=False, status=response.status)
                    if response.status == 401:
                        raise LinodeError("Vultr rejected your API token. Please check it in Settings.")
                    if response.status == 404:
                        raise LinodeError("That resource was not found on Vultr.")
                    if response.status in {429, 500, 502, 503, 504} and attempt < 2:
                        await asyncio.sleep(1)
                        continue
                    msg = payload.get("error") or f"HTTP {response.status}"
                    raise LinodeError(f"Vultr API error: {msg}")
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < 2:
                    await asyncio.sleep(1)
                    continue
                LOGGER.error("vultr_connection_failure", endpoint=path, error=type(exc).__name__)
                raise LinodeError("Could not reach Vultr. Please try again shortly.") from exc
        raise LinodeError("Vultr could not complete that request. Please try again.")
