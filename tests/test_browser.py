"""The version that runs in a visitor's browser, tested here without one."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from nightshift import app, browser
from nightshift.core import engine, store


@pytest.fixture
def page(tmp_path, monkeypatch):
    """Opens a worker on its own empty folder, as each new web worker gets one."""
    monkeypatch.setattr(browser, "SCRIPT_PACE", 0)
    for module in (engine, store):               # take the same paths as in a browser: no threads, one plain database file
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="emscripten"))
    made = []

    def open_worker(saved=None):
        folder = tmp_path / f"worker{len(made)}"
        folder.mkdir()
        monkeypatch.setattr(app, "DATA", folder)
        monkeypatch.setattr(browser, "DATA", folder)
        sent = []
        worker = browser.Browser(lambda kind, value: sent.append((kind, value)), saved)
        made.append(worker)
        return worker, sent
    yield open_worker
    for worker in made:
        worker.store.db.close()


def ask(worker, path, /, **body):
    return json.loads(worker.handle(path, json.dumps(body)))


async def settle(worker):
    while worker.jobs:
        await asyncio.wait(list(worker.jobs.values()), timeout=30)
    await asyncio.sleep(0)


def test_break_approve_and_repair(page):
    async def go():
        worker, sent = page()
        run = ask(worker, "api/runs", incident="payments-down", flow="team")
        assert "One run at a time" in ask(worker, "api/runs", incident="disk-full", flow="team")["error"]
        await settle(worker)
        past = ask(worker, f"api/runs/{run['id']}/history")
        assert past["status"] == "awaiting_approval"
        assert ask(worker, f"api/runs/{run['id']}/visit", path="/checkout")["status"] == 502
        assert "no longer waiting" in ask(worker, f"api/runs/{run['id']}/decision", approve=True, code="wrong")["error"]
        code = worker.store.run(run["id"])["proposal"]["code"]
        assert ask(worker, f"api/runs/{run['id']}/decision", approve=True, code=code) == {"ok": True}
        await settle(worker)
        assert ask(worker, f"api/runs/{run['id']}/visit", path="/checkout")["status"] == 200
        assert {"event", "status", "saved"} == {kind for kind, _ in sent}
    asyncio.run(go())


def test_every_saved_copy_can_be_resumed_without_repeating_work(page):
    async def go():
        worker, sent = page()
        run = ask(worker, "api/runs", incident="bad-deploy", flow="team")
        await settle(worker)
        copies = [value for kind, value in sent if kind == "saved"]
        assert len(copies) >= 5
        for copy in copies[1:-1]:
            again, _ = page(copy)
            before = {e["node"] for e in again.store.events(run["id"]) if e["type"] == "node_finished"}
            count = len(again.store.events(run["id"]))
            ask(again, f"api/runs/{run['id']}/resume")
            await settle(again)
            assert again.store.run(run["id"])["status"] == "awaiting_approval"
            repeated = {e.get("node") for e in again.store.events(run["id"])[count:] if e["type"] == "node_started"} & before
            assert not repeated
    asyncio.run(go())


@pytest.mark.parametrize("path, body", [
    ("api/runs", {"incident": "nope", "flow": "team"}),
    ("api/runs", {"incident": "bad-deploy", "flow": "team", "mishap": "nope"}),
    ("api/runs/none/history", {}),
    ("api/secrets", {}),
])
def test_bad_requests_are_refused(page, path, body):
    worker, _ = page()
    assert "error" in ask(worker, path, **body)
