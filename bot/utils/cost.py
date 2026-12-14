"""Live monthly cost estimation across active cloud instances."""

from dataclasses import dataclass

from bot.models import Instance, LinodeType
from bot.services.base import CloudService
from bot.services.errors import LinodeError


@dataclass(slots=True)
class CostSummary:
    total_monthly: float
    instance_count: int
    running_count: int
    priced_count: int


def compute_monthly_cost(instances: list[Instance], plans: list[LinodeType]) -> CostSummary:
    """Match instances to plan monthly pricing and return totals."""
    price_map: dict[str, float] = {}
    for p in plans:
        try:
            price_map[p.id] = float((p.price or {}).get("monthly", 0.0))
        except (TypeError, ValueError):
            price_map[p.id] = 0.0

    total = 0.0
    priced = 0
    running = 0
    for inst in instances:
        if inst.status == "running":
            running += 1
        if inst.type in price_map:
            total += price_map[inst.type]
            priced += 1

    return CostSummary(
        total_monthly=round(total, 2),
        instance_count=len(instances),
        running_count=running,
        priced_count=priced,
    )


async def estimate_monthly_cost(
    cloud: CloudService, instances: list[Instance] | None = None
) -> CostSummary | None:
    """Fetch instances (if not provided) and cached plan prices to compute monthly spend."""
    try:
        if instances is None:
            instances = await cloud.list_instances()
        if not instances:
            return CostSummary(total_monthly=0.0, instance_count=0, running_count=0, priced_count=0)
        plans = await cloud.list_types()
        return compute_monthly_cost(instances, plans)
    except (LinodeError, Exception):
        return None
