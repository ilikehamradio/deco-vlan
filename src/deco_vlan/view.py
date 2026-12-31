"""How the state of a unit is put into words, for the tables of both interfaces."""

from rich.markup import escape

from . import __version__
from .mesh import Status, Unit


def role(unit: Unit) -> str:
    """Say where the unit sits in the mesh: main, on a cable, or so many wireless hops out."""
    if unit.main:
        return "main"
    if unit.wired_backhaul:
        return "wired"
    return f"{unit.level} hop{'' if unit.level == 1 else 's'}"


def uplink(state: Status) -> str:
    if not state.alive:
        return ""
    return state.uplink or "[red]none[/]"


def device(unit: Unit) -> str:
    text = f"{unit.model} v{unit.hardware} {unit.firmware.split()[0]}"
    return text if unit.tested else f"{text} [yellow](untested)[/]"


def watcher(state: Status) -> str:
    if not state.installed:
        return "[dim]not installed[/]"
    if not state.alive:
        return "[red]not running[/]"
    if state.trial:
        return f"[cyan]trial, {escape(state.state)}[/]"
    text = f"[green]{state.state}[/]" if state.state == "active" else f"[yellow]{state.state}[/]"
    if state.version != __version__:
        text += f" [yellow](version {escape(state.version)})[/]"
    return text


def radios(state: Status, name: str) -> str:
    """List the radios of a network: green in the VLAN bridge, red when still in the LAN."""
    network = state.network(name)
    if not state.alive:
        return ""
    if network is None:
        return "[yellow]not set up[/]"
    if not network.radios:
        return "[dim]switched off[/]"
    text = " ".join(
        f"[green]{radio}[/]" if radio in network.members else f"[red]{radio} (in the LAN)[/]"
        for radio in network.radios
    )
    if name == "guest" and not network.isolated:
        text += " [yellow](local access)[/]"
    return text
