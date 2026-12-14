from bot.models import LinodeType
from bot.utils.text import plan_label, valid_hostname


def test_hostname_validation() -> None:
    assert valid_hostname("vpn-de-01")
    assert valid_hostname("a")
    assert not valid_hostname("-invalid")
    assert not valid_hostname("bad name")


def test_plan_label() -> None:
    plan = LinodeType(id="g6-standard-1", label="Shared 2 GB", memory=2048, disk=50000, vcpus=1, price={"monthly": 12})
    assert plan_label(plan) == "Shared 2 GB · 1 vCPU · 2 GB RAM · $12/mo"
