"""The staged failures offered in the interface: each must be caught, and visibly."""
import pytest
from conftest import of, types

from nightshift.agents.scripted import MISHAPS, RuleAgent
from nightshift.shop.incidents import INCIDENTS


def staged(go, mishap, incident="bad-deploy"):
    role = MISHAPS[mishap][1]
    limits = {"step_s": 0.5} if mishap == "hang" else None
    return go(incident, limits=limits, **{role: RuleAgent(role, mishap=mishap)})


def causes(events):
    return {c["id"] for c in of(events, "report")[0]["data"]["causes"]}


@pytest.mark.parametrize("mishap", MISHAPS)
def test_the_team_still_finds_the_cause(mishap, go):
    run, events, _ = staged(go, mishap)
    assert run["status"] == "awaiting_approval" and causes(events) == {"bad_release"}


def test_each_failure_leaves_its_mark(go):
    events = {m: staged(go, m)[1] for m in MISHAPS}
    assert len(of(events["crash"], "node_retry")) == 2
    assert "metrics" in of(events["hang"], "report")[0]["data"]["gaps"][0]
    assert "C99 does not exist" in of(events["invent"], "output_rejected")[0]["data"]["problems"][0]
    assert of(events["overreach"], "tool_denied")[0]["data"]["tool"] == "reset_database"
    assert of(events["misjudge"], "report")[0]["data"]["review"] == "revised"


@pytest.mark.parametrize("incident", INCIDENTS)
def test_the_reviewer_catches_a_wrong_lead_on_every_incident(incident, go):
    _, events, _ = staged(go, "misjudge", incident)
    assert of(events, "report")[0]["data"]["review"] == "revised" and causes(events) == INCIDENTS[incident].causes


def test_nothing_changes_the_shop_without_approval(go):
    for mishap in MISHAPS:
        assert "fix_applied" not in types(staged(go, mishap)[1])
