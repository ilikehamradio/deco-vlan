"""The terminal interface: plan the VLANs, see the mesh, try, install and uninstall."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Static,
    Switch,
    TabbedContent,
    TabPane,
    TextArea,
)

from . import mesh, view
from .device import DecoError, LoginError
from .mesh import Connect, Problem, Status, Step, Unit
from .plan import NAMES, Plan, openwrt
from .tmp import ProtocolError, RequestError

# Makes the function that opens a Deco, from an e-mail address, a password, whether changed host
# keys are accepted, and a function that takes notes for the user.
Connector = Callable[[str, str, bool, Step], Connect]
Job = Callable[[list[Unit], Step], str | None]

ERRORS = (DecoError, ProtocolError, RequestError, OSError)
HINTS = {
    "main": "Untagged on the Decos. Your switch\nputs it in this VLAN (its PVID).",
    "iot": "Tagged by every Deco.",
    "guest": "Tagged by every Deco. Guests reach\nonly the router.",
}


class SignIn(ModalScreen[tuple[str, str, str, bool] | None]):
    """Asks for a Deco and the TP-Link ID."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel", "Plan offline")]

    def __init__(self, host: str, email: str, message: str = "") -> None:
        super().__init__()
        self.host, self.email, self.message = host, email, message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Connect to your Decos", classes="title")
            yield Label(
                "Use the TP-Link ID that owns the network.\nThe password is never saved.",
                classes="hint",
            )
            yield Input(self.host, placeholder="Address of any Deco", id="host")
            yield Input(self.email, placeholder="TP-Link ID e-mail", id="email")
            yield Input(placeholder="TP-Link ID password", password=True, id="password")
            yield Checkbox("The Decos were restarted: accept new host keys", id="new-key")
            yield Static(Text(self.message), id="message")
            with Horizontal(classes="buttons"):
                yield Button("Connect", variant="primary", id="connect")
                yield Button("Plan offline", id="offline")

    def on_mount(self) -> None:
        for name in ("host", "email", "password"):
            field = self.query_one(f"#{name}", Input)
            if not field.value:
                field.focus()
                return

    @on(Input.Submitted)
    @on(Button.Pressed, "#connect")
    def connect(self) -> None:
        host, email, password = (
            self.query_one(f"#{name}", Input).value for name in ("host", "email", "password")
        )
        if not (host.strip() and email.strip() and password):
            self.query_one("#message", Static).update("Fill in all three fields.")
            return
        accept = self.query_one("#new-key", Checkbox).value
        self.dismiss((host.strip(), email.strip(), password, accept))

    @on(Button.Pressed, "#offline")
    def action_cancel(self) -> None:
        self.dismiss(None)


class Confirm(ModalScreen[bool]):
    """Says what is about to happen and asks whether to go on."""

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "no", "Cancel")]

    def __init__(self, title: str, text: str, yes: str) -> None:
        super().__init__()
        self.heading, self.text, self.yes = title, text, yes

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="title")
            yield Static(Text(self.text))
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button(self.yes, variant="warning", id="yes")

    @on(Button.Pressed, "#yes")
    def accept(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#no")
    def action_no(self) -> None:
        self.dismiss(False)


class NetworkCard(Vertical):
    """One network of the plan: a switch, a VLAN ID and a hint."""

    def __init__(self, name: str, vid: int | None, default: int) -> None:
        super().__init__(id=f"card-{name}", classes="card")
        self.network, self.vid, self.default = name, vid, default
        self.border_title = NAMES[name]

    def compose(self) -> ComposeResult:
        with Horizontal():
            if self.network != "main":
                yield Switch(self.vid is not None, id=f"{self.network}-on")
            yield Label("VLAN", classes="vlan-label")
            yield Input(
                str(self.vid or self.default),
                type="integer",
                max_length=4,
                id=f"{self.network}-vid",
                disabled=self.vid is None,
            )
        yield Label(HINTS[self.network], classes="hint")

    @on(Switch.Changed)
    def toggle(self, event: Switch.Changed) -> None:
        self.query_one(Input).disabled = not event.value

    @property
    def value(self) -> int | None:
        """The ID, 0 if it is not a number, or None if the network is switched off."""
        if self.network != "main" and not self.query_one(Switch).value:
            return None
        text = self.query_one(Input).value
        return int(text) if text.isdecimal() else 0


class DecoVlanApp(App[None]):
    TITLE = "deco-vlan"
    SUB_TITLE = "VLANs for TP-Link Deco"
    CSS_PATH = "tui.tcss"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (110, "-wide")]  # noqa: RUF012, typed by App
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("c", "sign_in", "Connect"),
        Binding("r", "refresh", "Refresh"),
        Binding("t", "trial", "Try on selected"),
        Binding("x", "stop_trial", "Stop trial"),
        Binding("i", "install", "Install"),
        Binding("u", "uninstall", "Uninstall"),
        Binding("ctrl+s", "save", "Save plan", priority=True),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, connector: Connector, plan_file: Path, host: str, email: str) -> None:
        super().__init__()
        self.connector, self.plan_file, self.email = connector, plan_file, email
        saved = Plan.load(plan_file)
        self.start = replace(saved, host=host or saved.host)
        self.host = self.start.host
        self.connect: Connect | None = None
        self.states: dict[str, Status] = {}
        self.problems: list[Problem] = []
        self.busy = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with VerticalScroll(id="plan"):
                yield NetworkCard("main", self.start.main, 1)
                yield NetworkCard("iot", self.start.iot, 70)
                yield NetworkCard("guest", self.start.guest, 80)
                yield Static(id="verdict")
            with Vertical(id="side"):
                yield DataTable[Text](id="units", cursor_type="row", zebra_stripes=True)
                with TabbedContent(id="tabs"):
                    with TabPane("Switch ports", id="tab-switch"):
                        yield Static(id="ports")
                    with TabPane("OpenWrt", id="tab-openwrt"):
                        yield TextArea(id="openwrt", read_only=True)
                    with TabPane("Activity", id="tab-log"):
                        yield RichLog(id="log", wrap=True, markup=False)
                with Horizontal(id="actions"):
                    yield Button("Try on selected", id="trial", variant="primary")
                    yield Button("Stop trial", id="stop-trial")
                    yield Button("Install on all", id="install", variant="success")
                    yield Button("Uninstall", id="uninstall", variant="error")
        yield Footer()

    def on_mount(self) -> None:
        self.theme = "tokyo-night"
        units = self.query_one("#units", DataTable)
        units.border_title = "Mesh"
        units.add_columns("Unit", "Role", "Device", "Watcher", "Uplink", "IoT", "Guest")
        self.show_plan()
        self.show_units([])
        self.action_sign_in()

    # ------------------------------------------------------------------------------ plan

    @property
    def plan(self) -> Plan:
        ids = {name: self.query_one(f"#card-{name}", NetworkCard).value for name in NAMES}
        return Plan(self.host, ids["main"] or 0, ids["iot"], ids["guest"])

    @on(Input.Changed)
    @on(Switch.Changed)
    def show_plan(self) -> None:
        plan = self.plan
        errors = plan.errors()
        verdict = self.query_one("#verdict", Static)
        verdict.set_class(bool(errors), "bad")
        verdict.update(Text("\n".join(f"✗ {e}" for e in errors) or "✓ This plan is valid"))
        self.query_one("#ports", Static).update("" if errors else switch_ports(plan))
        self.query_one("#openwrt", TextArea).text = "" if errors else openwrt(plan)

    def valid_plan(self) -> Plan | None:
        plan = self.plan
        if errors := plan.errors():
            self.notify("\n".join(errors), title="Fix the plan first", severity="error")
            return None
        return plan

    def action_save(self) -> None:
        if plan := self.valid_plan():
            plan.save(self.plan_file)
            self.notify(f"Saved to {self.plan_file}", markup=False)

    # ------------------------------------------------------------------------------ mesh

    def action_sign_in(self, message: str = "") -> None:
        if self.busy:
            self.notify("Wait for the current step to finish", severity="warning")
            return

        def done(answer: tuple[str, str, str, bool] | None) -> None:
            if answer:
                self.host, self.email, password, accept = answer
                self.connect = self.connector(self.email, password, accept, self.note_from_thread)
                self.start_job("Connecting", lambda _units, _step: None)

        self.push_screen(SignIn(self.host, self.email, message), done)

    def action_refresh(self) -> None:
        self.start_job("Reading the mesh", lambda _units, _step: None)

    def selected(self) -> str | None:
        table = self.query_one("#units", DataTable)
        if not self.states:
            self.notify("Connect to the mesh first", severity="warning")
            return None
        return str(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)

    def blocked(self, only: str = "") -> bool:
        fatal = [p for p in self.problems if p.fatal and only in {"", p.unit.ip}]
        for problem in fatal:
            text = f"{problem.unit.ip}: {problem.text}"
            self.notify(text, title="Cannot continue", severity="error", markup=False)
        return bool(fatal)

    def warnings(self, only: str = "") -> str:
        lines = [f"! {p.unit.ip}: {p.text}" for p in self.problems if only in {"", p.unit.ip}]
        return "\n".join(["", "", *lines]) if lines else ""

    @on(Button.Pressed, "#trial")
    def action_trial(self) -> None:
        ip, plan = self.selected(), self.valid_plan()
        if not ip or not plan or self.blocked(ip):
            return

        def job(units: list[Unit], step: Step) -> str:
            unit = pick(units, ip)
            refuse_fatal([unit])
            return mesh.start_trial(unit, plan.iot, plan.guest, step)

        text = (
            f"Runs {describe(plan)} on {ip} from memory only.\n"
            "Devices on those networks reconnect. A reboot of this Deco, or Stop trial, undoes it."
        )
        self.ask("Try on one Deco?", text + self.warnings(ip), "Start trial", job)

    @on(Button.Pressed, "#stop-trial")
    def action_stop_trial(self) -> None:
        if ip := self.selected():
            self.start_job(
                "Stopping the trial", lambda units, step: mesh.stop_trial(pick(units, ip), step)
            )

    @on(Button.Pressed, "#install")
    def action_install(self) -> None:
        plan = self.valid_plan()
        if not self.selected() or not plan or self.blocked():
            return

        def job(units: list[Unit], step: Step) -> None:
            refuse_fatal(units)
            mesh.install(units, plan.iot, plan.guest, step)

        text = (
            f"Installs {describe(plan)} on {len(self.states)} Decos and keeps it across reboots.\n"
            "The switch and the router must carry these VLANs already."
        )
        self.ask("Install on every Deco?", text + self.warnings(), "Install", job)

    @on(Button.Pressed, "#uninstall")
    def action_uninstall(self) -> None:
        if not self.selected():
            return

        def job(units: list[Unit], step: Step) -> None:
            mesh.uninstall(units, step)

        text = "Both networks return to the LAN on every Deco."
        self.ask("Uninstall from every Deco?", text, "Uninstall", job)

    def ask(self, title: str, text: str, yes: str, job: Job) -> None:
        def done(answer: bool | None) -> None:
            if answer:
                self.start_job(title.rstrip("?"), job)

        self.push_screen(Confirm(title, text, yes), done)

    # ------------------------------------------------------------------------------ jobs

    def start_job(self, title: str, job: Job) -> None:
        """Run a job on the mesh in the background, one at a time."""
        if self.connect is None:
            self.action_sign_in()
        elif self.busy:
            self.notify("Wait for the current step to finish", severity="warning")
        else:
            self.set_busy(True)
            self.query_one("#tabs", TabbedContent).active = "tab-log"
            self.note(f"{title}...")
            self.work_on(self.host, self.connect, job)

    @work(thread=True)
    def work_on(self, host: str, connect: Connect, job: Job) -> None:
        units: list[Unit] = []
        try:
            # A connection may have gone stale since the last job, so every job makes its own.
            units = mesh.discover(host, connect)
            if report := job(units, self.note_from_thread):
                self.note_from_thread(report.rstrip())
            states = {unit.ip: unit.status() for unit in units}
            problems = mesh.problems(units)
            self.call_from_thread(self.finish, units, states, problems)
        except LoginError as e:
            self.call_from_thread(self.rejected, str(e))
        except ERRORS as e:
            self.call_from_thread(self.failed, str(e))
        finally:
            for unit in units:
                unit.deco.close()
            self.call_from_thread(self.set_busy, False)

    def finish(self, units: list[Unit], states: dict[str, Status], problems: list[Problem]) -> None:
        self.states, self.problems = states, problems
        self.show_units(units)
        self.note("Done.")

    def rejected(self, text: str) -> None:
        # Ten rejected logins lock a unit for two hours, so the password is not tried again.
        self.connect = None
        self.failed(text)
        self.busy = False
        self.action_sign_in(f"{text}. Ten rejected logins lock a Deco for two hours.")

    def failed(self, text: str) -> None:
        self.note(f"Failed: {text}")
        self.notify(text, title="That did not work", severity="error", timeout=10, markup=False)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.query_one("#units", DataTable).loading = busy
        for button in self.query("#actions Button").results(Button):
            button.disabled = busy

    def note(self, text: str) -> None:
        self.query_one("#log", RichLog).write(text)

    def note_from_thread(self, text: str) -> None:
        self.call_from_thread(self.note, text)

    def show_units(self, units: list[Unit]) -> None:
        table = self.query_one("#units", DataTable)
        table.clear()
        for unit in units:
            state = self.states[unit.ip]
            cells = [unit.ip, view.role(unit), view.device(unit), view.watcher(state)]
            cells += [view.uplink(state), view.radios(state, "iot"), view.radios(state, "guest")]
            table.add_row(*map(Text.from_markup, cells), key=unit.ip)
        table.border_subtitle = f"{len(units)} Decos" if units else "not connected"


def pick(units: list[Unit], ip: str) -> Unit:
    for unit in units:
        if unit.ip == ip:
            return unit
    raise DecoError(f"{ip} is no longer in the mesh")


def refuse_fatal(units: list[Unit]) -> None:
    for problem in mesh.problems(units):
        if problem.fatal:
            raise DecoError(f"{problem.unit.ip}: {problem.text}")


def describe(plan: Plan) -> str:
    return " and ".join(f"{NAMES[name]} on VLAN {vid}" for name, vid in plan.tagged.items())


def switch_ports(plan: Plan) -> Table:
    """Show how the switch ports to the router and to wired Decos have to be set."""
    table = Table(box=None, header_style="bold", padding=(0, 3, 0, 0))
    for column in ("Network", "VLAN", "Port to the router", "Ports to wired Decos"):
        table.add_column(column)
    untagged = f"untagged, PVID {plan.main}"
    table.add_row("Main", str(plan.main), untagged, untagged)
    for name, vid in plan.tagged.items():
        table.add_row(NAMES[name], str(vid), "tagged", "tagged")
    table.caption = "Switch loop protection (spanning tree, loop detection) off on the Deco ports."
    table.caption_justify = "left"
    return table
