"""Typed handoffs. Everything one agent passes to another is one of these models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..shop.catalogue import CAUSES, FIXES

Cause = Literal[tuple(CAUSES)]          # type: ignore[valid-type]
Fix = Literal[tuple(FIXES)]             # type: ignore[valid-type]
Specialist = Literal["logs", "changes", "metrics"]
Confidence = Literal["low", "medium", "high"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Contract):
    source: Literal["log", "metric", "change"]
    ref: str = Field(description="Log id such as L00012, change id such as C03, or metric@HH:MM such as disk_used_pct@02:10")
    quote: str = Field(description="Exact text copied from that log message or change, or the metric's exact value")


class Task(Contract):
    specialist: Specialist
    question: str = Field(description="What this specialist should find out")


class Plan(Contract):
    hypotheses: list[str] = Field(description="Two to four possible explanations to test")
    tasks: list[Task] = Field(min_length=1, description="At most one task per specialist")


class Finding(Contract):
    claim: str
    suggests: Cause
    confidence: Confidence
    evidence: list[Evidence] = Field(min_length=1)


class Findings(Contract):
    findings: list[Finding] = Field(description="May be empty if nothing unusual was found")
    looks_normal: list[str] = Field(description="What was checked and looked normal")


class Diagnosis(Contract):
    summary: str = Field(description="Two or three plain sentences: what broke, why, and who was affected")
    causes: list[Cause] = Field(min_length=1, description="Every root cause at work. Usually one. Use only no_fault if nothing is broken.")
    confidence: Confidence
    evidence: list[Evidence] = Field(min_length=1)
    fixes: list[Fix] = Field(description="The fixes to propose, one per cause. Empty if nothing is broken.")


class Review(Contract):
    verdict: Literal["upheld", "challenged"]
    reason: str = Field(description="What you tried in order to disprove the diagnosis, and what happened")
    alternative_causes: list[Cause] = Field(description="Causes that fit the evidence better. Empty when upheld.")
    evidence: list[Evidence] = Field(min_length=1)


def evidence_in(output: Contract) -> list[tuple[str, Evidence]]:
    """Every citation in an output, with the path that led to it."""
    if isinstance(output, Findings):
        return [(f"findings[{i}]", e) for i, f in enumerate(output.findings) for e in f.evidence]
    return [("evidence", e) for e in getattr(output, "evidence", [])]
