"""The VLAN plan and the instructions made from it."""

import pytest

from deco_vlan.plan import Plan, openwrt, subnet


@pytest.mark.parametrize(
    ("plan", "wrong"),
    [
        (Plan(), False),
        (Plan(main=10, iot=70, guest=None), False),
        (Plan(iot=None, guest=None), True),
        (Plan(iot=70, guest=70), True),
        (Plan(main=70, iot=70), True),
        (Plan(iot=3), True),
        (Plan(guest=591), True),
        (Plan(iot=0), True),
        (Plan(iot=4095), True),
    ],
)
def test_errors(plan, wrong):
    assert bool(plan.errors()) == wrong


def test_plan_is_remembered_and_private(tmp_path):
    file = tmp_path / "deco-vlan" / "plan.json"
    plan = Plan("192.0.2.1", 10, 20, None)
    plan.save(file)
    assert Plan.load(file) == plan
    assert file.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("text", ["", "[]", "nonsense", '{"iot": "x"}'])
def test_damaged_plan_gives_the_default(tmp_path, text):
    file = tmp_path / "plan.json"
    file.write_text(text)
    assert Plan.load(file) == Plan()


@pytest.mark.parametrize(
    ("vid", "address"), [(100, "192.168.100.1"), (200, "192.168.200.1"), (300, "10.1.44.1")]
)
def test_subnet_follows_the_vlan_id(vid, address):
    assert subnet(vid) == address


def test_openwrt_has_only_the_chosen_networks():
    text = openwrt(Plan(iot=300, guest=None))
    assert "br-lan.300" in text
    assert "10.1.44.1" in text
    assert "guest" not in text
