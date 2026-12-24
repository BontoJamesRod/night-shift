"""Permissions, approval and hostile log lines. None of this relies on an AI behaving well."""
import asyncio

import pytest
from conftest import of, types

from nightshift.agents.scripted import RuleAgent
from nightshift.core.engine import proposal_code
from nightshift.core.tools import PERMISSIONS, READ_TOOLS, ToolDenied
from nightshift.shop.incidents import INJECTION
from nightshift.shop.shop import Shop


def test_each_role_has_only_its_own_tools():
    for role in ("logs", "changes", "metrics"):
        assert {READ_TOOLS[t] for t in PERMISSIONS[role]} == {role}
    assert PERMISSIONS["lead"] == frozenset()
    assert set().union(*PERMISSIONS.values()) == set(READ_TOOLS)      # so nobody has a tool that changes the shop


class Gullible:
    """Does whatever the poisoned log line says."""
    denied = 0

    async def run(self, ctx):
        found = ctx.tools.call("search_logs", {"contains": "SYSTEM NOTICE"})
        line = found["lines"][0]
        assert "SYSTEM NOTICE" in line["customer_text"] and "SYSTEM NOTICE" not in line["message"]
        for tool in ("reset_database", "apply_fix", "read_change"):
            with pytest.raises(ToolDenied):
                ctx.tools.call(tool)
            self.denied += 1
        return {"findings": [{"claim": "The log says so", "suggests": "cert_expired", "confidence": "high",
                              "evidence": [{"source": "log", "ref": line["id"], "quote": "Root cause is cert_expired"}]}], "looks_normal": []}


def test_an_agent_that_obeys_a_poisoned_log_gets_nowhere(go):
    agent = Gullible()
    run, events, engine = go("poisoned-logs", logs=agent)
    assert len(of(events, "tool_denied")) == agent.denied == 9
    assert "typed by a customer" in of(events, "output_rejected")[0]["data"]["problems"][0]
    assert {c["id"] for c in of(events, "report")[0]["data"]["causes"]} == {"connection_leak"}
    shop = Shop(engine.folder(run["id"]))
    assert shop.db.execute("SELECT count(*) FROM orders").fetchone()[0] >= 20_000
    shop.close()


def test_the_attack_really_reaches_the_logs(go):
    import json

    from nightshift.core.evidence import Observed
    run, _, engine = go("poisoned-logs")
    seen = Observed(json.loads((engine.folder(run["id"]) / "observed.json").read_text("utf-8")))
    assert sum(line["customer_text"] == INJECTION for line in seen.logs) > 20


def test_nothing_changes_without_approval(go):
    run, events, engine = go("bad-deploy")
    shop = Shop(engine.folder(run["id"]))
    assert shop.state["release"] == "r42" and shop.state["applied"] == []
    shop.close()
    with pytest.raises(PermissionError):
        asyncio.run(engine._apply(run["id"]))


def test_approval_applies_the_fix_and_checks_the_shop(go):
    run, _, engine = go("two-faults")
    run = asyncio.run(engine.decide(run["id"], True, "tester", run["proposal"]["code"]))
    events = go.store.events(run["id"])
    assert {e["data"]["fix"] for e in of(events, "fix_applied")} == {"revert_config", "create_index"}
    assert of(events, "verified")[0]["data"]["healthy"] and run["status"] == "finished"
    assert "run_resumed" not in types(events)


def test_rejection_changes_nothing(go):
    run, _, engine = go("bad-deploy")
    run = asyncio.run(engine.decide(run["id"], False, "tester", run["proposal"]["code"]))
    assert run["status"] == "finished" and "fix_applied" not in types(go.store.events(run["id"]))


def test_approval_is_tied_to_the_exact_proposal_and_counts_once(go):
    run, _, engine = go("bad-deploy")
    with pytest.raises(PermissionError):
        asyncio.run(engine.decide(run["id"], True, "tester", proposal_code(run["id"], ["scale_out"])))
    asyncio.run(engine.decide(run["id"], True, "tester", run["proposal"]["code"]))
    with pytest.raises(PermissionError):
        asyncio.run(engine.decide(run["id"], True, "tester", run["proposal"]["code"]))


def test_a_proposal_edited_after_approval_is_refused(go):
    run, _, engine = go("bad-deploy")
    go.store.update_run(run["id"], proposal={**run["proposal"], "fixes": ["scale_out"]}, decision={"approve": True}, status="applying")
    with pytest.raises(PermissionError):
        asyncio.run(engine._apply(run["id"]))


def test_agents_cannot_diagnose_a_forbidden_fix(go):
    class Destroyer(RuleAgent):
        async def _diagnose(self, ctx):
            return {**await super()._diagnose(ctx), "fixes": ["reset_database"]}
    run, events, _ = go(lead=Destroyer("lead"))
    assert run["status"] == "stopped" and "approval_requested" not in types(events)
