"""Validated models for the Linode API data used by the bot."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class LinodeModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Region(LinodeModel):
    id: str
    label: str
    country: str = ""
    status: str = ""
    capabilities: list[str] = Field(default_factory=list)


class Image(LinodeModel):
    id: str
    label: str
    vendor: str = ""
    deprecated: bool = False
    is_public: bool = Field(default=True, validation_alias="is_public")


class LinodeType(LinodeModel):
    id: str
    label: str
    memory: int
    disk: int
    vcpus: int
    price: dict[str, Any] = Field(default_factory=dict)
    class_: str = Field(default="", validation_alias="class")


class Firewall(LinodeModel):
    id: int | str
    label: str
    status: str = ""
    inbound_policy: str = "DROP"
    outbound_policy: str = "ACCEPT"
    inbound: list[dict[str, Any]] = Field(default_factory=list)
    outbound: list[dict[str, Any]] = Field(default_factory=list)
    attached_ids: list[int | str] = Field(default_factory=list)


class SSHKey(LinodeModel):
    id: int | str
    label: str
    ssh_key: str


class IPAddress(LinodeModel):
    address: str
    public: bool = True
    type: str = "ipv4"


class Instance(LinodeModel):
    id: int | str
    label: str
    status: str
    region: str
    type: str
    image: str | None = None
    ipv4: list[str] = Field(default_factory=list)
    ipv6: str | None = None
    specs: dict[str, Any] = Field(default_factory=dict)
    created: datetime | None = None
    tags: list[str] = Field(default_factory=list)


class Page(LinodeModel):
    data: list[dict[str, Any]]
    page: int = 1
    pages: int = 1
    results: int = 0


class AccountInfo(LinodeModel):
    email: str = ""
    company: str = ""
    balance: float = 0.0
    balance_uninvoiced: float = 0.0
    active_promotions: list[dict] = Field(default_factory=list)



class TransferInfo(LinodeModel):
    quota: int = 0
    used: int = 0
    bytes_in: int = 0
    bytes_out: int = 0


class ServerStats(LinodeModel):
    cpu_percent: float = 0.0
    disk_io_mbs: float = 0.0
    net_in_mbit: float = 0.0
    net_out_mbit: float = 0.0
    has_metrics: bool = True
    note: str = ""


class Snapshot(LinodeModel):
    id: int | str
    label: str
    status: str = "successful"
    created: str = ""
    size_gb: float = 0.0

