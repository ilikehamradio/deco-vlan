"""The terminal interface against a made-up mesh."""

import asyncio

import pytest
from textual.widgets import Button, DataTable, Input, Static, Switch

from deco_vlan import mesh
from deco_vlan.device import LoginError
from deco_vlan.mesh import Network, Problem, Status, Unit
from deco_vlan.plan import Plan
from deco_vlan.tui import Confirm, DecoVlanApp, SignIn


class FakeDeco:
    def __init__(self, host):
        self.host = host

    def close(self):
        pass


class FakeUnit(Unit):
    def status(self):
        if not self.main:
            return Status()
        iot = Network("iot", 70, False, "eth1.2", ("ath08",), ("ath08", "eth1.70"))
        return Status(True, True, True, "active", "0.3.1", "eth1.2", (iot,))


def fake_units():
    return [
        FakeUnit(FakeDeco(f"192.0.2.{n}"), n == 1, min(n - 1, 1), "W6000", "1", "1.6.12", False)
        for n in (1, 2, 3)
    ]


@pytest.fixture
def calls(monkeypatch):
    calls = []
    monkeypatch.setattr(mesh, "discover", lambda *_: fake_units())
    monkeypatch.setattr(mesh, "problems", lambda units: [Problem(units[0], "is untested", False)])
    monkeypatch.setattr(
        mesh, "start_trial", lambda unit, *ids: calls.append(("trial", unit.ip, *ids[:2])) or "[ok]"
    )
    monkeypatch.setattr(mesh, "install", lambda _units, *ids: calls.append(("install", *ids[:2])))
    return calls


def drive(tmp_path, steps, host="192.0.2.1"):
    """Run the app without a terminal and hand it to `steps`."""

    async def main():
        app = DecoVlanApp(lambda *_: FakeDeco, tmp_path / "plan.json", host, "me@example.com")
        async with app.run_test(size=(130, 42)) as pilot:
            await pilot.pause()
            await steps(app, pilot)

    asyncio.run(main())


async def sign_in(app, pilot):
    app.screen.query_one("#password", Input).value = "secret"
    await pilot.click("#connect")
    await settle(app, pilot)


async def settle(app, pilot):
    await app.workers.wait_for_complete()
    await pilot.pause()


def test_trial_runs_on_the_selected_unit_after_a_question(tmp_path, calls):
    async def steps(app, pilot):
        await sign_in(app, pilot)
        assert app.query_one(DataTable).row_count == 3
        app.query_one(DataTable).move_cursor(row=1)
        app.query_one("#trial", Button).press()
        await pilot.pause()
        assert isinstance(app.screen, Confirm)
        assert calls == []
        await pilot.click("#yes")
        await settle(app, pilot)
        assert calls == [("trial", "192.0.2.2", 70, 80)]

    drive(tmp_path, steps)


def test_cancelled_install_does_nothing(tmp_path, calls):
    async def steps(app, pilot):
        await sign_in(app, pilot)
        app.query_one("#install", Button).press()
        await pilot.pause()
        await pilot.press("escape")
        await settle(app, pilot)
        assert calls == []

    drive(tmp_path, steps)


def test_invalid_plan_is_explained_and_not_installed(tmp_path, calls):
    async def steps(app, pilot):
        await sign_in(app, pilot)
        app.query_one("#iot-vid", Input).value = "3"
        await pilot.pause()
        assert app.query_one("#verdict", Static).has_class("bad")
        app.query_one("#install", Button).press()
        await pilot.pause()
        assert not isinstance(app.screen, Confirm)

    drive(tmp_path, steps)


def test_offline_plan_is_saved_without_credentials(tmp_path, calls):
    async def steps(app, pilot):
        app.screen.query_one("#password", Input).value = "secret"
        await pilot.press("escape")
        app.query_one("#main-vid", Input).value = "10"
        app.query_one("#guest-on", Switch).value = False
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()

    drive(tmp_path, steps)
    file = tmp_path / "plan.json"
    assert Plan.load(file) == Plan("192.0.2.1", 10, 70, None)
    assert "secret" not in file.read_text()
    assert "example.com" not in file.read_text()


def test_rejected_password_is_asked_for_again_and_not_retried(tmp_path, calls, monkeypatch):
    def reject(host, connect):
        calls.append("login")
        raise LoginError("login rejected")

    monkeypatch.setattr(mesh, "discover", reject)

    async def steps(app, pilot):
        await sign_in(app, pilot)
        assert isinstance(app.screen, SignIn)
        assert app.connect is None
        assert calls == ["login"]

    drive(tmp_path, steps)
