"""Async, validated boundary around the Hetzner Cloud REST API v1.

Maps Hetzner Cloud servers, locations, server_types, images, firewalls, and SSH keys
to the shared CloudService models so all bot handlers work with full parity.
"""

import asyncio
import shlex
import time
from datetime import UTC, datetime, timedelta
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

_HETZNER_STATUS_MAP: dict[str, str] = {
    "running": "running",
    "initializing": "provisioning",
    "starting": "booting",
    "stopping": "shutting_down",
    "off": "offline",
    "deleting": "offline",
    "migrating": "migrating",
    "rebuilding": "rebuilding",
}


def _server_to_instance(s: dict[str, Any]) -> Instance:
    public_net = s.get("public_net") or {}
    ipv4_info = public_net.get("ipv4") or {}
    ipv6_info = public_net.get("ipv6") or {}
    ipv4 = [ipv4_info["ip"]] if ipv4_info.get("ip") else []
    ipv6 = ipv6_info.get("ip")

    st = s.get("server_type") or {}
    dc = s.get("datacenter") or {}
    loc = dc.get("location") or {}
    img = s.get("image") or {}
    labels = s.get("labels") or {}
    tags = [f"{k}={v}" if v else k for k, v in labels.items()]

    return Instance(
        id=s["id"],
        label=s.get("name", str(s["id"])),
        status=_HETZNER_STATUS_MAP.get(s.get("status", ""), s.get("status", "")),
        region=loc.get("name", ""),
        type=st.get("name", ""),
        image=img.get("name") or img.get("description") or None,
        ipv4=ipv4,
        ipv6=ipv6,
        specs={
            "memory": int(float(st.get("memory", 0)) * 1024),
            "disk": int(st.get("disk", 0)) * 1024,
            "vcpus": int(st.get("cores", 0)),
        },
        created=s.get("created"),
        tags=tags,
    )


def _location_to_region(loc: dict[str, Any]) -> Region:
    city = loc.get("city", "")
    country = str(loc.get("country", "")).lower()
    desc = loc.get("description") or city or loc["name"]
    return Region(
        id=loc["name"],
        label=desc,
        country=country,
        status="ok",
        capabilities=[],
    )


def _image_to_image(img: dict[str, Any]) -> Image:
    return Image(
        id=str(img.get("name") or img["id"]),
        label=img.get("description") or img.get("name") or str(img["id"]),
        vendor=img.get("os_flavor", ""),
        deprecated=bool(img.get("deprecated")),
        is_public=True,
    )


def _server_type_to_type(st: dict[str, Any]) -> LinodeType:
    monthly = 0.0
    prices = st.get("prices") or []
    if prices:
        try:
            monthly = round(float(prices[0].get("price_monthly", {}).get("gross", 0.0)), 2)
        except (TypeError, ValueError):
            monthly = 0.0
    return LinodeType(
        id=st["name"],
        label=st.get("description") or st["name"],
        memory=int(float(st.get("memory", 0)) * 1024),
        disk=int(st.get("disk", 0)) * 1024,
        vcpus=int(st.get("cores", 0)),
        price={"monthly": monthly},
        **{"class": "standard"},
    )


def _parse_firewall(fw: dict[str, Any]) -> Firewall:
    inbound: list[dict[str, Any]] = []
    outbound: list[dict[str, Any]] = []
    for r in fw.get("rules") or []:
        entry = {
            "protocol": str(r.get("protocol", "tcp")).upper(),
            "ports": str(r.get("port") or "any"),
            "action": "ACCEPT",
            "label": r.get("description") or "",
        }
        if r.get("direction") == "out":
            outbound.append(entry)
        else:
            inbound.append(entry)
    attached: list[int | str] = []
    for target in fw.get("applied_to") or []:
        if target.get("type") == "server" and isinstance(target.get("server"), dict):
            attached.append(target["server"]["id"])
    return Firewall(
        id=fw["id"],
        label=fw.get("name", str(fw["id"])),
        status="enabled",
        inbound_policy="DROP",
        outbound_policy="ACCEPT",
        inbound=inbound,
        outbound=outbound,
        attached_ids=attached,
    )


class HetznerService(CloudService):
    """Hetzner Cloud v1 REST API adapter."""

    BASE_URL = "https://api.hetzner.cloud/v1"
    provider_key = "hetzner"
    provider_name = "Hetzner Cloud"
    provider_badge = "🔴 Hetzner"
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
            await self._request("GET", "/locations")
            return True
        except (LinodeError, Exception):
            return False

    # ── Compute ───────────────────────────────────────────────────────────────

    async def list_instances(self) -> list[Instance]:
        data = await self._paginated("/servers", "servers")
        return [_server_to_instance(s) for s in data]

    async def get_instance(self, instance_id: int | str) -> Instance:
        payload = await self._request("GET", f"/servers/{instance_id}")
        return _server_to_instance(payload["server"])

    async def create_instance(self, payload: dict[str, Any]) -> Instance:
        tags = payload.get("tags") or []
        labels = {t.replace(" ", "_")[:63]: "true" for t in tags if t}
        body: dict[str, Any] = {
            "name": payload.get("label", "server"),
            "location": payload.get("region"),
            "server_type": payload.get("type"),
            "image": payload.get("image"),
            "start_after_create": True,
            "labels": labels,
        }
        if payload.get("ssh_key_ids"):
            body["ssh_keys"] = payload["ssh_key_ids"]
        if payload.get("root_pass"):
            quoted_cred = shlex.quote(f"root:{payload['root_pass']}")
            body["user_data"] = (
                "#!/bin/bash\n"
                f"printf '%s\\n' {quoted_cred} | chpasswd\n"
                "sed -i 's/^#\\?PasswordAuthentication .*/PasswordAuthentication yes/' /etc/ssh/sshd_config\n"
                "sed -i 's/^#\\?PermitRootLogin .*/PermitRootLogin yes/' /etc/ssh/sshd_config\n"
                "if [ -d /etc/ssh/sshd_config.d ]; then\n"
                "    printf 'PasswordAuthentication yes\\nPermitRootLogin yes\\n' > /etc/ssh/sshd_config.d/60-password-auth.conf\n"
                "fi\n"
                "systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null\n"
            )
        result = await self._request("POST", "/servers", body)
        inst = _server_to_instance(result["server"])
        if payload.get("backups_enabled"):
            try:
                await self._request("POST", f"/servers/{inst.id}/actions/enable_backup")
            except LinodeError:
                pass
        return inst

    async def delete_instance(self, instance_id: int | str) -> None:
        await self._request("DELETE", f"/servers/{instance_id}")

    async def reboot_instance(self, instance_id: int | str) -> None:
        await self._request("POST", f"/servers/{instance_id}/actions/reboot")

    async def power_on_instance(self, instance_id: int | str) -> None:
        await self._request("POST", f"/servers/{instance_id}/actions/poweron")

    async def power_off_instance(self, instance_id: int | str) -> None:
        await self._request("POST", f"/servers/{instance_id}/actions/shutdown")

    async def rebuild_instance(self, instance_id: int | str, image: str, root_pass: str) -> None:
        await self._request("POST", f"/servers/{instance_id}/actions/rebuild", {"image": image})

    async def rename_instance(self, instance_id: int | str, label: str) -> Instance:
        payload = await self._request("PUT", f"/servers/{instance_id}", {"name": label})
        return _server_to_instance(payload["server"])

    async def resize_instance(self, instance_id: int | str, type_id: str) -> None:
        await self._request(
            "POST",
            f"/servers/{instance_id}/actions/change_type",
            {"server_type": type_id, "upgrade_disk": False},
        )

    async def reset_root_password(self, instance_id: int | str, root_pass: str | None = None) -> str:
        payload = await self._request("POST", f"/servers/{instance_id}/actions/reset_password")
        new_pass = payload.get("root_password")
        if new_pass:
            return (
                f"New root password generated:\n"
                f"<tg-spoiler><code>{new_pass}</code></tg-spoiler>\n\n"
                f"<i>Save it now and delete this message when done.</i>"
            )
        return "Hetzner has initiated a root password reset."

    async def get_instance_stats(self, instance_id: int | str) -> ServerStats:
        try:
            end = datetime.now(UTC)
            start = end - timedelta(minutes=15)
            payload = await self._request(
                "GET",
                f"/servers/{instance_id}/metrics",
                params={
                    "type": "cpu,disk,network",
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                },
            )
            ts = (payload.get("metrics") or {}).get("time_series") or {}

            def _latest(series_key: str) -> float:
                vals = (ts.get(series_key) or {}).get("values") or []
                if not vals:
                    return 0.0
                return float(vals[-1][1])

            cpu_val = round(_latest("cpu"), 1)
            io_mb = round((_latest("disk.0.bandwidth.read") + _latest("disk.0.bandwidth.write")) / 1_000_000.0, 2)
            net_in = round(_latest("network.0.bandwidth.in") * 8 / 1_000_000.0, 2)
            net_out = round(_latest("network.0.bandwidth.out") * 8 / 1_000_000.0, 2)

            return ServerStats(
                cpu_percent=cpu_val,
                disk_io_mbs=io_mb,
                net_in_mbit=net_in,
                net_out_mbit=net_out,
                has_metrics=True,
            )
        except (LinodeError, Exception) as exc:
            return ServerStats(has_metrics=False, note=f"Live telemetry unavailable ({exc}).")

    async def list_snapshots(self, instance_id: int | str) -> list[Snapshot]:
        try:
            data = await self._paginated("/images", "images", params={"type": "snapshot"})
            snaps: list[Snapshot] = []
            for img in data:
                created_from = img.get("created_from") or {}
                if created_from and str(created_from.get("id")) != str(instance_id):
                    continue
                snaps.append(
                    Snapshot(
                        id=str(img["id"]),
                        label=img.get("description") or f"Snapshot #{img['id']}",
                        status=img.get("status", "available"),
                        created=str(img.get("created", "")),
                        size_gb=float(img.get("image_size") or 0.0),
                    )
                )
            return snaps
        except LinodeError:
            return []

    async def create_snapshot(self, instance_id: int | str, label: str) -> Snapshot:
        payload = await self._request(
            "POST",
            f"/servers/{instance_id}/actions/create_image",
            {"type": "snapshot", "description": label},
        )
        img = payload.get("image") or {}
        return Snapshot(
            id=str(img.get("id", "")),
            label=img.get("description") or label,
            status=img.get("status", "creating"),
            created=str(img.get("created", "")),
        )

    async def restore_snapshot(self, instance_id: int | str, snapshot_id: int | str) -> None:
        await self._request(
            "POST",
            f"/servers/{instance_id}/actions/rebuild",
            {"image": str(snapshot_id)},
        )

    # ── Catalogue & Networking ────────────────────────────────────────────────

    async def list_regions(self) -> list[Region]:
        cached = self._cache_get("regions")
        if cached is not None:
            return cached
        data = await self._paginated("/locations", "locations")
        regions = [_location_to_region(loc) for loc in data]
        self._cache_set("regions", regions)
        return regions

    async def list_images(self) -> list[Image]:
        cached = self._cache_get("images")
        if cached is not None:
            return cached
        data = await self._paginated("/images", "images", params={"type": "system", "architecture": "x86"})
        images = [_image_to_image(i) for i in data if not i.get("deprecated")]
        self._cache_set("images", images)
        return images

    async def list_types(self) -> list[LinodeType]:
        cached = self._cache_get("types")
        if cached is not None:
            return cached
        data = await self._paginated("/server_types", "server_types")
        types = [
            _server_type_to_type(st)
            for st in data
            if not st.get("deprecated") and st.get("architecture", "x86") == "x86"
        ]
        self._cache_set("types", types)
        return types

    async def list_firewalls(self) -> list[Firewall]:
        try:
            data = await self._paginated("/firewalls", "firewalls")
            return [_parse_firewall(fw) for fw in data]
        except LinodeError:
            return []

    async def get_firewall(self, firewall_id: int | str) -> Firewall:
        payload = await self._request("GET", f"/firewalls/{firewall_id}")
        return _parse_firewall(payload["firewall"])

    async def create_firewall(self, label: str, preset: str) -> Firewall:
        all_ips = ["0.0.0.0/0", "::/0"]
        rules: list[dict[str, Any]] = []
        if preset in {"ssh", "web"}:
            rules.append({"direction": "in", "protocol": "tcp", "port": "22", "source_ips": all_ips, "description": "SSH"})
        if preset == "web":
            rules.append({"direction": "in", "protocol": "tcp", "port": "80", "source_ips": all_ips, "description": "HTTP"})
            rules.append({"direction": "in", "protocol": "tcp", "port": "443", "source_ips": all_ips, "description": "HTTPS"})
        payload = await self._request("POST", "/firewalls", {"name": label, "rules": rules})
        return _parse_firewall(payload["firewall"])

    async def attach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "POST",
            f"/firewalls/{firewall_id}/actions/apply_to_resources",
            {"apply_to": [{"type": "server", "server": {"id": int(instance_id)}}]},
        )

    async def detach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "POST",
            f"/firewalls/{firewall_id}/actions/remove_from_resources",
            {"remove_from": [{"type": "server", "server": {"id": int(instance_id)}}]},
        )

    async def delete_firewall(self, firewall_id: int | str) -> None:
        await self._request("DELETE", f"/firewalls/{firewall_id}")

    async def list_ssh_keys(self) -> list[SSHKey]:
        try:
            data = await self._paginated("/ssh_keys", "ssh_keys")
            return [
                SSHKey(id=k["id"], label=k.get("name", str(k["id"])), ssh_key=k.get("public_key", ""))
                for k in data
            ]
        except LinodeError:
            return []

    async def add_ssh_key(self, label: str, ssh_key: str) -> SSHKey:
        payload = await self._request("POST", "/ssh_keys", {"name": label, "public_key": ssh_key})
        k = payload.get("ssh_key", payload)
        return SSHKey(id=k["id"], label=k.get("name", label), ssh_key=k.get("public_key", ssh_key))

    async def delete_ssh_key(self, key_id: int | str) -> None:
        await self._request("DELETE", f"/ssh_keys/{key_id}")

    # ── Account ───────────────────────────────────────────────────────────────

    async def get_account(self) -> AccountInfo:
        return AccountInfo(
            email="Hetzner Cloud Project (API does not expose account email/invoices)",
            company="",
            balance=0.0,
            balance_uninvoiced=0.0,
        )

    async def get_transfer(self) -> TransferInfo:
        return TransferInfo(quota=0, used=0, bytes_in=0, bytes_out=0)

    # ── Internals ─────────────────────────────────────────────────────────────

    async def _paginated(
        self, path: str, resource_key: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        page = 1
        while True:
            p = dict(params or {})
            p["per_page"] = 50
            p["page"] = page
            payload = await self._request("GET", path, params=p)
            items = payload.get(resource_key) or []
            all_items.extend(items)
            pagination = (payload.get("meta") or {}).get("pagination") or {}
            next_page = pagination.get("next_page")
            if not next_page or not items:
                break
            page = int(next_page)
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
                        LOGGER.info("hetzner_api_call", endpoint=path, method=method, success=True, response_ms=elapsed_ms)
                        return payload
                    LOGGER.warning("hetzner_api_call", endpoint=path, method=method, success=False, status=response.status)
                    if response.status == 401:
                        raise LinodeError("Hetzner Cloud rejected your API token. Please check it in Settings.")
                    if response.status == 404:
                        raise LinodeError("That resource was not found on Hetzner Cloud.")
                    if response.status in {429, 500, 502, 503, 504} and attempt < 2:
                        await asyncio.sleep(1)
                        continue
                    err = payload.get("error") or {}
                    msg = err.get("message") or f"HTTP {response.status}"
                    raise LinodeError(f"Hetzner Cloud API error: {msg}")
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < 2:
                    await asyncio.sleep(1)
                    continue
                LOGGER.error("hetzner_connection_failure", endpoint=path, error=type(exc).__name__)
                raise LinodeError("Could not reach Hetzner Cloud. Please try again shortly.") from exc
        raise LinodeError("Hetzner Cloud could not complete that request. Please try again.")
