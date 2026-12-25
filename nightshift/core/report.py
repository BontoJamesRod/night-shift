"""The incident report. Assembled by code from checked data, so nothing uncited slips in."""

from __future__ import annotations

from ..shop.catalogue import CAUSES, FIXES

REVIEW_TEXT = {
    "upheld": "The reviewer tried to disprove this and could not.",
    "revised": "The reviewer challenged the first diagnosis and the lead changed it. The new one has not been reviewed.",
    "disputed": "The reviewer disagreed and the disagreement was not settled. Read both sides before approving.",
    "missing": "This diagnosis was not reviewed.",
    "not_used": "One agent worked alone, so there was no reviewer.",
}


def write_report(run: dict, observed, result, stopped: str | None) -> dict:
    diagnosis = result.diagnosis
    metrics = observed.metrics
    impact = {
        "lowest_checkout_success_pct": min(metrics["checkout_success_pct"]["points"].values()),
        "highest_error_rate_pct": max(metrics["error_rate_pct"]["points"].values()),
        "slowest_p95_ms": max(metrics["latency_p95_ms"]["points"].values()),
    }
    return {
        "title": observed.alert["title"], "raised_at": observed.alert["raised_at"],
        "summary": diagnosis["summary"] if diagnosis else "No conclusion had enough evidence to report.",
        "causes": [{"id": c, "meaning": CAUSES[c]} for c in diagnosis["causes"]] if diagnosis else [],
        "confidence": diagnosis["confidence"] if diagnosis else None,
        "evidence": diagnosis["evidence"] if diagnosis else [],
        "fixes": [{"id": f, "meaning": FIXES[f]} for f in diagnosis["fixes"]] if diagnosis else [],
        "impact": impact, "review": result.review, "review_text": REVIEW_TEXT[result.review] if diagnosis else "",
        "review_reason": result.review_reason, "gaps": list(result.gaps), "stopped": stopped,
    }
