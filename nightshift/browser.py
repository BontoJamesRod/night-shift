"""Night Shift inside a visitor's browser, with no server at all.

The replay site loads this file in a web worker, through Pyodide (Python compiled to
WebAssembly). It is the same engine, shop, checks and approval as on a server, and only
the scripted agents are offered. handle() answers the same requests as server.py.

After every finished step the worker hands a copy of its files to the page. "Pull the
plug" ends the worker without warning, and a new one starts from the last copy.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import tarfile
import time

from .agents.scripted import MISHAPS
from .app import DATA, PAGES, SCRIPT_PACE, clean, describe, engine_for, engine_to_resume, visit_shop
from .core.flows import FLOWS
from .core.store import Store
from .shop.incidents import INCIDENTS

SAVE_AFTER = {"alert_received", "node_finished", "node_failed", "approval_requested", "fix_applied", "run_finished"}
KEEP = 8                    # runs kept in memory


class Refused(Exception):
    pass


class Browser:
    def __init__(self, tell, saved: bytes | None = None):
        """tell(kind, text_or_bytes) sends something to the page."""
        self.tell = tell
        if saved:
            with tarfile.open(fileobj=io.BytesIO(saved)) as archive:
                archive.extractall(DATA, filter="data")
        self.store = Store(DATA / "night.db")
        self.store.db.execute("UPDATE runs SET lease_until=0")      # whoever held them is gone: there is only ever one worker
        self.store.listeners.append(self._on_event)
        self.jobs: dict[str, asyncio.Task] = {}

    def _on_event(self, run_id: str, event: dict) -> None:
        self.tell("event", json.dumps({"run_id": run_id, "event": event}))
        if event["type"] in SAVE_AFTER:
            asyncio.get_running_loop().call_soon(self._save, run_id)    # after the transaction it is part of
        asyncio.get_running_loop().call_soon(self._status, run_id)

    def _status(self, run_id: str) -> None:
        run = self.store.run(run_id)
        self.tell("status", json.dumps({**describe(run), "interrupted": run_id not in self.jobs and run["status"] in ("running", "applying")}))

    def _save(self, run_id: str) -> None:
        memory = io.BytesIO()
        with tarfile.open(fileobj=memory, mode="w") as archive:
            archive.add(DATA / "night.db", "night.db")
            if (DATA / "shops" / run_id / "observed.json").exists():
                archive.add(DATA / "shops" / run_id, f"shops/{run_id}")
        self.tell("saved", memory.getvalue())

    def _start(self, run_id: str, job) -> None:
        async def guarded():
            try:
                await job
            except Exception as error:
                self.store.event(run_id, "note", text=f"The run stopped: {error}")
            finally:
                self.jobs.pop(run_id, None)
                self._status(run_id)
        self.jobs[run_id] = asyncio.ensure_future(guarded())

    def handle(self, path: str, body: str) -> str:
        """Answer one request. Returns JSON, with an "error" if it was refused."""
        try:
            return json.dumps(self._answer(path, json.loads(body)))
        except (Refused, PermissionError, RuntimeError) as error:
            return json.dumps({"error": str(error)})
        except KeyError:
            return json.dumps({"error": "That run is no longer in memory."})

    def _answer(self, path: str, data: dict) -> dict | list:
        if path == "api/runs":
            incident, flow, mishap = data.get("incident"), data.get("flow"), data.get("mishap")
            if incident not in INCIDENTS or flow not in FLOWS or (mishap and (mishap not in MISHAPS or flow != "team")):
                raise Refused("Unknown incident or team.")
            if self.jobs:
                raise Refused("One run at a time in the browser. Wait for this one to finish.")
            for old in self.store.runs()[KEEP - 1:]:
                clean(self.store, time.time() - old["created"])
            engine = engine_for(self.store, "scripted", pace=SCRIPT_PACE, mishap=mishap)
            run_id = engine.create(incident, flow, "scripted", pace=SCRIPT_PACE, **({"mishap": mishap} if mishap else {}))
            self._start(run_id, engine.run(run_id))
            return describe(self.store.run(run_id))
        found = re.fullmatch(r"api/runs/([a-z0-9-]+)/(history|decision|resume|visit)", path)
        if not found:
            raise Refused("No such request.")
        run_id, what = found.groups()
        run = self.store.run(run_id)
        if what == "history":
            return {**describe(run), "events": self.store.events(run_id)}
        if what == "visit":
            if data.get("path") not in PAGES:
                raise Refused("The shop has no such page.")
            return visit_shop(run, data["path"])
        if run_id in self.jobs:
            raise Refused("This run is already being worked on.")
        engine = engine_to_resume(self.store, run_id)
        if what == "resume":
            self._start(run_id, engine.run(run_id))
        else:
            if run["status"] != "awaiting_approval" or data.get("code") != run["proposal"]["code"] or not isinstance(data.get("approve"), bool):
                raise Refused("This proposal is no longer waiting for a decision.")
            self._start(run_id, engine.decide(run_id, data["approve"], "the person at the keyboard", data["code"]))
        return {"ok": True}
