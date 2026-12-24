"""Durable state in one SQLite file. If it is not in here, it did not happen.

events       append-only history. The interface and replays are drawn from this alone.
steps        the accepted output of each finished node, so it is never run twice.
transcripts  an unfinished agent's conversation, saved after every turn.
spend        one row per model call, written before the call is sent.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, incident TEXT, flow TEXT, kind TEXT, settings TEXT, status TEXT,
    reason TEXT, created REAL, active_s REAL DEFAULT 0, lease_owner TEXT, lease_until REAL DEFAULT 0, decision TEXT, proposal TEXT, visitor TEXT);
CREATE TABLE IF NOT EXISTS events(run_id TEXT, seq INTEGER, at REAL, type TEXT, node TEXT, data TEXT, PRIMARY KEY(run_id, seq));
CREATE TABLE IF NOT EXISTS steps(run_id TEXT, node TEXT, ok INTEGER, output TEXT, seen TEXT, finished REAL, PRIMARY KEY(run_id, node));
CREATE TABLE IF NOT EXISTS transcripts(run_id TEXT, node TEXT, data TEXT, PRIMARY KEY(run_id, node));
CREATE TABLE IF NOT EXISTS spend(id INTEGER PRIMARY KEY, run_id TEXT, node TEXT, reserved REAL, actual REAL, usage TEXT);
"""
LEASE_SECONDS = 6


class RunBusy(RuntimeError):
    pass


class Store:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        # One plain file in the browser, so that copying it is a complete backup.
        self.db.execute(f"PRAGMA journal_mode={'DELETE' if sys.platform == 'emscripten' else 'WAL'}")
        self.db.executescript(SCHEMA)
        if "visitor" not in {row["name"] for row in self.db.execute("PRAGMA table_info(runs)")}:
            self.db.execute("ALTER TABLE runs ADD COLUMN visitor TEXT")         # databases made before public mode
        self.listeners: list = []

    @contextmanager
    def together(self):
        """Everything written inside this block is saved, or none of it is."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # ---- runs ----

    def create_run(self, incident: str, flow: str, kind: str, settings: dict, visitor: str | None = None) -> str:
        run_id = f"{incident}-{uuid.uuid4().hex[:8]}"
        self.db.execute("INSERT INTO runs(id,incident,flow,kind,settings,status,created,visitor) VALUES(?,?,?,?,?,?,?,?)",
                        (run_id, incident, flow, kind, json.dumps(settings), "running", time.time(), visitor))
        return run_id

    def run(self, run_id: str) -> dict:
        row = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise KeyError(run_id)
        data = dict(row)
        for name in ("settings", "decision", "proposal"):
            data[name] = json.loads(data[name]) if data[name] else None
        return data

    def runs(self, visitor: str | None = None) -> list[dict]:
        """The newest 200 runs, or only those one visitor started."""
        ids = [r[0] for r in self.db.execute("SELECT id FROM runs WHERE ?1 IS NULL OR visitor=?1 ORDER BY created DESC LIMIT 200", (visitor,))]
        return [self.run(i) for i in ids]

    def started_since(self, when: float, visitor: str | None = None) -> int:
        return self.db.execute("SELECT count(*) FROM runs WHERE created>=?1 AND (?2 IS NULL OR visitor=?2)", (when, visitor)).fetchone()[0]

    def older_than(self, when: float) -> list[str]:
        """Runs created before a moment that nobody is working on."""
        return [r[0] for r in self.db.execute("SELECT id FROM runs WHERE created<? AND lease_until<?", (when, time.time()))]

    def forget(self, run_id: str) -> None:
        with self.together():
            for table in ("events", "steps", "transcripts", "spend"):
                self.db.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))      # noqa: S608 - fixed names
            self.db.execute("DELETE FROM runs WHERE id=?", (run_id,))

    def update_run(self, run_id: str, **values) -> None:
        names = ", ".join(f"{name}=?" for name in values)
        packed = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in values.values()]
        self.db.execute(f"UPDATE runs SET {names} WHERE id=?", (*packed, run_id))        # noqa: S608 - names come from code

    def record_decision(self, run_id: str, decision: dict) -> bool:
        """The first decision wins. A second click, or a second person, changes nothing."""
        return self.db.execute("UPDATE runs SET decision=? WHERE id=? AND decision IS NULL AND status='awaiting_approval'",
                               (json.dumps(decision), run_id)).rowcount == 1

    # ---- lease: only one worker may hold a run, even within one process ----

    def take_lease(self, run_id: str) -> str:
        """Returns a token that proves who holds the run."""
        token, now = f"{os.getpid()}-{uuid.uuid4().hex[:8]}", time.time()
        got = self.db.execute("UPDATE runs SET lease_owner=?, lease_until=? WHERE id=? AND lease_until<?",
                              (token, now + LEASE_SECONDS, run_id, now)).rowcount
        if not got:
            raise RunBusy("This run is already being worked on.")
        return token

    def keep_lease(self, run_id: str, token: str, added_s: float) -> bool:
        """False means someone else took over, for example while this computer was asleep."""
        return self.db.execute("UPDATE runs SET lease_until=?, active_s=active_s+? WHERE id=? AND lease_owner=?",
                               (time.time() + LEASE_SECONDS, added_s, run_id, token)).rowcount == 1

    def drop_lease(self, run_id: str, token: str) -> None:
        self.db.execute("UPDATE runs SET lease_until=0 WHERE id=? AND lease_owner=?", (run_id, token))

    def is_interrupted(self, run: dict) -> bool:
        return run["status"] in ("running", "applying") and run["lease_until"] < time.time()

    # ---- events ----

    def event(self, run_id: str, type: str, node: str | None = None, **data) -> dict:
        at = time.time()
        seq = self.db.execute("INSERT INTO events SELECT ?, coalesce(max(seq),0)+1, ?, ?, ?, ? FROM events WHERE run_id=? RETURNING seq",
                              (run_id, at, type, node, json.dumps(data), run_id)).fetchone()[0]
        event = {"seq": seq, "at": at, "type": type, "node": node, "data": data}
        for listener in self.listeners:
            listener(run_id, event)
        return event

    def events(self, run_id: str, after: int = 0) -> list[dict]:
        rows = self.db.execute("SELECT seq,at,type,node,data FROM events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, after))
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    # ---- finished steps and saved conversations ----

    def save_step(self, run_id: str, node: str, ok: bool, output: dict | None, seen: set[str]) -> None:
        self.db.execute("INSERT INTO steps VALUES(?,?,?,?,?,?)", (run_id, node, int(ok), json.dumps(output), json.dumps(sorted(seen)), time.time()))
        self.db.execute("DELETE FROM transcripts WHERE run_id=? AND node=?", (run_id, node))

    def steps(self, run_id: str) -> dict[str, dict]:
        rows = self.db.execute("SELECT * FROM steps WHERE run_id=? ORDER BY finished, rowid", (run_id,))
        return {r["node"]: {"ok": bool(r["ok"]), "output": json.loads(r["output"]), "seen": set(json.loads(r["seen"]))} for r in rows}

    def save_transcript(self, run_id: str, node: str, data: dict) -> None:
        self.db.execute("INSERT INTO transcripts VALUES(?,?,?) ON CONFLICT DO UPDATE SET data=excluded.data", (run_id, node, json.dumps(data)))

    def transcript(self, run_id: str, node: str) -> dict | None:
        row = self.db.execute("SELECT data FROM transcripts WHERE run_id=? AND node=?", (run_id, node)).fetchone()
        return json.loads(row[0]) if row else None

    def clear_transcript(self, run_id: str, node: str) -> None:
        self.db.execute("DELETE FROM transcripts WHERE run_id=? AND node=?", (run_id, node))


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    """A spending cap that holds with agents running in parallel.

    The most a call could cost is set aside before it is sent, and replaced by the real
    cost when it returns. If the process dies or the call times out in between, the
    amount set aside keeps counting, because the call may well have been billed.
    """

    def __init__(self, store: Store, run_id: str, cap_usd: float):
        self.store, self.run_id, self.cap = store, run_id, cap_usd

    def used(self) -> float:
        return self.store.db.execute("SELECT coalesce(sum(coalesce(actual, reserved)),0) FROM spend WHERE run_id=?", (self.run_id,)).fetchone()[0]

    def confirmed(self) -> float:
        return self.store.db.execute("SELECT coalesce(sum(actual),0) FROM spend WHERE run_id=?", (self.run_id,)).fetchone()[0]

    def reserve(self, node: str, most_usd: float) -> int:
        used = self.used()
        if used + most_usd > self.cap:
            raise BudgetExceeded(f"next call could cost ${most_usd:.3f}, with ${used:.3f} of the ${self.cap:.2f} cap already used or set aside")
        return self.store.db.execute("INSERT INTO spend(run_id,node,reserved) VALUES(?,?,?)", (self.run_id, node, most_usd)).lastrowid

    def settle(self, reservation: int, actual_usd: float, usage: dict) -> None:
        self.store.db.execute("UPDATE spend SET actual=?, usage=? WHERE id=?", (actual_usd, json.dumps(usage), reservation))
