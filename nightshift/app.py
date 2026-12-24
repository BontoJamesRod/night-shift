"""Puts the pieces together: where data lives, and which agents a run uses."""

from __future__ import annotations

import json
import os
import random
import shutil
import time
from pathlib import Path

from .agents.prices import DEFAULT_MODEL, PRICES
from .agents.scripted import HANG_STEP_S, RuleAgent
from .core.engine import Engine, Limits
from .core.store import Store
from .shop.incidents import ALL
from .shop.shop import Shop

ROOT = Path(__file__).parent.parent
DATA = Path(os.environ.get("NIGHTSHIFT_DATA") or ROOT / "data")
RECORDINGS = ROOT / "recordings"
RESULTS = ROOT / "results"
WEB = Path(__file__).parent / "web"
PAGES = {"/", "/search", "/account", "/checkout"}
SCRIPT_PACE = 0.55          # scripted agents pause so that a person can follow the timeline
# An open model on an ordinary processor is slow, so it gets far more time. Money is not the limit.
OPEN_LIMITS = Limits(run_s=5400, step_s=2400, attempts=2, turns=10)


def engine_for(store: Store, kind: str, model: str = DEFAULT_MODEL, limits: Limits | None = None, pace: float = 0.0,
               mishap: str | None = None) -> Engine:
    if kind == "open":
        from .agents.claude import OpenModelAgent  # imported late: scripted runs do not need the API library
        return Engine(store, DATA / "shops", lambda role: OpenModelAgent(role, model), limits or OPEN_LIMITS)
    if kind == "claude":
        from .agents.claude import ClaudeAgent
        if model not in PRICES:
            raise ValueError(f"unknown model {model}")
        return Engine(store, DATA / "shops", lambda role: ClaudeAgent(role, model), limits or Limits())
    limits = limits or (Limits(step_s=HANG_STEP_S) if mishap == "hang" else Limits())
    return Engine(store, DATA / "shops", lambda role: RuleAgent(role, pace, mishap), limits)


def engine_to_resume(store: Store, run_id: str) -> Engine:
    """The same agents, model and limits the run started with."""
    run = store.run(run_id)
    settings = run["settings"]
    limits = Limits(**{k: v for k, v in settings.items() if k in Limits.__dataclass_fields__})
    return engine_for(store, run["kind"], settings.get("model", DEFAULT_MODEL), limits, settings.get("pace", 0.0), settings.get("mishap"))


def describe(run: dict) -> dict:
    return {"id": run["id"], "incident": run["incident"], "flow": run["flow"], "kind": run["kind"],
            "model": run["settings"].get("model"), "mishap": run["settings"].get("mishap"), "status": run["status"], "reason": run["reason"], "created": run["created"]}


def incident_cards() -> list[dict]:
    return [{"id": i.id, "title": i.title, "difficulty": i.difficulty, "alert": i.alert, "detail": i.detail} for i in ALL]


class ShopClosed(RuntimeError):
    pass


def visit_shop(run: dict, page: str) -> dict:
    """Open one page of a run's shop, as a customer would."""
    folder = DATA / "shops" / run["id"]
    if not (folder / "observed.json").exists():
        raise ShopClosed("The shop is not open yet.")
    if run["status"] == "applying":
        raise ShopClosed("The shop is being repaired.")
    shop, rng = Shop(folder), random.Random()
    args = {"/search": {"q": "moss"}, "/account": {"customer": rng.randrange(1, 2500)},
            "/checkout": {"customer": rng.randrange(1, 2500), "product": rng.randint(1, 12)}}.get(page, {})
    reply = shop.request(page, rng, **args)
    shop.close()
    return {"status": reply.status, "ms": round(reply.ms), "body": reply.body}


def record(store: Store, run_id: str, folder: Path = RECORDINGS, **extra) -> Path:
    """Save a run's history as a file that can be replayed with no key and no database."""
    folder.mkdir(exist_ok=True)
    path = folder / f"{run_id}.json"
    path.write_text(json.dumps({**describe(store.run(run_id)), **extra, "events": store.events(run_id)}, ensure_ascii=False), "utf-8")
    return path


def clean(store: Store, older_than_s: float) -> int:
    """Delete old runs and their sandboxes. Runs being worked on are left alone."""
    old = store.older_than(time.time() - older_than_s)
    for run_id in old:
        store.forget(run_id)
        shutil.rmtree(DATA / "shops" / run_id, ignore_errors=True)
    return len(old)


def recordings(folder: Path = RECORDINGS) -> list[dict]:
    found = []
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text("utf-8"))
        found.append({**{k: v for k, v in data.items() if k != "events"}, "recorded": True})
    return sorted(found, key=lambda r: (r["kind"] == "scripted", r["created"]))
