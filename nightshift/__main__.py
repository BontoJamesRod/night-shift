"""python -m nightshift <command>. Run with no command to see them all."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
import zipfile
from pathlib import Path

from .agents.claude import key_is_set
from .agents.prices import DEFAULT_MODEL, PRICES
from .agents.scripted import MISHAPS
from .app import DATA, RECORDINGS, RESULTS, ROOT, WEB, clean, engine_for, engine_to_resume, incident_cards, record, recordings
from .core.store import RunBusy, Store
from .shop.incidents import INCIDENTS


def main() -> None:
    parser = argparse.ArgumentParser(prog="nightshift", description="An agent orchestrator for a sandbox shop.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="open the interface at http://localhost:8017")
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8017)))
    serve.add_argument("--public", action="store_true", default=os.environ.get("NIGHTSHIFT_PUBLIC") == "1",
                       help="accept visitors from the internet: scripted agents only, separate visitors, rate limits")
    serve.add_argument("--allow-host", action="append", metavar="NAME", help="a host name to answer to in public mode, such as demo.example.com")
    run = commands.add_parser("run", help="run one incident in the terminal")
    run.add_argument("incident", choices=INCIDENTS)
    run.add_argument("--flow", choices=["team", "single"], default="team")
    run.add_argument("--claude", action="store_true", help="use Claude (costs money); the default is scripted agents")
    run.add_argument("--open", metavar="MODEL", help="use an open model served by Ollama on this computer, such as qwen3.5:9b")
    run.add_argument("--model", choices=PRICES, default=DEFAULT_MODEL)
    run.add_argument("--mishap", choices=MISHAPS, help="make one scripted agent misbehave")
    commands.add_parser("list", help="show the runs on this computer")
    for word in ("approve", "reject"):
        commands.add_parser(word, help=f"{word} the fix a run is proposing").add_argument("run_id")
    resume = commands.add_parser("resume", help="carry on with an interrupted run")
    resume.add_argument("run_id")
    tidy = commands.add_parser("clean", help="delete old runs and their sandboxes")
    tidy.add_argument("--days", type=float, default=7, help="delete runs older than this (default 7)")
    save = commands.add_parser("record", help="save a run as a recording that anyone can replay")
    save.add_argument("run_id")
    commands.add_parser("site", help="build a static replay site in ./site")
    exp = commands.add_parser("experiment", help="one agent against the team")
    exp.add_argument("action", choices=["estimate", "run", "report", "collect"])
    exp.add_argument("--model", choices=PRICES, default=DEFAULT_MODEL)
    exp.add_argument("--open", metavar="MODEL", help="use an open model served by Ollama instead: free, but slow")
    exp.add_argument("--runs", type=int, default=3)
    exp.add_argument("--incidents", nargs="*", choices=list(INCIDENTS), default=list(INCIDENTS))
    exp.add_argument("--repeat", type=int, help="run only this repeat, counting from 0, so that machines can share the work")
    exp.add_argument("--folder", type=Path, help="for collect: where the other machines' results were downloaded")
    exp.add_argument("--max-usd", type=float, help="stop starting new runs once this much is spent (required for run)")
    args = parser.parse_args()
    try:
        _do(args)
    except KeyError as error:
        sys.exit(f"There is no run called {error.args[0]}. See: python -m nightshift list")
    except (RunBusy, PermissionError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit("\nStopped. Finished steps are saved: python -m nightshift list")


def _do(args) -> None:
    if args.command == "serve":
        from .server import serve
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        hosts = args.allow_host or [h for h in os.environ.get("NIGHTSHIFT_HOSTS", "").split(",") if h]
        if args.public and not hosts:
            sys.exit("Public mode needs the host name visitors will use: --allow-host demo.example.com, or NIGHTSHIFT_HOSTS.")
        serve(args.port, args.public, hosts)
    elif args.command == "run":
        if args.claude and not key_is_set():
            sys.exit("ANTHROPIC_API_KEY is not set.")
        store = Store(DATA / "night.db")
        store.listeners.append(_print_event)
        if args.mishap and (args.claude or args.open or args.flow != "team"):
            sys.exit("--mishap works with the scripted team only.")
        kind = "open" if args.open else "claude" if args.claude else "scripted"
        model = args.open or args.model
        engine = engine_for(store, kind, model, mishap=args.mishap)
        extra = {"model": model} if kind != "scripted" else {"mishap": args.mishap} if args.mishap else {}
        run_id = engine.create(args.incident, args.flow, kind, **extra)
        _finish(asyncio.run(engine.run(run_id)))
    elif args.command == "resume":
        store = Store(DATA / "night.db")
        store.listeners.append(_print_event)
        _finish(asyncio.run(engine_to_resume(store, args.run_id).run(args.run_id)))
    elif args.command in ("approve", "reject"):
        store = Store(DATA / "night.db")
        store.listeners.append(_print_event)
        proposal = store.run(args.run_id)["proposal"] or {"code": ""}
        _finish(asyncio.run(engine_to_resume(store, args.run_id).decide(args.run_id, args.command == "approve", "the person at the terminal", proposal["code"])))
    elif args.command == "list":
        store = Store(DATA / "night.db")
        for r in store.runs():
            print(f"{r['id']:34}{r['flow']:8}{r['kind']:10}{'interrupted' if store.is_interrupted(r) else r['status'].replace('_', ' ')}")
    elif args.command == "clean":
        print(f"Deleted {clean(Store(DATA / 'night.db'), args.days * 86400)} runs.")
    elif args.command == "record":
        print(record(Store(DATA / "night.db"), args.run_id))
    elif args.command == "site":
        build_site()
    else:
        from . import experiment
        experiment.command(args)


def build_site() -> None:
    site = ROOT / "site"
    shutil.rmtree(site, ignore_errors=True)
    shutil.copytree(WEB, site)
    page = (site / "index.html").read_text("utf-8")
    (site / "index.html").write_text(page.replace('data-mode="live"', 'data-mode="replay"'), "utf-8")
    shutil.copytree(RECORDINGS, site / "recordings")
    (site / "state.json").write_text(json.dumps({"live": False, "models": [], "mishaps": {k: v[0] for k, v in MISHAPS.items()}, "incidents": incident_cards(), "runs": [],
                                                 "recordings": recordings()}), "utf-8")
    results = RESULTS / "experiment.json"
    (site / "experiment.json").write_text(results.read_text("utf-8") if results.exists() else "null", "utf-8")
    with zipfile.ZipFile(site / "project.zip", "w", zipfile.ZIP_DEFLATED) as archive:      # what browser.py needs
        package = ROOT / "nightshift"
        for path in sorted([*package.glob("*.py"), *(p for part in ("agents", "core", "shop") for p in (package / part).rglob("*.py"))]):
            archive.write(path, path.relative_to(ROOT))
    print(f"{site} is ready. Any static host can serve it.")


def _print_event(run_id: str, event: dict) -> None:
    if event["type"] in ("report", "node_added"):
        return
    detail = {k: v for k, v in event["data"].items() if k != "output"}
    print(f"{event['node'] or '':10} {event['type']:18} {json.dumps(detail, ensure_ascii=False)[:150]}")


def _finish(run: dict) -> None:
    print(f"\n{run['id']}: {run['status'].replace('_', ' ')}. {run['reason'] or ''}")
    if run["status"] == "awaiting_approval":
        print(f"Proposed: {', '.join(run['proposal']['fixes'])}. Nothing has changed. Next: python -m nightshift approve {run['id']} (or reject).")


if __name__ == "__main__":
    main()
