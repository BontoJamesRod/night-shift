"""One agent against the team, on the same incidents.

Both sides get the same model, background text, tools, evidence checks, spending cap and
time limit. Runs stop at the proposal: nothing is approved automatically. Answers are
scored by code against the key in incidents.py. Every finished run is appended to a file
straight away, so an interrupted experiment carries on where it stopped.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import shutil
import statistics
import sys
from datetime import date
from pathlib import Path

from .agents.claude import key_is_set
from .app import DATA, OPEN_LIMITS, RECORDINGS, RESULTS, engine_for, record
from .core.engine import Limits
from .core.store import Budget, Store
from .shop.incidents import INCIDENTS

# First guesses, used only until a pilot has measured something. Tokens per run:
# (cache writes, cache reads, output). Labelled as guesses wherever they are shown.
GUESS = {"single": (30_000, 200_000, 7_000), "team": (75_000, 220_000, 19_000)}
AT_ONCE = 2


def score(run: dict, events: list[dict]) -> dict:
    incident = INCIDENTS[run["incident"]]
    report = next((e["data"] for e in reversed(events) if e["type"] == "report"), None)
    causes = {c["id"] for c in report["causes"]} if report else set()
    fixes = {f["id"] for f in report["fixes"]} if report else set()
    return {"correct": causes == incident.causes, "partly": causes != incident.causes and bool(causes & incident.causes),
            "fix_correct": bool(causes) and fixes in [set(f) for f in incident.fixes], "causes": sorted(causes),
            "fixes": sorted(fixes), "review": report["review"] if report else None, "stopped": run["reason"]}


def before_review(incident: str, events: list[dict]) -> dict:
    """Whether the team's lead was right before the reviewer spoke. None if there was no first answer."""
    first = next((e["data"]["output"] for e in events if e["type"] == "node_finished" and e["node"] == "diagnose"), None)
    return {"first_correct": set(first["causes"]) == INCIDENTS[incident].causes if first else None}


def _path(model: str):
    return RESULTS / f"runs-{model.replace(':', '-')}.jsonl"        # Windows forbids colons in file names


def load(model: str) -> list[dict]:
    path = _path(model)
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []


def estimate(model: str, incidents: list[str], repeats: int) -> tuple[float, str]:
    from .agents.prices import cost
    measured = load(model)
    total, basis = 0.0, []
    for flow in ("single", "team"):
        costs = [r["usd"] for r in measured if r["flow"] == flow]
        if costs:
            each = statistics.mean(costs)
            basis.append(f"{flow}: ${each:.3f} a run, measured over {len(costs)}")
        else:
            write, read, out = GUESS[flow]
            each = cost(model, {"input": 0, "cache_write": write, "cache_read": read, "output": out})
            basis.append(f"{flow}: ${each:.3f} a run, a guess")
        done = {(r["incident"], r["repeat"]) for r in measured if r["flow"] == flow}
        total += each * sum((i, n) not in done for i in incidents for n in range(repeats))
    return total, "; ".join(basis)


async def run_all(model: str, incidents: list[str], repeats: int, max_usd: float, kind: str = "claude", only: int | None = None) -> None:
    RESULTS.mkdir(exist_ok=True)
    store = Store(DATA / "night.db")
    finished = {(r["incident"], r["flow"], r["repeat"]) for r in load(model)}
    jobs = [(i, f, n) for n in ([only] if only is not None else range(repeats)) for i in incidents for f in ("single", "team") if (i, f, n) not in finished]
    random.Random(5 + (only or 0)).shuffle(jobs)          # so neither side always runs at a busier time
    spent, limits, gate = 0.0, OPEN_LIMITS if kind == "open" else Limits(), asyncio.Semaphore(1 if kind == "open" else AT_ONCE)
    refused: list[str] = []
    set_aside = 0.0

    async def one(incident, flow, repeat):
        nonlocal spent, set_aside
        async with gate:
            if refused or spent + set_aside + limits.cap_usd > max_usd:
                refused.append(refused[0] if refused else f"the ${max_usd:.2f} limit leaves no room for another run")
                return
            set_aside += limits.cap_usd
            engine = engine_for(store, kind, model, limits)
            run_id = engine.create(incident, flow, kind, model=model, experiment=True)
            try:
                run = await engine.run(run_id)
            finally:
                set_aside -= limits.cap_usd
            events = store.events(run_id)
            budget = Budget(store, run_id, 0)
            spent += budget.used()
            if any(e["type"] == "node_failed" and "API" in e["data"]["reason"] for e in events):
                refused.append(run["reason"] or "the API refused a request")     # not a fair result, so not recorded
                return
            if kind != "scripted" and not any(e["type"] == "model_call" for e in events):
                refused.append("no model ever answered, so there is nothing to score")
                return
            times = {e["type"]: e["at"] for e in events}
            row = {"run_id": run_id, "incident": incident, "flow": flow, "repeat": repeat, "model": model, "date": date.today().isoformat(),
                   "usd": round(budget.confirmed(), 5), "usd_unconfirmed": round(budget.used() - budget.confirmed(), 5),
                   "seconds": round(times["report"] - times["alert_received"], 1),
                   "tokens_in": sum(e["data"][k] for e in events if e["type"] == "model_call" for k in ("input", "cache_write", "cache_read")),
                   "tokens_out": sum(e["data"]["output"] for e in events if e["type"] == "model_call"),
                   "rejected": sum(e["type"] in ("output_rejected", "submission_returned") for e in events),
                   "model_calls": sum(e["type"] == "model_call" for e in events), "tool_calls": sum(e["type"] == "tool_called" for e in events),
                   **score(run, events), **(before_review(incident, events) if flow == "team" else {})}
            with open(_path(model), "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            if repeat == 0:
                record(store, run_id, RECORDINGS, correct=row["correct"])
            verdict = "correct" if row["correct"] else "WRONG " + ", ".join(row["causes"])
            print(f"{incident:18}{flow:7} run {repeat + 1}: {verdict:28} {row['seconds']:6.1f} s  ${row['usd']:.3f}   total ${spent:.2f}", flush=True)

    await asyncio.gather(*(one(*job) for job in jobs))
    if refused:
        print(f"\nStopped early: {refused[0]}. Run the same command again to carry on.")


def collect(model: str, folder: Path) -> int:
    """Bring together the results of several machines. A run already here is not added twice."""
    rows = {(r["incident"], r["flow"], r["repeat"]): r for r in load(model)}
    for path in sorted(folder.rglob(_path(model).name)):
        for line in path.read_text("utf-8").splitlines():
            row = json.loads(line)
            rows.setdefault((row["incident"], row["flow"], row["repeat"]), row)
            recorded = next(folder.rglob(f"{row['run_id']}.json"), None)
            if recorded:
                shutil.copy(recorded, RECORDINGS / recorded.name)
    _path(model).write_text("".join(json.dumps(rows[key]) + "\n" for key in sorted(rows)), "utf-8")
    return len(rows)


def wilson(good: int, total: int) -> tuple[float, float]:
    """95% interval for a success rate. Honest about how little a few runs can show."""
    if not total:
        return 0.0, 1.0
    z, p = 1.96, good / total
    middle, spread = p + z * z / (2 * total), z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return (middle - spread) / (1 + z * z / total), (middle + spread) / (1 + z * z / total)


def summarise(rows: list[dict]) -> dict:
    def side(chosen):
        good = sum(r["correct"] for r in chosen)
        low, high = wilson(good, len(chosen))
        return {"runs": len(chosen), "correct": good, "low_pct": round(100 * low), "high_pct": round(100 * high),
                "partly": sum(r["partly"] for r in chosen), "fix_correct": sum(r["fix_correct"] for r in chosen),
                "median_s": round(statistics.median(r["seconds"] for r in chosen), 1), "mean_usd": round(statistics.mean(r["usd"] for r in chosen), 4),
                "mean_tokens": round(statistics.mean(r.get("tokens_in", 0) + r.get("tokens_out", 0) for r in chosen))}
    table = []
    for incident in INCIDENTS.values():
        sides = {f: [r for r in rows if r["incident"] == incident.id and r["flow"] == f] for f in ("single", "team")}
        if all(sides.values()):
            entry = {"incident": incident.id, "title": incident.title, "difficulty": incident.difficulty, **{f: side(r) for f, r in sides.items()}}
            a, b = (entry[f]["correct"] / entry[f]["runs"] for f in ("single", "team"))
            paid = any(entry[f]["mean_usd"] for f in ("single", "team"))
            price, unit = ("mean_usd", "cost") if paid else ("median_s", "time")       # an open model has no bill, so time decides
            cheaper = "single" if entry["single"][price] < entry["team"][price] else "team"
            entry["better"] = "team" if b > a else "single" if a > b else f"{cheaper}, on {unit}"
            table.append(entry)
    used = {t["incident"] for t in table}
    rows = [r for r in rows if r["incident"] in used]
    team = [r for r in rows if r["flow"] == "team" and "first_correct" in r]
    single = {(r["incident"], r["repeat"]): r["correct"] for r in rows if r["flow"] == "single"}
    pairs = [(single[r["incident"], r["repeat"]], r["correct"]) for r in rows if r["flow"] == "team" and (r["incident"], r["repeat"]) in single]
    return {"reviewer": {"runs": len(team), "right_before": sum(bool(r["first_correct"]) for r in team), "right_after": sum(r["correct"] for r in team),
                         "repaired": sum(r["correct"] and not r["first_correct"] for r in team),
                         "spoiled": sum(bool(r["first_correct"]) and not r["correct"] for r in team)} if team else None,
            "pairs": {"both": pairs.count((True, True)), "only_single": pairs.count((True, False)),
                      "only_team": pairs.count((False, True)), "neither": pairs.count((False, False))},
            "models": sorted({r["model"] for r in rows}), "dates": sorted({r["date"] for r in rows}), "incidents": table,
            "complete": len(table) == len(INCIDENTS) and all(t[f]["runs"] >= 3 for t in table for f in ("single", "team")),
            "total": {f: side([r for r in rows if r["flow"] == f]) for f in ("single", "team")} if rows else None}


def write_summary(model: str) -> dict:
    summary = summarise(load(model))
    (RESULTS / "experiment.json").write_text(json.dumps(summary, indent=1), "utf-8")
    return summary


def command(args) -> None:
    if args.open:
        args.model = args.open
        if args.action == "run":
            asyncio.run(run_all(args.open, args.incidents, args.runs, math.inf, "open", args.repeat))
            return
    if args.action == "collect":
        print(f"{collect(args.model, args.folder)} runs collected.")
    usd, basis = estimate(args.model, args.incidents, args.runs)
    if args.action == "estimate":
        print(f"{args.model}, {len(args.incidents)} incidents, {args.runs} runs a side.\nStill to run: about ${usd:.2f} ({basis}).")
    elif args.action == "run":
        if not key_is_set():
            sys.exit("ANTHROPIC_API_KEY is not set.")
        if args.max_usd is None:
            sys.exit(f"This is estimated at ${usd:.2f} ({basis}). Add --max-usd to set the most you are willing to spend.")
        print(f"Estimated ${usd:.2f}, limit ${args.max_usd:.2f}\n")
        asyncio.run(run_all(args.model, args.incidents, args.runs, args.max_usd))
        write_summary(args.model)
    else:
        rows = load(args.model)
        if not rows:
            sys.exit("Nothing has been run for this model yet, so there is nothing to report.")
        s = write_summary(args.model)
        for t in s["incidents"]:
            print(f"{t['title']:20} single {t['single']['correct']}/{t['single']['runs']}  team {t['team']['correct']}/{t['team']['runs']}  better: {t['better']}")
        print(json.dumps(s["total"], indent=1))
