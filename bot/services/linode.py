"""Async, validated boundary around the official Linode REST API."""

import asyncio
import time
from typing import Any, TypeVar

import aiohttp
import structlog
from pydantic import BaseModel, TypeAdapter, ValidationError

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
from bot.services.errors import LinodeError, friendly_api_error

T = TypeVar("T", bound=BaseModel)
LOGGER = structlog.get_logger(__name__)


class LinodeService(CloudService):
    """One narrowly-scoped, retrying client for Linode's v4 REST API."""

    provider_key = "linode"
    provider_name = "Linode"
    provider_badge = "🔷 Linode"
    supports_custom_password_reset = True
    CATALOGUE_TTL_SECONDS = 600.0

    def __init__(self, token: str, base_url: str, timeout_seconds: float = 6.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        # 6 s per request: fast enough to fail within Telegram's ~10 s callback window.
        # With 3 attempts and 1 s between them the worst case is ~20 s — fine for normal
        # operations, but we use a connect_timeout to bail out of DNS hangs quickly.
        self._timeout = aiohttp.ClientTimeout(total=None, connect=5.0, sock_read=6.0)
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
        """Return True if the stored token is accepted by Linode."""
        try:
            await self._request("GET", "/profile")
            return True
        except (LinodeError, Exception):
            return False

    async def list_regions(self) -> list[Region]:
        cached = self._cache_get("regions")
        if cached is not None:
            return cached
        regions = await self._list("/regions", Region)
        self._cache_set("regions", regions)
        return regions

    async def list_images(self) -> list[Image]:
        """Return usable public images without one malformed record blocking the picker.

        Linode's image catalogue can contain account-specific or legacy records.
        A bad record must be reported and skipped, rather than preventing a user
        from provisioning with every other valid public image.
        """
        cached = self._cache_get("images")
        if cached is not None:
            return cached
        payload = await self._request("GET", "/images", params={"page_size": 100})
        data = payload.get("data")
        if not isinstance(data, list):
            LOGGER.error("linode_response_invalid", endpoint="/images", reason="data is not a list")
            raise LinodeError("Linode returned an unexpected image catalogue. Please try again.")

        images: list[Image] = []
        invalid_count = 0
        for index, record in enumerate(data):
            try:
                image = Image.model_validate(record)
            except ValidationError as exc:
                invalid_count += 1
                LOGGER.warning(
                    "linode_image_skipped",
                    endpoint="/images",
                    item_index=index,
                    validation_errors=exc.error_count(),
                )
                continue
            if image.is_public and not image.deprecated:
                images.append(image)

        if invalid_count:
            LOGGER.info("linode_image_catalogue_partial", skipped=invalid_count, usable=len(images))
        if not images:
            raise LinodeError("No public operating-system images are currently available. Please try again.")
        self._cache_set("images", images)
        return images

    async def list_types(self) -> list[LinodeType]:
        cached = self._cache_get("types")
        if cached is not None:
            return cached
        types = await self._list("/linode/types", LinodeType)
        self._cache_set("types", types)
        return types

    async def list_firewalls(self) -> list[Firewall]:
        raw = await self._raw_list("/networking/firewalls")
        return [self._parse_firewall(item) for item in raw]

    @staticmethod
    def _parse_firewall(item: dict[str, Any]) -> Firewall:
        rules = item.get("rules") or {}
        entities = item.get("entities") or []
        attached = [e["id"] for e in entities if e.get("type") == "linode" and "id" in e]
        return Firewall(
            id=item["id"],
            label=item.get("label", str(item["id"])),
            status=item.get("status", ""),
            inbound_policy=rules.get("inbound_policy", "DROP"),
            outbound_policy=rules.get("outbound_policy", "ACCEPT"),
            inbound=rules.get("inbound") or [],
            outbound=rules.get("outbound") or [],
            attached_ids=attached,
        )

    async def get_firewall(self, firewall_id: int | str) -> Firewall:
        payload = await self._request("GET", f"/networking/firewalls/{firewall_id}")
        devices = await self._raw_list(f"/networking/firewalls/{firewall_id}/devices")
        fw = self._parse_firewall(payload)
        fw.attached_ids = [
            d["entity"]["id"]
            for d in devices
            if isinstance(d.get("entity"), dict) and d["entity"].get("type") == "linode"
        ]
        return fw

    async def create_firewall(self, label: str, preset: str) -> Firewall:
        all_addrs = {"ipv4": ["0.0.0.0/0"], "ipv6": ["::/0"]}
        inbound_rules: list[dict[str, Any]] = []
        if preset in {"ssh", "web"}:
            inbound_rules.append({
                "action": "ACCEPT",
                "protocol": "TCP",
                "ports": "22",
                "addresses": all_addrs,
                "label": "allow-ssh",
            })
        if preset == "web":
            inbound_rules.extend([
                {
                    "action": "ACCEPT",
                    "protocol": "TCP",
                    "ports": "80",
                    "addresses": all_addrs,
                    "label": "allow-http",
                },
                {
                    "action": "ACCEPT",
                    "protocol": "TCP",
                    "ports": "443",
                    "addresses": all_addrs,
                    "label": "allow-https",
                },
            ])
        payload = await self._request(
            "POST",
            "/networking/firewalls",
            {
                "label": label,
                "rules": {
                    "inbound_policy": "DROP",
                    "outbound_policy": "ACCEPT",
                    "inbound": inbound_rules,
                    "outbound": [],
                },
            },
        )
        return self._parse_firewall(payload)

    async def detach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        devices = await self._raw_list(f"/networking/firewalls/{firewall_id}/devices")
        for d in devices:
            entity = d.get("entity") or {}
            if str(entity.get("id")) == str(instance_id):
                await self._request("DELETE", f"/networking/firewalls/{firewall_id}/devices/{d['id']}")
                return
        raise LinodeError("That server is not attached to this firewall.")

    async def delete_firewall(self, firewall_id: int | str) -> None:
        await self._request("DELETE", f"/networking/firewalls/{firewall_id}")

    async def list_ssh_keys(self) -> list[SSHKey]:
        return await self._list("/profile/sshkeys", SSHKey)

    async def get_account(self) -> AccountInfo:
        return await self._model("GET", "/account", AccountInfo)

    async def get_transfer(self) -> TransferInfo:
        return await self._model("GET", "/account/transfer", TransferInfo)

    async def list_stackscripts(self) -> list[dict[str, Any]]:
        """List account and public StackScripts without leaking API details to handlers."""
        return await self._raw_list("/linode/stackscripts")

    async def list_volumes(self) -> list[dict[str, Any]]:
        return await self._raw_list("/volumes")

    async def list_instance_ips(self, instance_id: int) -> list[dict[str, Any]]:
        return await self._raw_list(f"/linode/instances/{instance_id}/ips")

    async def list_instances(self) -> list[Instance]:
        return await self._list("/linode/instances", Instance)

    async def get_instance(self, instance_id: int) -> Instance:
        return await self._model("GET", f"/linode/instances/{instance_id}", Instance)

    async def create_instance(self, payload: dict[str, Any]) -> Instance:
        return await self._model("POST", "/linode/instances", Instance, payload)

    async def delete_instance(self, instance_id: int) -> None:
        await self._request("DELETE", f"/linode/instances/{instance_id}")

    async def reboot_instance(self, instance_id: int) -> None:
        await self._request("POST", f"/linode/instances/{instance_id}/reboot")

    async def power_on_instance(self, instance_id: int) -> None:
        await self._request("POST", f"/linode/instances/{instance_id}/boot")

    async def power_off_instance(self, instance_id: int) -> None:
        await self._request("POST", f"/linode/instances/{instance_id}/shutdown")

    async def resize_instance(self, instance_id: int, type_id: str) -> None:
        await self._request("POST", f"/linode/instances/{instance_id}/resize", {"type": type_id})

    async def rename_instance(self, instance_id: int, label: str) -> Instance:
        return await self._model("PUT", f"/linode/instances/{instance_id}", Instance, {"label": label})

    async def rebuild_instance(self, instance_id: int, image: str, root_pass: str) -> None:
        await self._request(
            "POST", f"/linode/instances/{instance_id}/rebuild", {"image": image, "root_pass": root_pass}
        )

    async def clone_instance(self, instance_id: int, label: str) -> Instance:
        return await self._model("POST", f"/linode/instances/{instance_id}/clone", Instance, {"label": label})

    async def reset_root_password(self, instance_id: int | str, root_pass: str | None = None) -> str:
        if not root_pass:
            raise LinodeError("Please provide a new root password (at least 12 characters).")
        await self._request("POST", f"/linode/instances/{instance_id}/password", {"root_pass": root_pass})
        return "Root password updated. Power on the server if it is currently offline."

    async def attach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None:
        await self._request(
            "POST", f"/networking/firewalls/{firewall_id}/devices", {"id": int(instance_id), "type": "linode"}
        )

    async def get_instance_stats(self, instance_id: int) -> ServerStats:
        try:
            data = await self._request("GET", f"/linode/instances/{instance_id}/stats")
            stats_data = data.get("data", {})
            cpu_series = [pt[1] for pt in stats_data.get("cpu", []) if pt and pt[1] is not None]
            io_series = [pt[1] for pt in stats_data.get("io", {}).get("io", []) if pt and pt[1] is not None]
            net_in_series = [pt[1] for pt in stats_data.get("netv4", {}).get("in", []) if pt and pt[1] is not None]
            net_out_series = [pt[1] for pt in stats_data.get("netv4", {}).get("out", []) if pt and pt[1] is not None]

            cpu_val = round(cpu_series[-1], 1) if cpu_series else 0.0
            io_val = round(io_series[-1], 1) if io_series else 0.0
            net_in_val = round(net_in_series[-1] / 1000.0, 2) if net_in_series else 0.0
            net_out_val = round(net_out_series[-1] / 1000.0, 2) if net_out_series else 0.0

            return ServerStats(
                cpu_percent=cpu_val,
                disk_io_mbs=io_val,
                net_in_mbit=net_in_val,
                net_out_mbit=net_out_val,
                has_metrics=True,
            )
        except LinodeError as exc:
            return ServerStats(
                has_metrics=False,
                note=f"Live telemetry unavailable ({exc.message}). Stats populate after several minutes of uptime.",
            )

    async def list_snapshots(self, instance_id: int) -> list[Snapshot]:
        try:
            payload = await self._request("GET", f"/linode/instances/{instance_id}/backups")
            snapshots: list[Snapshot] = []
            snapshot_obj = payload.get("snapshot", {})
            current = snapshot_obj.get("current")
            if current:
                snapshots.append(
                    Snapshot(
                        id=str(current["id"]),
                        label=current.get("label") or "Manual Snapshot",
                        status=current.get("status", "successful"),
                        created=str(current.get("created", "")),
                    )
                )
            for auto in payload.get("automatic", []):
                snapshots.append(
                    Snapshot(
                        id=str(auto["id"]),
                        label=auto.get("label") or f"Auto Backup ({auto.get('type', 'daily')})",
                        status=auto.get("status", "successful"),
                        created=str(auto.get("created", "")),
                    )
                )
            return snapshots
        except LinodeError:
            return []

    async def create_snapshot(self, instance_id: int, label: str) -> Snapshot:
        payload = await self._request(
            "POST",
            f"/linode/instances/{instance_id}/backups",
            {"label": label},
        )
        return Snapshot(
            id=str(payload["id"]),
            label=payload.get("label", label),
            status=payload.get("status", "pending"),
            created=str(payload.get("created", "")),
        )

    async def restore_snapshot(self, instance_id: int, snapshot_id: int | str) -> None:
        await self._request(
            "POST",
            f"/linode/instances/{instance_id}/backups/{snapshot_id}/restore",
            {"linode_id": instance_id, "overwrite": True},
        )

    async def add_ssh_key(self, label: str, ssh_key: str) -> SSHKey:
        payload = await self._request(
            "POST",
            "/profile/sshkeys",
            {"label": label, "ssh_key": ssh_key},
        )
        return SSHKey(id=payload["id"], label=payload.get("label", label), ssh_key=payload.get("ssh_key", ssh_key))

    async def delete_ssh_key(self, key_id: int | str) -> None:
        await self._request("DELETE", f"/profile/sshkeys/{key_id}")

    async def _list(self, path: str, model: type[T]) -> list[T]:
        payload = await self._request("GET", path, params={"page_size": 100})
        try:
            data = payload.get("data", [])
            return TypeAdapter(list[model]).validate_python(data)  # type: ignore[valid-type]
        except (AttributeError, ValidationError) as exc:
            LOGGER.error("linode_response_invalid", endpoint=path, error=str(exc))
            raise LinodeError("Linode returned an unexpected response. Please try again.") from exc

    async def _raw_list(self, path: str) -> list[dict[str, Any]]:
        payload = await self._request("GET", path, params={"page_size": 100})
        data = payload.get("data", [])
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            LOGGER.error("linode_response_invalid", endpoint=path)
            raise LinodeError("Linode returned an unexpected response. Please try again.")
        return data

    async def _model(
        self, method: str, path: str, model: type[T], body: dict[str, Any] | None = None
    ) -> T:
        payload = await self._request(method, path, body)
        try:
            return model.model_validate(payload)
        except ValidationError as exc:
            LOGGER.error("linode_response_invalid", endpoint=path, error=str(exc))
            raise LinodeError("Linode returned an unexpected response. Please try again.") from exc

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self.start()
        assert self._session is not None
        endpoint = f"{self._base_url}{path}"
        for attempt in range(3):
            started = time.perf_counter()
            try:
                async with self._session.request(method, endpoint, json=body, params=params) as response:
                    payload: dict[str, Any] = await response.json(content_type=None) if response.content_length != 0 else {}
                    elapsed_ms = round((time.perf_counter() - started) * 1000)
                    if 200 <= response.status < 300:
                        LOGGER.info("linode_api_call", endpoint=path, method=method, success=True, response_ms=elapsed_ms)
                        return payload
                    LOGGER.warning("linode_api_call", endpoint=path, method=method, success=False, status=response.status, response_ms=elapsed_ms)
                    if response.status in {429, 500, 502, 503, 504} and attempt < 2:
                        await asyncio.sleep(1)
                        continue
                    reason = ""
                    errors = payload.get("errors") if isinstance(payload, dict) else None
                    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                        reason = str(errors[0].get("reason", ""))[:200]
                    raise friendly_api_error(response.status, detail=reason)
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < 2:
                    await asyncio.sleep(1)
                    continue
                LOGGER.error("linode_connection_failure", endpoint=path, error=type(exc).__name__)
                raise LinodeError("Could not reach Linode. Please try again shortly.") from exc
        raise LinodeError("Linode could not complete that request. Please try again.")
