"""Checks that a citation is real.

This proves three things: the cited item exists, this agent actually saw it, and the
quote matches it. It does not prove the conclusion drawn from it is right. That is the
reviewer's job, and neither is a guarantee.
"""

from __future__ import annotations

import re

from pydantic import ValidationError

from .contracts import Contract, Diagnosis, Evidence, Plan, evidence_in


class Observed:
    """Read-only view of what the shop recorded."""

    def __init__(self, data: dict):
        self.alert = data["alert"]
        self.logs = data["logs"]
        self.changes = data["changes"]
        self.metrics = data["metrics"]
        self._logs = {line["id"]: line for line in self.logs}
        self._changes = {change["id"]: change for change in self.changes}

    def problem_with(self, item: Evidence, seen: set[str]) -> str | None:
        """Return why this citation is not acceptable, or None if it is."""
        ref, quote = item.ref.strip(), _squash(item.quote)
        if item.source == "metric":
            name, _, minute = ref.partition("@")
            points = self.metrics.get(name, {}).get("points", {})
            if minute not in points:
                return f"{ref} does not exist"
            number = re.fullmatch(r"(-?\d+(?:\.\d+)?) ?(?:%|ms)?", quote)      # the value and nothing else
            if not number:
                return f"{ref}: quote must be only the number, with no other words"
            if abs(float(number[1]) - points[minute]) >= 0.051:
                return f"{ref} is {points[minute]}, not '{item.quote}'"
        elif item.source == "log":
            line = self._logs.get(ref)
            if not line:
                return f"{ref} does not exist"
            if len(quote) < 6 or quote not in _squash(line["message"]):
                if line["customer_text"] and quote in _squash(line["customer_text"]):
                    return f"{ref}: that text was typed by a customer, so it cannot be evidence"
                return f"{ref} does not contain that quote"
        else:
            change = self._changes.get(ref)
            if not change:
                return f"{ref} does not exist"
            if len(quote) < 6 or quote not in _squash(change["summary"] + "\n" + change["detail"]):
                return f"{ref} does not contain that quote"
        if ref not in seen:
            return f"{ref} was never looked up by this agent or handed to it"
        return None


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def check_output(contract: type[Contract], raw, observed: Observed, seen: set[str]) -> tuple[Contract | None, list[str]]:
    """Turn raw agent output into a typed value, or a list of reasons it was rejected."""
    try:
        output = contract.model_validate(raw)
    except ValidationError as error:
        return None, [f"{'.'.join(map(str, e['loc'])) or 'output'}: {e['msg']}" for e in error.errors()[:6]]
    problems = [f"{where}: {why}" for where, item in evidence_in(output)
                if (why := observed.problem_with(item, seen))]
    if isinstance(output, Diagnosis):
        if "no_fault" in output.causes and (len(output.causes) > 1 or output.fixes):
            problems.append("no_fault cannot be combined with other causes or fixes")
        if "no_fault" not in output.causes and not output.fixes:
            problems.append("a diagnosis with a fault must propose a fix")
    if isinstance(output, Plan):
        names = [task.specialist for task in output.tasks]
        if len(names) != len(set(names)):
            twice = ", ".join(sorted({name for name in names if names.count(name) > 1}))
            problems.append(f"tasks: at most one task per specialist, but {twice} has more than one. Merge them into one task with one question")
    return (None, problems) if problems else (output, [])
