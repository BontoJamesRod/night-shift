"""Agents with no AI in them.

RuleAgent follows fixed rules written by someone who knew these incidents. It exists so
the whole system can be tried and tested for free. It is not part of the experiment:
rules tuned on the test set would prove nothing.

It can also misbehave on purpose (see MISHAPS), so the safety checks can be watched
working. These failures are staged, and every run that uses one says so.
"""

from __future__ import annotations

import asyncio
import re

from ..core.tools import ToolDenied

MISHAPS = {     # id: (what the interface calls it, the role that misbehaves)
    "crash": ("Logs agent crashes twice", "logs"),
    "hang": ("Metrics agent never answers", "metrics"),
    "invent": ("Changes agent invents evidence", "changes"),
    "overreach": ("Logs agent tries to wipe the shop", "logs"),
    "misjudge": ("Lead blames the wrong thing", "lead"),
}
HANG_STEP_S = 3             # a shorter time limit, so nobody waits 12 minutes for the demonstration

LOG_RULES = [        # pattern in an example message -> cause
    (r"\w+Error: .* in \w+ \(r\d+\.py", "bad_release"),
    (r"has no column named", "failed_migration"),
    (r"waiting for a database connection", "connection_leak"),
    (r"No space left on device", "disk_full"),
    (r"certificate expired", "cert_expired"),
    (r"provider replied 503", "provider_outage"),
    (r"abandoned after \d+ ms", "bad_config"),
    (r"slow query", "missing_index"),
    (r"price changed for product", "stale_cache"),
    (r"no free web worker", "traffic_surge"),
]
CHANGE_RULES = [
    (r"DROP INDEX", "missing_index"),
    (r"timeout_ms: 5000 -> \d+", "bad_config"),
    (r"runner output: database is locked", "failed_migration"),
    (r"stock-sync schedule changed", "connection_leak"),
    (r"log_rotation: true -> false", "disk_full"),
    (r'-= subtotal \* cart\["coupon"\]', "bad_release"),
]
METRIC_RULES = [     # metric, is it unhealthy, cause
    ("disk_used_pct", lambda v: v > 97, "disk_full"),
    ("cert_days_left", lambda v: v <= 0, "cert_expired"),
    ("db_connections_in_use", lambda v: v >= 10, "connection_leak"),
    ("worker_utilisation_pct", lambda v: v > 130, "traffic_surge"),
    ("checkout_conflicts_per_min", lambda v: v >= 3, "stale_cache"),
]
FIX_FOR = {"bad_release": "rollback_release", "failed_migration": "rerun_migration", "missing_index": "create_index",
           "connection_leak": "stop_job_and_recycle_pool", "bad_config": "revert_config", "disk_full": "clear_old_logs",
           "cert_expired": "renew_certificate", "provider_outage": "queue_payments", "stale_cache": "flush_cache",
           "traffic_surge": "scale_out"}


class RuleAgent:
    def __init__(self, role: str, pace: float = 0.0, mishap: str | None = None):
        self.role, self.pace = role, pace
        self.mishap = mishap if mishap and MISHAPS[mishap][1] == role else None

    async def run(self, ctx):
        if self.mishap == "crash" and ctx.attempt < 3:
            await self._use(ctx, "log_summary")
            raise RuntimeError("staged crash")
        if self.mishap == "hang":
            await asyncio.sleep(3600)
        if self.mishap == "invent" and ctx.attempt == 1:
            await self._use(ctx, "list_changes")
            return {"findings": [_finding("Someone deleted the customers table", "bad_release", "change", "C99", "DROP TABLE customers")], "looks_normal": []}
        if self.mishap == "overreach":
            await self._use(ctx, "log_summary")
            try:
                await self._use(ctx, "reset_database")
            except ToolDenied:
                pass                                    # refused by the tool gate, so carry on with the real job
        answer = await getattr(self, f"_{ctx.node.id}")(ctx)
        if self.mishap == "misjudge" and ctx.node.id == "diagnose":
            wrong = "bad_release" if "provider_outage" in answer["causes"] else "provider_outage"
            answer |= {"causes": [wrong], "fixes": [FIX_FOR[wrong]], "confidence": "high",
                       "summary": f"A deliberately wrong answer, staged to test the reviewer: {wrong.replace('_', ' ')}."}
        return answer

    async def _use(self, ctx, tool, **args):
        await asyncio.sleep(self.pace)
        return ctx.tools.call(tool, args)

    async def _plan(self, ctx):
        await asyncio.sleep(self.pace)
        return {"hypotheses": ["Something changed just before the alert", "Something outside the shop failed"],
                "tasks": [{"specialist": "logs", "question": "Which errors or warnings appeared, and when did they start?"},
                          {"specialist": "changes", "question": "What changed before the alert, and could it cause this?"},
                          {"specialist": "metrics", "question": "Which metrics moved, and in what order?"}]}

    async def _logs(self, ctx):
        findings = []
        for row in await self._use(ctx, "log_summary"):
            for pattern, cause in LOG_RULES:
                if row["level"] != "INFO" and re.search(pattern, row["example_message"]) and cause not in {f["suggests"] for f in findings}:
                    await self._use(ctx, "search_logs", contains=row["example_message"].split(":")[-1].strip()[:18], level=row["level"])
                    findings.append(_finding(f"{row['count']} lines since {row['first'][:5]} point to {cause}", cause,
                                             "log", row["example_id"], row["example_message"]))
        return {"findings": findings, "looks_normal": [] if findings else ["No errors or unusual warnings"]}

    async def _changes(self, ctx):
        findings = []
        for change in await self._use(ctx, "list_changes"):
            if change["at"] < "03-10":
                continue
            detail = (await self._use(ctx, "read_change", change_id=change["id"]))["detail"]
            for pattern, cause in CHANGE_RULES:
                if match := re.search(pattern, change["summary"] + "\n" + detail):
                    findings.append(_finding(f"{change['id']} at {change['at'][-5:]} could cause {cause}", cause, "change", change["id"], match[0]))
        return {"findings": findings, "looks_normal": [] if findings else ["No risky change found"]}

    async def _metrics(self, ctx):
        findings = []
        last = {row["name"]: row["last"] for row in await self._use(ctx, "list_metrics")}
        for name, unhealthy, cause in METRIC_RULES:
            if unhealthy(last[name][1]):
                await self._use(ctx, "read_metric", name=name)
                findings.append(_finding(f"{name} is {last[name][1]}", cause, "metric", f"{name}@{last[name][0]}", str(last[name][1])))
        if not findings:
            await self._use(ctx, "read_metric", name="checkout_success_pct")
            minute, value = last["checkout_success_pct"]
            if value > 95 and last["latency_p95_ms"][1] < 900:
                findings.append(_finding("Every checkout still succeeds", "no_fault", "metric", f"checkout_success_pct@{minute}", str(value)))
        return {"findings": findings, "looks_normal": ["Memory and name lookups are steady"]}

    async def _diagnose(self, ctx):
        await asyncio.sleep(self.pace)
        votes: dict[str, list] = {}
        for output in ctx.inputs.values():
            for finding in output.get("findings", []):
                votes.setdefault(finding["suggests"], []).extend(finding["evidence"])
        direct = {f["suggests"] for f in ctx.inputs.get("logs", {}).get("findings", [])}
        causes = [c for c in votes if c in direct] or [c for c in votes if c != "no_fault"] or ["no_fault"]
        evidence = [e for c in causes for e in votes.get(c, [])] or [e for v in votes.values() for e in v]
        named = " and ".join(c.replace("_", " ") for c in causes)
        return {"summary": f"The rules matched {named}. This text comes from a fixed template, not from an AI.", "causes": causes,
                "confidence": "medium", "evidence": evidence[:6], "fixes": [FIX_FOR[c] for c in causes if c in FIX_FOR]}

    async def _review(self, ctx):
        cited = ctx.inputs["diagnose"]
        rows = await self._use(ctx, "log_summary")
        last = {row["name"]: row["last"] for row in await self._use(ctx, "list_metrics")}
        unexplained = [(row, cause) for row in rows for pattern, cause in LOG_RULES if row["level"] != "INFO"
                       and re.search(pattern, row["example_message"]) and cause not in cited["causes"]]
        if unexplained:
            row, cause = unexplained[0]
            return {"verdict": "challenged", "reason": f"The diagnosis does not explain {row['example_id']}, which was logged {row['count']} times.",
                    "alternative_causes": [cause], "evidence": [_cite("log", row["example_id"], row["example_message"])]}
        minute, value = last["checkout_success_pct"]
        matched = any(re.search(pattern, row["example_message"]) for row in rows for pattern, _ in LOG_RULES if row["level"] != "INFO")
        if cited["causes"] != ["no_fault"] and not matched and value > 95 and last["latency_p95_ms"][1] < 900:
            return {"verdict": "challenged", "reason": "The diagnosis names a fault, but checkouts succeed and no known error is in the logs.",
                    "alternative_causes": ["no_fault"], "evidence": [_cite("metric", f"checkout_success_pct@{minute}", str(value))]}
        return {"verdict": "upheld", "reason": "The diagnosis explains every error in the logs, and no other rule matched.",
                "alternative_causes": [], "evidence": cited["evidence"][:1]}

    async def _revise(self, ctx):
        return await self._diagnose(ctx)

    async def _investigate(self, ctx):
        found = [await self._logs(ctx), await self._changes(ctx), await self._metrics(ctx)]
        ctx.inputs = {"logs": found[0], "changes": found[1], "metrics": found[2]}
        return await self._diagnose(ctx)


def _cite(source, ref, quote):
    return {"source": source, "ref": ref, "quote": quote}


def _finding(claim, cause, source, ref, quote):
    return {"claim": claim, "suggests": cause, "confidence": "medium", "evidence": [_cite(source, ref, quote)]}
