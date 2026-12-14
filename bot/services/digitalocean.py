"""Async, validated boundary around the DigitalOcean v2 REST API.

Maps DigitalOcean Droplet/Size/Region/Account concepts to the same shared
models used by LinodeService so all existing handlers work unchanged.
"""

import asyncio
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

# Map DO region slugs to ISO country codes
_DO_REGION_COUNTRIES: dict[str, str] = {
    "nyc1": "us", "nyc2": "us", "nyc3": "us",
    "sfo1": "us", "sfo2": "us", "sfo3": "us",
    "ams2": "nl", "ams3": "nl",
    "sgp1": "sg",
    "lon1": "gb",
    "fra1": "de",
    "tor1": "ca",
    "blr1": "in",
    "syd1": "au",
}

# Map DO Droplet status to Linode-style status strings
_DO_STATUS_MAP: dict[str, str] = {
    "active": "running",
    "off": "offline",
    "archive": "offline",
    "new": "provisioning",
}


def _droplet_to_instance(d: dict[str, Any]) -> Instance:
    ipv4 = [
        net["ip_address"]
        for net in d.get("networks", {}).get("v4", [])
    ]
    return Instance(
        id=d["id"],
        label=d.get("name", ""),
        status=_DO_STATUS_MAP.get(d.get("status", ""), d.get("status", "")),
        region=d.get("region", {}).get("slug", "") if isinstance(d.get("region"), dict) else d.get("region", ""),
        type=d.get("size_slug", ""),
        image=(
            d["image"].get("slug") or d["image"].get("name", "")
            if isinstance(d.get("image"), dict) else None
        ),
        ipv4=ipv4,
        ipv6=None,
        specs={
            "memory": d.get("memory", 0),
            # DigitalOcean reports disk in GB while Linode/Instance specs use MB
            "disk": int(d.get("disk", 0)) * 1024,
            "vcpus": d.get("vcpus", 0),
        },
        created=None,
        tags=d.get("tags", []),
    )


def _size_to_type(s: dict[str, Any]) -> LinodeType:
    return LinodeType(
        id=s["slug"],
        label=s.get("description") or s["slug"],
        memory=s.get("memory", 0),
        disk=s.get("disk", 0),
        vcpus=s.get("vcpus", 0),
        price={"monthly": float(s.get("price_monthly", 0))},
        **{"class": "standard"},
    )


def _region_to_region(r: dict[str, Any]) -> Region:
    slug = r["slug"]
    return Region(
        id=slug,
        label=r.get("name", slug),
        country=_DO_REGION_COUNTRIES.get(slug, ""),
        status="ok" if r.get("available", True) else "degraded",
        capabilities=r.get("features", []),
    )


def _image_to_image(i: dict[str, Any]) -> Image:
    return Image(
        id=str(i["id"]),
        label=i.get("name", str(i["id"])),
        vendor=i.get("distribution", ""),
        deprecated=False,
        is_public=i.get("public", True),
    )


class DigitalOceanService(CloudService):
    """DigitalOcean v2 REST API adapter producing the same model objects as LinodeService."""

    BASE_URL = "https://api.digitalocean.com/v2"
    provider_key = "do"
    provider_name = "DigitalOcean"
    provider_badge = "🌊 DigitalOcean"
    supports_custom_password_reset = False
    CATALOGUE_TTL_SECONDS = 600.0

    def __init__(self, token: str) -> None:
        self._token = token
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

    # ── Token validation ──────────────────────────────────────────────────────

    async def validate_token(self) -> bool:
        try:
            await self._request("GET", "/account")
            return True
        except (LinodeError, Exception):
            return False

    # ── Compute ───────────────────────────────────────────────────────────────

    async def list_instances(self) -> list[Instance]:
        data = await self._paginated("/droplets")
        return [_droplet_to_instance(d) for d in data]

    async def get_instance(self, instance_id: int) -> Instance:
        payload = await self._request("GET", f"/droplets/{instance_id}")
        return _droplet_to_instance(payload["droplet"])

    async def create_instance(self, payload: dict[str, Any]) -> Instance:
        # Map Linode-style payload keys to DO keys
        image_val = payload.get("image")
        if isinstance(image_val, str) and image_val.isdigit():
            image_val = int(image_val)

        do_payload: dict[str, Any] = {
            "name": payload.get("label", "droplet"),
            "region": payload.get("region"),
            "size": payload.get("type"),
            "image": image_val,
            "backups": payload.get("backups_enabled", False),
            "ipv6": False,
            "tags": payload.get("tags", []),
        }
        if payload.get("root_pass"):
            root_pass = payload["root_pass"]
            quoted_cred = shlex.quote(f"root:{root_pass}")
            do_payload["user_data"] = (
                "#!/bin/bash\n"
                f"printf '%s\\n' {quoted_cred} | chpasswd\n"
                "sed -i 's/^#\\?PasswordAuthentication .*/PasswordAuthentication yes/' /etc/ssh/sshd_config\n"
                "sed -i 's/^#\\?PermitRootLogin .*/PermitRootLogin yes/' /etc/ssh/sshd_config\n"
                "if [ -d /etc/ssh/sshd_config.d ]; then\n"
                "    printf 'PasswordAuthentication yes\\nPermitRootLogin yes\\n' > /etc/ssh/sshd_config.d/60-password-auth.conf\n"
                "fi\n"
                "systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null || service ssh restart 2>/dev/null || service sshd restart 2>/dev/null\n"
            )
        # DO expects SSH key IDs or fingerprints, not raw public key strings
        if payload.get("ssh_key_ids"):
            do_payload["ssh_keys"] = payload["ssh_key_ids"]
        elif payload.get("authorized_keys"):
            # Only pass through if entries are IDs or fingerprints (not raw ssh-... strings)
            safe_keys = [
                k for k in payload["authorized_keys"]
                if not (isinstance(k, str) and k.startswith(("ssh-", "ecdsa-")))
            ]
            if safe_keys:
                do_payload["ssh_keys"] = safe_keys
        result = await self._request("POST", "/droplets", do_payload)
        return _droplet_to_instance(result["droplet"])

    async def delete_instance(self, instance_id: int) -> None:
        await self._request("DELETE", f"/droplets/{instance_id}")

    async def reboot_instance(self, instance_id: int) -> None:
        await self._request("POST", f"/droplets/{instance_id}/actions", {"type": "reboot"})

    async def power_on_instance(self, instance_id: int) -> None:
        await self._request("POST", f"/droplets/{instance_id}/actions", {"type": "power_on"})

    async def power_off_instance(self, instance_id: int) -> None:
        await self._request("POST", f"/droplets/{instance_id}/actions", {"type": "power_off"})

    async def rebuild_instance(self, instance_id: int, image: str, root_pass: str) -> None:
        img_val: int | str = int(image) if str(image).isdigit() else image
        await self._request("POST", f"/droplets/{instance_id}/actions", {"type": "rebuild", "image": img_val})

    async def rename_instance(self, instance_id: int, label: str) -> Instance:
        await self._request("POST", f"/droplets/{instance_id}/actions", {"type": "rename", "name": label})
        return await self.get_instance(instance_id)

    async def resize_instance(self, instance_id: int | str, type_id: str) -> None:
        await self._request(
            "POST",
            f"/droplets/{instance_id}/actions",
            {"type": "resize", "size": type_id, "disk": False},
        )

    async def reset_root_password(self, instance_id: int | str, root_pass: str | None = None) -> str:
        await self._request(
            "POST",
            f"/droplets/{instance_id}/actions",
            {"type": "password_reset"},
        )
        return "DigitalOcean is resetting the root password and will email the new password to your account email."

    async def get_instance_stats(self, instance_id: int) -> ServerStats:
        try:
            droplet = await self.get_instance(instance_id)
            specs = droplet.specs
            vcpus = specs.get("vcpus", 1)
            memory_mb = specs.get("memory", 1024)
            disk_raw = specs.get("disk", 25600)
            disk_gb = round(disk_raw / 1024) if disk_raw >= 1024 else disk_raw
            return ServerStats(
                cpu_percent=0.0,
                disk_io_mbs=0.0,
                net_in_mbit=0.0,
                net_out_mbit=0.0,
                has_metrics=False,
                note=(
                    f"Droplet Specs: {vcpus} vCPU, {memory_mb} MB RAM, {disk_gb} GB SSD.\n"
                    "Live timeseries graphs on DigitalOcean require the DigitalOcean agent (do-agent) to be installed."
                ),
            )
        except Exception as exc:
            return ServerStats(has_metrics=False, note=f"Unable to load stats: {exc}")

    async def list_snapshots(self, instance_id: int) -> list[Snapshot]:
        try:
            payload = await self._request("GET", f"/droplets/{instance_id}/snapshots")
            snapshots_data = payload.get("snapshots", [])
            return [
                Snapshot(
                    id=str(s["id"]),
                    label=s.get("name") or str(s["id"]),
                    status="successful",
                    created=str(s.get("created_at", "")),
                    size_gb=float(s.get("size_gigabytes", 0.0)),
                )
                for s in snapshots_data
            ]
        except LinodeError:
            return []

    async def create_snapshot(self, instance_id: int, label: str) -> Snapshot:
        payload = await self._request(
            "POST",
            f"/droplets/{instance_id}/actions",
            {"type": "snapshot", "name": label},
        )
        action = payload.get("action", {})
        return Snapshot(
            id=str(action.get("id", "")),
            label=label,
            status=action.get("status", "in-progress"),
        )

    async def restore_snapshot(self, instance_id: int, snapshot_id: int | str) -> None:
        img_val: int | str = int(snapshot_id) if str(snapshot_id).isdigit() else snapshot_id
        await self._request(
            "POST",
            f"/droplets/{instance_id}/actions",
            {"type": "restore", "image": img_val},
        )

    async def add_ssh_key(self, label: str, ssh_key: str) -> SSHKey:
        payload = await self._request(
            "POST",
            "/account/keys",
            {"name": label, "public_key": ssh_key},
        )
        k = payload.get("ssh_key", payload)
        return SSHKey(id=k["id"], label=k.get("name", label), ssh_key=k.get("public_key", ssh_key))

    async def delete_ssh_key(self, key_id: int | str) -> None:
        await self._request("DELETE", f"/account/keys/{key_id}")

    # ── Catalogue ─────────────────────────────────────────────────────────────

    async def list_regions(self) -> list[Region]:
        cached = self._cache_get("regions")
        if cached is not None:
            return cached
        payload = await self._request("GET", "/regions")
        regions = [_region_to_region(r) for r in payload.get("regions", [])]
        self._cache_set("regions", regions)
        return regions

    async def list_images(self) -> list[Image]:
        cached = self._cache_get("images")
        if cached is not None:
            return cached
        data = await self._paginated("/images", params={"type": "distribution"})
        images = [_image_to_image(i) for i in data if i.get("public", True)]
        self._cache_set("images", images)
        return images

    async def list_types(self) -> list[LinodeType]:
        cached = self._cache_get("types")
        if cached is not None:
            return cached
        data = await self._paginated("/sizes")
        types = [_size_to_type(s) for s in data if s.get("available", True)]
        self._cache_set("types", types)
        return types

    @staticmethod
    def _parse_firewall(f: dict[str, Any]) -> Firewall:
        inbound = [
            {
                "protocol": str(r.get("protocol", "tcp")).upper(),
                "ports": str(r.get("ports", "")),
                "action": "ACCEPT",
            }
            for r in (f.get("inbound_rules") or [])
        ]
        outbound = [
            {
                "protocol": str(r.get("protocol", "tcp")).upper(),
                "ports": str(r.get("ports", "")),
                "action": "ACCEPT",
            }
            for r in (f.get("outbound_rules") or [])
        ]
        return Firewall(
            id=str(f["id"]),
            label=f.get("name", str(f["id"])),
            status=f.get("status", ""),
            inbound_policy="DROP",
            outbound_policy="ACCEPT",
            inbound=inbound,
            outbound=outbound,
            attached_ids=list(f.get("droplet_ids") or []),
        )

    async def list_firewalls(self) -> list[Firewall]:
        """DO calls these 'firewalls' too. Return them with the same model."""
        try:
            data = await self._paginated("/firewalls")
            return [self._parse_firewall(f) for f in data]
        except LinodeError:
            return []

    async def get_firewall(self, firewall_id: int | str) -> Firewall:
        payload = await self._request("GET", f"/firewalls/{firewall_id}")
        return self._parse_firewall(payload.get("firewall", payload))

    async def create_firewall(self, label: str, preset: str) -> Firewall:
        all_sources = {"addresses": ["0.0.0.0/0", "::/0"]}
        inbound: list[dict[str, Any]] = []
        if preset in {"ssh", "web"}:
            inbound.append({"protocol": "tcp", "ports": "22", "sources": all_sources})
        if preset == "web":
            inbound.append({"protocol": "tcp", "ports": "80", "sources": all_sources})
            inbound.append({"protocol": "tcp", "ports": "443", "sources": all_sources})
        outbound = [
            {"protocol": "tcp", "ports": "0", "destinations": all_sources},
            {"protocol": "udp", "ports": "0", "destinations": all_sources},
            {"protocol": "icmp", "ports": "0", "destinations": all_sources},
        ]
        payload = await self._request(
            "POST",
            "/firewalls",
            {"name": label, "inbound_rules": inbound, "outbound_rules": outbound},
        )
        return self._parse_firewall(payload.get("firewall", payload))

    async def attach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "POST",
            f"/firewalls/{firewall_id}/droplets",
            {"droplet_ids": [int(instance_id)]},
        )

    async def detach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "DELETE",
            f"/firewalls/{firewall_id}/droplets",
            {"droplet_ids": [int(instance_id)]},
        )

    async def delete_firewall(self, firewall_id: int | str) -> None:
        await self._request("DELETE", f"/firewalls/{firewall_id}")

    async def list_ssh_keys(self) -> list[SSHKey]:
        try:
            data = await self._paginated("/account/keys")
            return [
                SSHKey(id=k["id"], label=k.get("name", str(k["id"])), ssh_key=k.get("public_key", ""))
                for k in data
            ]
        except LinodeError:
            return []

    # ── Account ───────────────────────────────────────────────────────────────

    async def get_account(self) -> AccountInfo:
        payload = await self._request("GET", "/account")
        acc = payload.get("account", {})
        # DO balance endpoint
        balance_data: dict[str, Any] = {}
        try:
            balance_data = await self._request("GET", "/customers/my/balance")
        except LinodeError:
            pass
        month_to_date = float(balance_data.get("month_to_date_usage", 0))
        account_balance = float(balance_data.get("account_balance", 0))
        return AccountInfo(
            email=acc.get("email", ""),
            company=acc.get("company", ""),
            balance=account_balance,
            balance_uninvoiced=month_to_date,
        )

    async def get_transfer(self) -> TransferInfo:
        """DO doesn't expose a transfer quota the same way — return zeros."""
        return TransferInfo(quota=0, used=0, bytes_in=0, bytes_out=0)

    # ── Internals ─────────────────────────────────────────────────────────────

    async def _paginated(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Collect all pages from a DO list endpoint."""
        all_items: list[dict[str, Any]] = []
        page = 1
        while True:
            p = dict(params or {})
            p["per_page"] = 100
            p["page"] = page
            payload = await self._request("GET", path, params=p)
            # DO wraps lists in a key named after the resource
            data: list[dict[str, Any]] = []
            for v in payload.values():
                if isinstance(v, list):
                    data = v
                    break
            all_items.extend(data)
            next_link = payload.get("links", {}).get("pages", {}).get("next")
            total_items = payload.get("meta", {}).get("total")
            if not data:
                break
            if next_link is None and (total_items is None or len(all_items) >= total_items):
                break
            if total_items is not None and len(all_items) >= total_items:
                break
            page += 1
        return all_items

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
                        LOGGER.info("do_api_call", endpoint=path, method=method, success=True, response_ms=elapsed_ms)
                        return payload
                    LOGGER.warning("do_api_call", endpoint=path, method=method, success=False, status=response.status)
                    if response.status == 401:
                        raise LinodeError("DigitalOcean rejected your API token. Please check it in Settings.")
                    if response.status == 404:
                        raise LinodeError("That resource was not found on DigitalOcean.")
                    if response.status in {429, 500, 502, 503, 504} and attempt < 2:
                        await asyncio.sleep(1)
                        continue
                    msg = payload.get("message") or payload.get("id") or f"HTTP {response.status}"
                    raise LinodeError(f"DigitalOcean API error: {msg}")
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < 2:
                    await asyncio.sleep(1)
                    continue
                LOGGER.error("do_connection_failure", endpoint=path, error=type(exc).__name__)
                raise LinodeError("Could not reach DigitalOcean. Please try again shortly.") from exc
        raise LinodeError("DigitalOcean could not complete that request. Please try again.")
