"""The VLAN plan: which network gets which ID, and what the switch and router need for it."""

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path

# VLAN IDs the stock firmware uses itself: one per Ethernet port, and one for guests.
RESERVED = frozenset({1, 2, 3, 4, 591})
MAX_VLAN = 4094
NAMES = {"main": "Main", "iot": "IoT", "guest": "Guest"}


@dataclass(frozen=True)
class Plan:
    """VLAN IDs by network. A network that is None stays in the LAN.

    The main network leaves the Decos untagged. Its ID is the one the switch gives to untagged
    frames, and it is only used for the switch and router instructions.
    """

    host: str = ""
    main: int = 1
    iot: int | None = 70
    guest: int | None = 80

    @property
    def tagged(self) -> dict[str, int]:
        """The networks the Decos tag, with their IDs."""
        return {name: vid for name in ("iot", "guest") if (vid := getattr(self, name)) is not None}

    def errors(self) -> list[str]:
        """Say what is wrong with the plan. Empty if it can be installed."""
        found = []
        if not 1 <= self.main <= MAX_VLAN:
            found.append(f"Main: the VLAN ID must be 1 to {MAX_VLAN}")
        if not self.tagged:
            found.append("Switch on at least one of IoT and Guest")
        for name, vid in self.tagged.items():
            if not 1 <= vid <= MAX_VLAN:
                found.append(f"{NAMES[name]}: the VLAN ID must be 2 to {MAX_VLAN}")
            elif vid in RESERVED:
                found.append(f"{NAMES[name]}: VLAN {vid} is used by the Decos themselves")
            elif vid == self.main:
                found.append(f"{NAMES[name]}: VLAN {vid} is already the main network")
        if self.iot is not None and self.iot == self.guest:
            found.append("IoT and Guest need different VLAN IDs")
        return found

    def save(self, path: Path) -> None:
        """Remember the plan. Credentials are not part of it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2) + "\n")
        path.chmod(0o600)

    @classmethod
    def load(cls, path: Path) -> "Plan":
        """Read the remembered plan, or give the default one."""
        try:
            data = json.loads(path.read_text())
            plan = cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})
        except (OSError, ValueError, TypeError):
            return cls()
        ids = (plan.main, plan.iot or 0, plan.guest or 0)
        return plan if all(isinstance(vid, int) for vid in ids) else cls()


def subnet(vid: int) -> str:
    """Suggest a router address for a VLAN; every ID gets a /24 of its own.

    The ID is the third number where it fits, so VLAN 100 is 192.168.100.0/24.
    """
    if vid < 255:  # noqa: PLR2004, the largest number that is usual in an address
        return f"192.168.{vid}.1"
    return f"10.{vid // 256}.{vid % 256}.1"


def openwrt(plan: Plan) -> str:
    """Write the OpenWrt configuration that serves the tagged networks.

    The VLAN devices sit on br-lan, so they share its MAC address, which the filter for guests
    relies on.
    """
    parts = [
        "# Example for a router whose LAN bridge is br-lan without VLAN filtering.",
        "# Check the subnets, back up first, then: service network restart,",
        "# service dnsmasq restart, service firewall restart",
    ]
    network, dhcp, firewall = ["", "# /etc/config/network"], ["# /etc/config/dhcp"], []
    firewall.append("# /etc/config/firewall")
    for name, vid in plan.tagged.items():
        network.append(f"""
config device
    option type '8021q'
    option ifname 'br-lan'
    option vid '{vid}'
    option name 'br-lan.{vid}'

config interface '{name}'
    option device 'br-lan.{vid}'
    option proto 'static'
    option ipaddr '{subnet(vid)}'
    option netmask '255.255.255.0'""")
        dhcp.append(f"""
config dhcp '{name}'
    option interface '{name}'
    option start '100'
    option limit '150'
    option leasetime '12h'""")
        firewall.append(f"""
config zone
    option name '{name}'
    list network '{name}'
    option input 'REJECT'
    option output 'ACCEPT'
    option forward 'REJECT'

config forwarding
    option src '{name}'
    option dest 'wan'

config rule
    option name 'Allow-DNS-DHCP-{name}'
    option src '{name}'
    option proto 'tcp udp'
    option dest_port '53 67'
    option target 'ACCEPT'""")
    return "\n".join([*parts, *network, "", *dhcp, "", *firewall, ""])
