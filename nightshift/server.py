"""The web server.

By default it answers this computer only. Public mode is for putting the demo online:
Claude is switched off even if a key is present, each visitor sees only their own runs,
starts are rate limited, and old runs are deleted.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import secrets
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .agents.claude import key_is_set
from .agents.prices import DEFAULT_MODEL, PRICES
from .agents.scripted import MISHAPS
from .app import DATA, RECORDINGS, RESULTS, WEB, clean, describe, engine_for, engine_to_resume, incident_cards, recordings
from .core.flows import FLOWS
from .core.store import RunBusy, Store
from .shop.incidents import INCIDENTS
from .shop.shop import Shop

log = logging.getLogger("nightshift")
LOCAL_HOSTS = ["localhost", "127.0.0.1"]
PAGES = {"/", "/search", "/account", "/checkout"}
SCRIPT_PACE = 0.55          # scripted agents pause so that a person can follow the timeline
MAX_BODY = 4096             # bytes; every request we accept is far smaller

# Public mode only
AT_ONCE = 4                 # runs being worked on, for everyone together
PER_VISITOR = 30            # runs one visitor may start in an hour
PER_HOUR = 300              # runs everyone together may start in an hour
KEEP_S = 6 * 3600           # how long a run and its sandbox are kept


class SafeHeaders:
    """Adds the security and caching headers to every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = ("default-src 'self'; base-uri 'none'; form-action 'none'; "
                                                      "frame-ancestors 'none'; object-src 'none'")
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cross-Origin-Opener-Policy"] = "same-origin"
                if scope["path"].startswith("/fonts/"):
                    headers["Cache-Control"] = "public, max-age=31536000, immutable"
                elif scope["path"].startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
                else:
                    headers["Cache-Control"] = "no-cache"       # check for a new version every time
            await send(message)
        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


def make_app(store: Store | None = None, public: bool = False, hosts: list[str] | None = None) -> Starlette:
    store = store or Store(DATA / "night.db")
    working: dict[str, asyncio.Task] = {}

    def start(run_id: str, job) -> None:
        async def guarded():
            try:
                await job
            except (RunBusy, PermissionError) as error:
                store.event(run_id, "note", text=str(error))
            except Exception:
                log.exception("run %s stopped unexpectedly", run_id)
                store.event(run_id, "note", text="The run stopped because of an internal error. The server log has the details.")
            finally:
                working.pop(run_id, None)
        working[run_id] = asyncio.create_task(guarded())

    # ---- who is asking, and may they ----

    def visitor(request) -> str | None:
        """None means no separation, because on your own computer every run is yours."""
        return (request.cookies.get("visitor") or "nobody") if public else None

    def own_run(request) -> dict:
        run = store.run(request.path_params["run_id"])
        if public and run["visitor"] != visitor(request):
            raise KeyError(run["id"])                       # the same answer as for a run that does not exist
        return run

    async def body(request) -> dict:
        """Refuse posts from other websites open in the same browser, and anything malformed."""
        origin = request.headers.get("origin")
        if request.headers.get("content-type", "").split(";")[0] != "application/json" or \
                (origin and urlparse(origin).netloc != request.headers.get("host")):
            raise HTTPException(403, "cross-site request refused")
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                raise HTTPException(413, "That request is too large.")
        try:
            data = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "That request is not valid JSON.") from None
        if not isinstance(data, dict) or not all(isinstance(v, (str, bool, type(None))) for v in data.values()):
            raise HTTPException(400, "That request has the wrong shape.")
        return data

    # ---- pages of the API ----

    async def state(request):
        runs = [{**describe(r), "interrupted": store.is_interrupted(r)} for r in store.runs(visitor(request))]
        models = list(PRICES) if key_is_set() and not public else []
        return JSONResponse({"live": True, "models": models, "default_model": DEFAULT_MODEL, "mishaps": {k: v[0] for k, v in MISHAPS.items()},
                             "incidents": incident_cards(), "runs": runs, "recordings": recordings()})

    async def create(request):
        data = await body(request)
        kind, flow, incident, mishap = (data.get(k) for k in ("kind", "flow", "incident", "mishap"))
        model = data.get("model") or DEFAULT_MODEL
        if incident not in INCIDENTS or flow not in FLOWS or kind not in ("claude", "scripted") or model not in PRICES:
            raise HTTPException(400, "Unknown incident, team or model.")
        if mishap and (mishap not in MISHAPS or kind != "scripted" or flow != "team"):
            raise HTTPException(400, "Only the scripted team can misbehave on purpose.")
        if kind == "claude" and public:
            raise HTTPException(403, "This public demo runs scripted agents only.")
        if kind == "claude" and not key_is_set():
            raise HTTPException(400, "Set ANTHROPIC_API_KEY and restart to use Claude.")
        who = visitor(request)
        if public:
            hour_ago = time.time() - 3600
            who = request.cookies.get("visitor") or secrets.token_urlsafe(18)
            if len(working) >= AT_ONCE:
                raise HTTPException(429, "The demo is busy. Try again in a few seconds, or watch a recording.")
            if store.started_since(hour_ago, who) >= PER_VISITOR or store.started_since(hour_ago) >= PER_HOUR:
                raise HTTPException(429, "That is a lot of runs for one hour. The recordings still work.")
        engine = engine_for(store, kind, model, pace=SCRIPT_PACE, mishap=mishap)
        extra = {"model": model} if kind == "claude" else {"pace": SCRIPT_PACE, **({"mishap": mishap} if mishap else {})}
        run_id = engine.create(incident, flow, kind, who, **extra)
        start(run_id, engine.run(run_id))
        reply = JSONResponse(describe(store.run(run_id)))
        if public:
            secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            reply.set_cookie("visitor", who, max_age=KEEP_S, httponly=True, samesite="strict", secure=secure)
        return reply

    async def events(request):
        run_id = own_run(request)["id"]

        async def stream():
            seen, quiet = 0, 0
            while not request.app.state.stopping:
                try:
                    run = store.run(run_id)
                except KeyError:                            # cleaned up while someone was watching
                    return
                fresh = store.events(run_id, seen)
                for event in fresh:
                    seen = event["seq"]
                    yield f"data: {json.dumps(event)}\n\n"
                if fresh or quiet == 0:
                    yield f"event: status\ndata: {json.dumps({**describe(run), 'interrupted': store.is_interrupted(run)})}\n\n"
                if run["status"] in ("finished", "stopped"):
                    return
                quiet = 0 if quiet > 20 else quiet + 1
                await asyncio.sleep(0.25)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    async def history(request):
        run = own_run(request)
        return JSONResponse({**describe(run), "events": store.events(run["id"])})

    async def decide(request):
        data, run = await body(request), own_run(request)
        if run["id"] in working or run["status"] != "awaiting_approval" or data.get("code") != run["proposal"]["code"]:
            raise HTTPException(409, "This proposal is no longer waiting for a decision.")
        if not isinstance(data.get("approve"), bool):
            raise HTTPException(400, "Say whether you approve: true or false.")
        start(run["id"], engine_to_resume(store, run["id"]).decide(run["id"], data["approve"], "the person at the keyboard", data["code"]))
        return JSONResponse({"ok": True})

    async def resume(request):
        await body(request)
        run = own_run(request)
        if run["id"] in working or not store.is_interrupted(run):
            raise HTTPException(409, "That run is not interrupted.")
        if public and len(working) >= AT_ONCE:
            raise HTTPException(429, "The demo is busy. Try again in a few seconds.")
        start(run["id"], engine_to_resume(store, run["id"]).run(run["id"]))
        return JSONResponse({"ok": True})

    async def visit(request):
        """Use the broken shop as a customer would."""
        data, run = await body(request), own_run(request)
        folder = DATA / "shops" / run["id"]
        if data.get("path") not in PAGES:
            raise HTTPException(400, "The shop has no such page.")
        if not (folder / "observed.json").exists():
            raise HTTPException(409, "The shop is not open yet.")
        if run["status"] == "applying":
            raise HTTPException(409, "The shop is being repaired.")
        shop = Shop(folder)
        rng = random.Random()
        args = {"/search": {"q": "moss"}, "/account": {"customer": rng.randrange(1, 2500)},
                "/checkout": {"customer": rng.randrange(1, 2500), "product": rng.randint(1, 12)}}.get(data["path"], {})
        reply = shop.request(data["path"], rng, **args)
        shop.close()
        return JSONResponse({"status": reply.status, "ms": round(reply.ms), "body": reply.body})

    async def recording(request):
        name = request.path_params["name"]
        path = RECORDINGS / f"{name}.json"
        if not re.fullmatch(r"[a-z0-9-]+", name) or not path.exists():
            raise HTTPException(404, "No such recording.")
        return FileResponse(path)

    async def experiment(request):
        path = RESULTS / "experiment.json"
        return FileResponse(path) if path.exists() else JSONResponse(None)

    async def health(request):
        store.db.execute("SELECT 1 FROM runs LIMIT 1").fetchone()
        return JSONResponse({"ok": True, "working": len(working)})

    async def index(request):
        return FileResponse(WEB / "index.html")

    # ---- errors, always as JSON the interface can show ----

    async def refused(request, error):
        return JSONResponse({"error": error.detail}, error.status_code)

    async def missing(request, error):
        return JSONResponse({"error": "No such run."}, 404)

    # ---- starting and stopping ----

    async def tidy():
        while True:
            try:
                if removed := clean(store, KEEP_S):
                    log.info("deleted %d old runs", removed)
            except Exception:
                log.exception("could not delete old runs")
            await asyncio.sleep(600)

    @asynccontextmanager
    async def lifespan(app):
        tidying = [asyncio.create_task(tidy())] if public else []
        yield
        app.state.stopping = True
        tasks = [*working.values(), *tidying]               # cancelled runs drop their lease, so they can be resumed at once
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = Starlette(
        routes=[Route("/", index), Route("/healthz", health), Route("/api/state", state), Route("/api/runs", create, methods=["POST"]),
                Route("/api/runs/{run_id}/events", events), Route("/api/runs/{run_id}/history", history),
                Route("/api/runs/{run_id}/decision", decide, methods=["POST"]),
                Route("/api/runs/{run_id}/resume", resume, methods=["POST"]), Route("/api/runs/{run_id}/visit", visit, methods=["POST"]),
                Route("/recordings/{name}.json", recording), Route("/experiment.json", experiment),
                Mount("/", StaticFiles(directory=WEB))],
        middleware=[Middleware(SafeHeaders), Middleware(TrustedHostMiddleware, allowed_hosts=[*LOCAL_HOSTS, *(hosts or [])])],
        exception_handlers={HTTPException: refused, KeyError: missing}, lifespan=lifespan)
    app.state.stopping = False
    return app


def serve(port: int, public: bool = False, hosts: list[str] | None = None) -> None:
    app = make_app(public=public, hosts=hosts)

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            app.state.stopping = True                       # ends open timelines, or Ctrl+C would wait for them
            super().handle_exit(sig, frame)

    config = uvicorn.Config(app, host="0.0.0.0" if public else "127.0.0.1", port=port, log_level="warning",      # noqa: S104 - only when asked for
                            timeout_graceful_shutdown=5, limit_concurrency=200 if public else None, server_header=False)
    log.info("Night Shift is at http://localhost:%d%s", port, " (public mode)" if public else ". Press Ctrl+C to stop.")
    Server(config).run()
