"""Formatting and input validation helpers. Telegram HTML is escaped here."""

import ipaddress
import re
from html import escape

from bot.models import Instance, LinodeType

HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,61}[a-zA-Z0-9]$|^[a-zA-Z0-9]$")

COUNTRY_NAMES: dict[str, str] = {
    "us": "United States",
    "gb": "United Kingdom",
    "de": "Germany",
    "fr": "France",
    "nl": "Netherlands",
    "sg": "Singapore",
    "jp": "Japan",
    "au": "Australia",
    "ca": "Canada",
    "se": "Sweden",
    "fi": "Finland",
    "pl": "Poland",
    "ie": "Ireland",
    "ch": "Switzerland",
    "br": "Brazil",
    "cl": "Chile",
    "in": "India",
    "id": "Indonesia",
    "kr": "South Korea",
    "il": "Israel",
    "za": "South Africa",
    "es": "Spain",
    "it": "Italy",
    "mx": "Mexico",
    "eu": "Europe",
}


def country_flag(code: str) -> str:
    """Convert a 2-letter ISO country code to a flag emoji."""
    code = code.lower().strip()
    if len(code) != 2 or not code.isalpha():
        return "🌐"
    return "".join(chr(0x1F1E6 + ord(c) - ord("a")) for c in code)


def country_display(code: str) -> str:
    """Return 'FLAG Name' for a country code, e.g. '🇺🇸 United States'."""
    name = COUNTRY_NAMES.get(code.lower(), code.upper())
    return f"{country_flag(code)} {name}"


STATUS_EMOJI = {
    "running": "🟢",
    "offline": "🔴",
    "stopped": "🔴",
    "booting": "🟡",
    "shutting_down": "🟡",
    "rebooting": "🟡",
    "provisioning": "🟡",
    "migrating": "🟡",
    "rebuilding": "🟡",
    "cloning": "🟡",
    "restoring": "🟡",
}


def status_emoji(status: str) -> str:
    return STATUS_EMOJI.get(status, "⚪")


def valid_hostname(value: str) -> bool:
    return bool(HOSTNAME_RE.fullmatch(value))


def plan_label(plan: LinodeType) -> str:
    monthly = plan.price.get("monthly", 0)
    ram_gb = plan.memory / 1024
    ram_str = f"{int(ram_gb)} GB" if ram_gb == int(ram_gb) else f"{ram_gb:.1f} GB"
    return f"{plan.label} · {plan.vcpus} vCPU · {ram_str} RAM · ${monthly}/mo"


def _fmt_mb(mb: int | str) -> str:
    """Convert MB integer to a human-readable GB or MB string."""
    try:
        mb = int(mb)
    except (TypeError, ValueError):
        return str(mb)
    if mb >= 1024 and mb % 1024 == 0:
        return f"{mb // 1024} GB"
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb} MB"


_PRIVATE_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
)


def is_private_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
        return any(addr in net for net in _PRIVATE_NETS)
    except ValueError:
        return ip.startswith(("10.", "192.168."))


def first_public_ip(ips: list[str] | None) -> str:
    if not ips:
        return "Pending"
    return next((ip for ip in ips if not is_private_ip(ip)), ips[0])


def instance_text(instance: Instance) -> str:
    ips = instance.ipv4 or []
    public_ip = next((ip for ip in ips if not is_private_ip(ip)), None) or "Pending"
    private_ip = next((ip for ip in ips if is_private_ip(ip)), None)

    memory = instance.specs.get("memory", 0)
    disk = instance.specs.get("disk", 0)
    created = instance.created.strftime("%Y-%m-%d %H:%M UTC") if instance.created else "—"
    s = status_emoji(instance.status)

    lines = [
        f"🖥 <b>{escape(instance.label)}</b>\n",
        f"{s} <b>{escape(instance.status)}</b>",
        f"📍 {escape(instance.region)}",
        f"🗂 {escape(instance.type)}",
    ]
    if instance.image:
        lines.append(f"🖼 {escape(instance.image)}")
    lines += [
        f"💾 {_fmt_mb(memory)} RAM · {_fmt_mb(disk)} disk",
        f"🌐 IPv4  <code>{escape(public_ip)}</code>",
    ]
    if private_ip:
        lines.append(f"🔒 Private  <code>{escape(private_ip)}</code>")
    if instance.ipv6:
        lines.append(f"🌐 IPv6  <code>{escape(instance.ipv6)}</code>")
    lines.append(f"📅 {escape(created)}")
    if instance.tags:
        lines.append(f"🏷 {escape(', '.join(instance.tags))}")
    lines.append(f"\n⌨️  <code>ssh root@{escape(public_ip)}</code>")
    return "\n".join(lines)
