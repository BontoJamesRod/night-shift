"""The orchestrator with no AI: agents that hang, crash, lie, ramble and overspend."""
import asyncio
import time

import pytest
from conftest import of, types

from nightshift.agents.scripted import RuleAgent
from nightshift.core.engine import FatalAgentError
from nightshift.shop.incidents import ALL


class Hangs:
    async def run(self, ctx):
        await asyncio.sleep(60)


class Crashes:
    def __init__(self, times=99, role="logs"):
        self.left, self.real = times, RuleAgent(role)

    async def run(self, ctx):
        self.left -= 1
        if self.left >= 0:
            raise RuntimeError("lost my train of thought")
        return await self.real.run(ctx)


class Says:
    def __init__(self, answer):
        self.answer, self.feedback = answer, []

    async def run(self, ctx):
        self.feedback.append(ctx.feedback)
        if ctx.tools.allowed & {"log_summary"}:
            ctx.tools.call("log_summary")
        return self.answer


class Spends:
    def __init__(self, usd, role="logs"):
        self.usd, self.role = usd, role

    async def run(self, ctx):
        ctx.budget.settle(ctx.budget.reserve(ctx.node.id, self.usd), self.usd, {})
        return await RuleAgent(self.role).run(ctx)


def finding(ref, quote, source="log"):
    return {"findings": [{"claim": "It was the squirrels", "suggests": "dns_failure", "confidence": "high",
                          "evidence": [{"source": source, "ref": ref, "quote": quote}] if ref else []}], "looks_normal": []}


@pytest.mark.parametrize("flow", ["team", "single"])
@pytest.mark.parametrize("incident", ALL, ids=lambda i: i.id)
def test_every_incident_runs_end_to_end_without_ai(incident, flow, go):
    run, events, _ = go(incident.id, flow)
    report = of(events, "report")[0]["data"]
    assert {c["id"] for c in report["causes"]} == incident.causes
    assert run["status"] == ("finished" if incident.causes == {"no_fault"} else "awaiting_approval")
    assert "fix_applied" not in types(events)


def test_specialists_really_run_at_the_same_time(go):
    class Slow(RuleAgent):
        async def run(self, ctx):
            await asyncio.sleep(0.4)
            return await super().run(ctx)
    _, events, _ = go(logs=Slow("logs"), changes=Slow("changes"), metrics=Slow("metrics"))
    start = {e["node"]: e["at"] for e in of(events, "node_started")}
    end = {e["node"]: e["at"] for e in of(events, "node_finished")}
    team = ("logs", "changes", "metrics")
    assert max(start[n] for n in team) < min(end[n] for n in team)
    assert start["diagnose"] >= max(end[n] for n in team)


def test_parallel_limit_is_respected(go):
    _, events, _ = go(limits={"parallel": 1})
    active = peak = 0
    for e in events:
        active += (e["type"] == "node_started") - (e["type"] == "node_finished")
        peak = max(peak, active)
    assert peak == 1


def test_a_hanging_specialist_is_cut_off_and_reported_as_a_gap(go):
    began = time.time()
    run, events, _ = go(limits={"step_s": 0.3, "attempts": 2}, metrics=Hangs())
    assert time.time() - began < 15
    assert [e["data"]["reason"] for e in of(events, "node_failed")] == ["timed out after 0.3 s"]
    assert run["status"] == "awaiting_approval"
    assert of(events, "report")[0]["data"]["gaps"] == ["The metrics specialist did not finish."]


def test_a_crash_is_retried_with_growing_waits(go):
    run, events, _ = go(logs=Crashes(2))
    waits = [e["data"]["wait_s"] for e in of(events, "node_retry")]
    assert waits == [0.01, 0.02] and run["status"] == "awaiting_approval"


def test_a_required_step_that_keeps_failing_stops_the_run(go):
    run, events, _ = go(lead=Crashes())
    assert run["status"] == "stopped" and "failed for good" in run["reason"]
    assert len(of(events, "node_started")) == 3
    assert "approval_requested" not in types(events)


@pytest.mark.parametrize("answer, why", [
    (finding(None, None), "at least 1 item"),
    (finding("L99999", "the squirrels did it"), "does not exist"),
    (finding("L00001", "the squirrels did it"), "does not contain that quote"),
    (finding("disk_used_pct@02:10", "99.9", "metric"), "not '99.9'"),
    ({"findings": "lots"}, "valid list"),
    ("I think it was DNS.", "valid dictionary"),
    (None, "valid dictionary"),
    ({**finding("L00001", "x"), "secret_plan": 1}, "Extra inputs"),
], ids=["no-evidence", "invented-line", "wrong-quote", "wrong-number", "bad-type", "prose", "nothing", "extra-field"])
def test_lies_and_broken_output_are_rejected_with_reasons(answer, why, go):
    liar = Says(answer)
    run, events, _ = go(logs=liar)
    rejected = of(events, "output_rejected")
    assert len(rejected) == 3 and any(why in p for p in rejected[0]["data"]["problems"])
    assert liar.feedback[1] == rejected[0]["data"]["problems"]        # the reasons go back to the agent
    assert "dns_failure" not in str(of(events, "report"))


def test_true_quotes_the_agent_never_looked_up_are_rejected(go):
    class Guesses:
        async def run(self, ctx):
            line = ctx.tools.observed.logs[0]
            return finding(line["id"], line["message"])
    _, events, _ = go(logs=Guesses())
    assert "never looked up" in of(events, "output_rejected")[0]["data"]["problems"][0]


def test_the_spending_cap_stops_the_run(go):
    run, events, engine = go(limits={"cap_usd": 0.10}, logs=Spends(0.06), changes=Spends(0.06, "changes"))
    assert "spending cap" in run["reason"]
    spent = go.store.db.execute("SELECT sum(coalesce(actual,reserved)) FROM spend").fetchone()[0]
    assert spent <= 0.10


def test_the_run_time_limit_stops_the_run(go):
    run, _, _ = go(limits={"run_s": 0.5}, metrics=Hangs())
    assert run["status"] == "stopped" and "time limit" in run["reason"]


def test_a_refused_api_key_stops_at_once(go):
    class Refused:
        async def run(self, ctx):
            raise FatalAgentError("The API key was refused.")
    run, events, _ = go(lead=Refused())
    assert run["reason"] == "The API key was refused." and len(of(events, "node_started")) == 1


class WrongFirst(RuleAgent):
    """A lead that blames the provider first, then listens to the reviewer (or does not)."""
    def __init__(self, stubborn):
        super().__init__("lead")
        self.stubborn = stubborn

    async def _diagnose(self, ctx):
        good = await super()._diagnose(ctx)
        if ctx.node.id == "diagnose" or self.stubborn:
            return {**good, "causes": ["provider_outage"], "fixes": ["queue_payments"]}
        return good


def test_the_reviewer_can_overturn_a_wrong_diagnosis(go):
    _, events, _ = go(lead=WrongFirst(stubborn=False))
    report = of(events, "report")[0]["data"]
    assert report["review"] == "revised" and report["causes"][0]["id"] == "bad_release"


def test_a_stubborn_lead_ends_as_disputed_not_in_a_loop(go):
    _, events, _ = go(lead=WrongFirst(stubborn=True))
    assert of(events, "report")[0]["data"]["review"] == "disputed"
    assert [e["node"] for e in of(events, "node_added")].count("review") == 1
