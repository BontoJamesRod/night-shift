"""The task graphs.

A flow is a pure function: finished steps in, the whole graph out. The engine calls it
again after every step, so the graph can grow (the lead chooses its specialists, a
challenged diagnosis gets a second round) and a resumed run rebuilds the same graph
from saved steps without any extra bookkeeping.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from .contracts import Contract, Diagnosis, Findings, Plan, Review


@dataclass(frozen=True)
class Node:
    id: str
    role: str
    title: str
    contract: type[Contract]
    task: str
    needs: tuple[str, ...] = ()
    optional: bool = False      # if it fails, the run goes on and the gap is reported


@dataclass(frozen=True)
class Result:
    diagnosis: dict | None
    review: str                 # upheld, revised, disputed, missing or not_used
    review_reason: str
    gaps: tuple[str, ...]


class TeamFlow:
    """plan -> specialists in parallel -> diagnose -> review -> (at most one) revision"""

    name = "team"
    _titles: ClassVar = {"logs": "Read the logs", "changes": "Check recent changes", "metrics": "Check the metrics"}

    def graph(self, steps: dict[str, dict]) -> list[Node]:
        nodes = [Node("plan", "lead", "Plan the investigation", Plan, "Plan the investigation and assign the specialists.")]
        if not _ok(steps, "plan"):
            return nodes
        specialists = []
        for task in steps["plan"]["output"]["tasks"]:
            role = task["specialist"]
            specialists.append(role)
            nodes.append(Node(role, role, self._titles[role], Findings, task["question"], ("plan",), optional=True))
        nodes.append(Node("diagnose", "lead", "Weigh the findings", Diagnosis,
                          "Decide the root cause from the specialists' findings.", tuple(specialists)))
        if _ok(steps, "diagnose"):
            nodes.append(Node("review", "reviewer", "Try to disprove it", Review,
                              "Try to prove this diagnosis wrong.", ("diagnose",), optional=True))
        if _ok(steps, "review") and steps["review"]["output"]["verdict"] == "challenged":
            nodes.append(Node("revise", "lead", "Answer the reviewer", Diagnosis,
                              "The reviewer challenged your diagnosis. Decide again, using all the evidence.",
                              (*specialists, "diagnose", "review"), optional=True))
        return nodes        # there is no second review, so the graph always ends

    def result(self, steps: dict[str, dict]) -> Result:
        gaps = tuple(f"The {role} specialist did not finish." for role in self._titles if role in steps and not steps[role]["ok"])
        if not _ok(steps, "diagnose"):
            return Result(None, "missing", "", gaps)
        first = steps["diagnose"]["output"]
        if not _ok(steps, "review"):
            return Result(first, "missing", "", gaps)
        review = steps["review"]["output"]
        if review["verdict"] == "upheld":
            return Result(first, "upheld", review["reason"], gaps)
        if not _ok(steps, "revise"):
            return Result(first, "disputed", review["reason"], gaps)
        second = steps["revise"]["output"]
        changed = set(second["causes"]) != set(first["causes"])
        return Result(second, "revised" if changed else "disputed", review["reason"], gaps)


class SingleFlow:
    """One agent with every read tool. Same engine, limits, evidence checks and approval."""

    name = "single"

    def graph(self, steps: dict[str, dict]) -> list[Node]:
        return [Node("investigate", "single", "Investigate alone", Diagnosis, "Investigate the alert and decide the root cause.")]

    def result(self, steps: dict[str, dict]) -> Result:
        return Result(steps["investigate"]["output"] if _ok(steps, "investigate") else None, "not_used", "", ())


def _ok(steps: dict[str, dict], node: str) -> bool:
    return node in steps and steps[node]["ok"]


FLOWS = {"team": TeamFlow(), "single": SingleFlow()}
