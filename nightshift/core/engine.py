"""The orchestrator. No framework: a loop, a graph, a clock, a budget and a database.

The loop, in one breath: ask the flow for the graph; start every step whose inputs are
ready; wait for the first one to finish; check and save its output; repeat until
nothing is running and nothing is ready, or a stop condition fires.

A run stops when: the graph is finished, a required step fails for good, the time limit
or spending cap is reached, or the API refuses us outright. It then either proposes
fixes to a person or says it has no supported answer. It never changes the shop alone.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..shop.incidents import build, check_health
from ..shop.shop import Shop
from .evidence import Observed, check_output
from .flows import FLOWS, Node, Result
from .report import write_report
from .store import Budget, BudgetExceeded, RunBusy, Store
from .tools import ToolBox


@dataclass(frozen=True)
class Limits:
    cap_usd: float = 1.50
    run_s: float = 600          # working time only; waiting for a person does not count
    step_s: float = 240         # one attempt at one step
    attempts: int = 3
    backoff_s: float = 1.0      # doubles after each failed attempt
    parallel: int = 3
    turns: int = 14             # model calls in one attempt


class FatalAgentError(RuntimeError):
    """Trying again cannot help, for example a rejected API key."""


class StartOver(RuntimeError):
    """This conversation is a dead end. The next attempt must begin a new one."""


class StopRun(Exception):
    pass


@dataclass
class Context:
    """Everything one agent is given for one step, and all it is given."""
    node: Node
    alert: dict
    inputs: dict[str, dict]
    missing: list[str]
    tools: ToolBox
    budget: Budget
    limits: Limits
    attempt: int
    feedback: list[str]                             # why the last attempt was rejected
    emit: Callable[..., Any]
    check: Callable[[Any], list[str]]               # lets an agent test its answer early
    save: Callable[[dict], None]                    # checkpoint a conversation
    saved: dict | None = None                       # a conversation to carry on from


class Agent(Protocol):
    def run(self, ctx: Context) -> Awaitable[Any]: ...


@dataclass
class Engine:
    store: Store
    sandboxes: Path
    agents: Callable[[str], Agent]                  # role -> agent
    limits: Limits = field(default_factory=Limits)

    def create(self, incident: str, flow: str = "team", kind: str = "scripted", visitor: str | None = None, **extra) -> str:
        run_id = self.store.create_run(incident, flow, kind, {**asdict(self.limits), **extra}, visitor)
        self.store.event(run_id, "run_started", flow=flow, kind=kind, cap_usd=self.limits.cap_usd, **extra)
        return run_id

    # ---- running and resuming (the same thing) ---------------------------------------------

    async def run(self, run_id: str, just_approved: bool = False) -> dict:
        run = self.store.run(run_id)
        if run["status"] not in ("running", "applying"):
            return run
        token = self.store.take_lease(run_id)
        work = asyncio.create_task(self._work(run_id, just_approved))
        heartbeat = asyncio.create_task(self._heartbeat(run_id, token))
        try:
            await asyncio.wait({work, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                heartbeat.result()                          # raises if the database failed
                raise RunBusy("Another worker took over this run, so this one stopped.")
            work.result()
        finally:
            for task in (work, heartbeat):
                task.cancel()
            await asyncio.gather(work, heartbeat, return_exceptions=True)
            self.store.drop_lease(run_id, token)
        return self.store.run(run_id)

    async def _work(self, run_id: str, just_approved: bool) -> None:
        run = self.store.run(run_id)                        # read again now that the lease is ours
        if not just_approved:
            self._note_if_resumed(run_id)
        if run["status"] == "applying":
            await self._apply(run_id)
        elif run["status"] == "running":
            observed = Observed(await _aside(self._sandbox, run))
            reason = await self._investigate(run_id, FLOWS[run["flow"]], observed)
            self._conclude(run_id, reason, observed)

    def _note_if_resumed(self, run_id: str) -> None:
        earlier = self.store.events(run_id)
        if any(e["type"] in ("alert_received", "decision") for e in earlier):
            budget = Budget(self.store, run_id, 0)
            self.store.event(run_id, "run_resumed", kept=[n for n, s in self.store.steps(run_id).items() if s["ok"]],
                             unconfirmed_usd=round(budget.used() - budget.confirmed(), 4))

    async def _heartbeat(self, run_id: str, token: str) -> None:
        """Ends only when the lease is lost."""
        last = time.monotonic()
        while True:
            await asyncio.sleep(1.5)
            now = time.monotonic()
            if not self.store.keep_lease(run_id, token, now - last):
                return
            last = now

    def folder(self, run_id: str) -> Path:
        return self.sandboxes / run_id

    def _sandbox(self, run: dict) -> dict:
        folder = self.folder(run["id"])
        if not (folder / "observed.json").exists():         # written last, so it marks a complete shop
            if folder.exists():
                shutil.rmtree(folder)
            build(run["incident"], folder)
        return json.loads((folder / "observed.json").read_text("utf-8"))

    # ---- the loop ----------------------------------------------------------------------------

    async def _investigate(self, run_id: str, flow, observed: Observed) -> str | None:
        """Run the graph to its end. Returns a reason if it had to stop early."""
        history = self.store.events(run_id)
        if not any(e["type"] == "alert_received" for e in history):
            self.store.event(run_id, "alert_received", **observed.alert)
        announced = {e["node"] for e in history if e["type"] == "node_added"}
        steps = self.store.steps(run_id)                    # finished before a crash: kept, never re-run
        active: dict[asyncio.Task, Node] = {}
        started = time.monotonic() - self.store.run(run_id)["active_s"]
        try:
            while True:
                graph = flow.graph(steps)
                for node in graph:
                    if node.id not in announced:
                        announced.add(node.id)
                        self.store.event(run_id, "node_added", node.id, role=node.role, title=node.title,
                                         needs=node.needs, task=node.task)
                    if node.id in steps and not steps[node.id]["ok"] and not node.optional:
                        return f"The step '{node.title}' failed for good."
                running = {node.id for node in active.values()}
                for node in graph:
                    ready = node.id not in steps and node.id not in running and all(n in steps for n in node.needs)
                    if ready and len(active) < self.limits.parallel:
                        active[asyncio.create_task(self._step(run_id, node, steps, observed))] = node
                if not active:
                    return None                             # nothing running, nothing ready: done
                left = self.limits.run_s - (time.monotonic() - started)
                done, _ = await asyncio.wait(active, timeout=max(0, left), return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    return f"The {self.limits.run_s:.0f} second time limit was reached."
                for task in done:
                    node = active.pop(task)
                    steps[node.id] = task.result()          # raises StopRun if the step asked for that
        except StopRun as stop:
            return str(stop)
        finally:
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    async def _step(self, run_id: str, node: Node, steps: dict, observed: Observed) -> dict:
        """One step: attempt, check, retry with the reasons, and save the result once."""
        emit = lambda type, **data: self.store.event(run_id, type, node.id, **data)
        given = {n: steps[n]["output"] for n in node.needs if steps[n]["ok"]}
        handed = {e["ref"].strip() for output in given.values() for e in _citations(output)}
        for source in given:
            emit("handoff", source=source)
        feedback: list[str] = []
        for attempt in range(1, self.limits.attempts + 1):
            saved = self.store.transcript(run_id, node.id)
            seen = handed | set(saved["seen"] if saved else ())
            tools = ToolBox(node.role, observed, lambda kind, **data: emit(kind, **data), seen)
            ctx = Context(
                node=node, alert=observed.alert, inputs=given, missing=[n for n in node.needs if not steps[n]["ok"]],
                tools=tools, budget=Budget(self.store, run_id, self.limits.cap_usd), limits=self.limits,
                attempt=attempt, feedback=feedback, emit=emit,
                check=lambda raw, tools=tools: check_output(node.contract, raw, observed, tools.seen)[1],
                save=lambda data, tools=tools: self.store.save_transcript(run_id, node.id, {"data": data, "seen": sorted(tools.seen)}),
                saved=saved["data"] if saved else None)
            emit("node_started", attempt=attempt, continued=bool(saved))
            try:
                async with asyncio.timeout(self.limits.step_s):
                    raw = await self.agents(node.role).run(ctx)
                output, problems = check_output(node.contract, raw, observed, tools.seen)
                if output is not None:
                    with self.store.together():             # the step and its event are saved as one
                        self.store.save_step(run_id, node.id, True, output.model_dump(), tools.seen)
                        emit("node_finished", output=output.model_dump())
                    return {"ok": True, "output": output.model_dump(), "seen": tools.seen}
                failure, feedback = "output rejected", problems
                self.store.clear_transcript(run_id, node.id)
                emit("output_rejected", problems=problems)
            except BudgetExceeded as error:
                emit("node_failed", reason="spending cap")
                raise StopRun(f"The spending cap was reached: {error}.") from None
            except FatalAgentError as error:
                emit("node_failed", reason=str(error))
                raise StopRun(str(error)) from None
            except TimeoutError:
                failure = f"timed out after {self.limits.step_s:g} s"
            except StartOver as error:
                failure = str(error)
                self.store.clear_transcript(run_id, node.id)
            except Exception as error:                      # one broken agent must not take down the run
                failure = f"crashed: {type(error).__name__}: {str(error)[:200]}"
            if attempt < self.limits.attempts:
                wait = self.limits.backoff_s * 2 ** (attempt - 1)
                emit("node_retry", reason=failure, wait_s=wait)
                await asyncio.sleep(wait)
        with self.store.together():
            self.store.save_step(run_id, node.id, False, None, set())
            emit("node_failed", reason=failure)
        return {"ok": False, "output": None, "seen": set()}

    # ---- proposal, approval, change ------------------------------------------------------------

    def _conclude(self, run_id: str, reason: str | None, observed: Observed) -> None:
        run = self.store.run(run_id)
        result: Result = FLOWS[run["flow"]].result(self.store.steps(run_id))
        report = write_report(run, observed, result, reason)
        with self.store.together():
            if reason:
                self.store.event(run_id, "stopped_early", reason=reason)
            self.store.event(run_id, "report", **report)
            if result.diagnosis and result.diagnosis["fixes"]:
                fixes = result.diagnosis["fixes"]
                proposal = {"fixes": fixes, "code": proposal_code(run_id, fixes)}
                self.store.event(run_id, "approval_requested", **proposal)
                self.store.update_run(run_id, status="awaiting_approval", proposal=proposal, reason=reason)
            else:
                status = "finished" if result.diagnosis else "stopped"
                why = reason or ("Nothing needs changing." if result.diagnosis else "No conclusion had enough evidence.")
                self.store.event(run_id, "run_finished", status=status, reason=why)
                self.store.update_run(run_id, status=status, reason=why)

    async def decide(self, run_id: str, approve: bool, by: str, code: str) -> dict:
        """A person's answer. The code ties it to the exact fixes they were shown."""
        run = self.store.run(run_id)
        if run["status"] != "awaiting_approval" or not run["proposal"]:
            raise PermissionError("This run is not waiting for a decision.")
        if code != run["proposal"]["code"]:
            raise PermissionError("That approval was for a different proposal.")
        with self.store.together():
            if not self.store.record_decision(run_id, {"approve": approve, "by": by}):
                raise PermissionError("This run has already been decided.")
            self.store.event(run_id, "decision", approve=approve, by=by)
            if approve:
                self.store.update_run(run_id, status="applying")
            else:
                self.store.event(run_id, "run_finished", status="finished", reason="The fix was rejected. Nothing was changed.")
                self.store.update_run(run_id, status="finished", reason="The fix was rejected. Nothing was changed.")
        return await self.run(run_id, just_approved=True) if approve else self.store.run(run_id)

    async def _apply(self, run_id: str) -> None:
        run = self.store.run(run_id)
        if not (run["decision"] or {}).get("approve"):
            raise PermissionError("No approval on record.")     # checked again at the point of change
        fixes = run["proposal"]["fixes"]
        if proposal_code(run_id, fixes) != run["proposal"]["code"]:
            raise PermissionError("The proposal changed after it was approved.")
        for fix in fixes:
            shop = Shop(self.folder(run_id))
            new = shop.apply_fix(fix, key=f"{run_id}:{fix}")    # safe to repeat after a crash
            shop.close()
            self.store.event(run_id, "fix_applied", fix=fix, already_done=not new)
        health = await _aside(check_health, self.folder(run_id))
        why = "The shop is healthy again." if health["healthy"] else "The fix was applied but the shop is still unhealthy."
        with self.store.together():
            self.store.event(run_id, "verified", **health)
            self.store.event(run_id, "run_finished", status="finished", reason=why)
            self.store.update_run(run_id, status="finished", reason=why)


async def _aside(job: Callable, *args):
    """Do slow work without blocking the timeline. A browser has no threads, so there it just runs."""
    return job(*args) if sys.platform == "emscripten" else await asyncio.to_thread(job, *args)


def proposal_code(run_id: str, fixes: list[str]) -> str:
    return hashlib.sha256(json.dumps([run_id, fixes]).encode()).hexdigest()[:12]


def _citations(output: dict) -> list[dict]:
    return list(output.get("evidence", [])) + [e for f in output.get("findings", []) for e in f["evidence"]]
