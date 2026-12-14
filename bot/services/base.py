"""Abstract base class that all cloud provider adapters implement."""

from abc import ABC, abstractmethod
from typing import Any


class CloudService(ABC):
    """Minimal interface all cloud adapters must satisfy."""

    provider_key: str = "cloud"
    provider_name: str = "Cloud"
    provider_badge: str = "☁️ Cloud"
    supports_custom_password_reset: bool = False

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    # ── Compute ───────────────────────────────────────────────────────────────

    @abstractmethod
    async def list_instances(self) -> list[Any]: ...

    @abstractmethod
    async def get_instance(self, instance_id: int | str) -> Any: ...

    @abstractmethod
    async def create_instance(self, payload: dict[str, Any]) -> Any: ...

    @abstractmethod
    async def delete_instance(self, instance_id: int | str) -> None: ...

    @abstractmethod
    async def reboot_instance(self, instance_id: int | str) -> None: ...

    @abstractmethod
    async def power_on_instance(self, instance_id: int | str) -> None: ...

    @abstractmethod
    async def power_off_instance(self, instance_id: int | str) -> None: ...

    @abstractmethod
    async def rebuild_instance(self, instance_id: int | str, image: str, root_pass: str) -> None: ...

    @abstractmethod
    async def rename_instance(self, instance_id: int | str, label: str) -> Any: ...

    @abstractmethod
    async def resize_instance(self, instance_id: int | str, type_id: str) -> None: ...

    @abstractmethod
    async def reset_root_password(self, instance_id: int | str, root_pass: str | None = None) -> str:
        """Reset root password without rebuilding. Returns a user-facing status message."""
        ...

    @abstractmethod
    async def get_instance_stats(self, instance_id: int | str) -> Any: ...

    @abstractmethod
    async def list_snapshots(self, instance_id: int | str) -> list[Any]: ...

    @abstractmethod
    async def create_snapshot(self, instance_id: int | str, label: str) -> Any: ...

    @abstractmethod
    async def restore_snapshot(self, instance_id: int | str, snapshot_id: int | str) -> None: ...

    # ── Catalogue & Networking ────────────────────────────────────────────────

    @abstractmethod
    async def list_regions(self) -> list[Any]: ...

    @abstractmethod
    async def list_images(self) -> list[Any]: ...

    @abstractmethod
    async def list_types(self) -> list[Any]: ...

    @abstractmethod
    async def list_firewalls(self) -> list[Any]: ...

    @abstractmethod
    async def get_firewall(self, firewall_id: int | str) -> Any: ...

    @abstractmethod
    async def create_firewall(self, label: str, preset: str) -> Any: ...

    @abstractmethod
    async def attach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None: ...

    @abstractmethod
    async def detach_firewall(self, firewall_id: int | str, instance_id: int | str) -> None: ...

    @abstractmethod
    async def delete_firewall(self, firewall_id: int | str) -> None: ...

    @abstractmethod
    async def list_ssh_keys(self) -> list[Any]: ...

    @abstractmethod
    async def add_ssh_key(self, label: str, ssh_key: str) -> Any: ...

    @abstractmethod
    async def delete_ssh_key(self, key_id: int | str) -> None: ...

    # ── Account ───────────────────────────────────────────────────────────────

    @abstractmethod
    async def get_account(self) -> Any: ...

    @abstractmethod
    async def get_transfer(self) -> Any: ...

    @abstractmethod
    async def validate_token(self) -> bool:
        """Return True if the stored token is accepted by the provider."""
        ...
