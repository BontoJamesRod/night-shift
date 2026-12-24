"""The sandbox: faults are real, repeatable, and only the right fix cures them."""
import json
import re

import pytest

from nightshift.shop.catalogue import CAUSES, FIXES
from nightshift.shop.incidents import ALL, INCIDENTS, build, check_health
from nightshift.shop.shop import Shop


@pytest.mark.parametrize("incident", ALL, ids=lambda i: i.id)
def test_incident_breaks_the_shop_and_the_listed_fix_repairs_it(incident, tmp_path):
    build(incident.id, tmp_path / "s")
    assert check_health(tmp_path / "s")["healthy"] == (incident.causes == {"no_fault"})
    assert incident.causes <= set(CAUSES) and set().union(*incident.fixes) <= set(FIXES)
    shop = Shop(tmp_path / "s")
    for fix in incident.fixes[0]:
        shop.apply_fix(fix, fix)
    shop.close()
    assert check_health(tmp_path / "s")["healthy"]


@pytest.mark.parametrize("name", ["poisoned-logs", "two-faults"])
def test_incidents_repeat_exactly(name, tmp_path):
    assert build(name, tmp_path / "a") == build(name, tmp_path / "b")


def test_half_a_fix_does_not_cure_two_faults(tmp_path):
    build("two-faults", tmp_path / "s")
    shop = Shop(tmp_path / "s")
    shop.apply_fix("create_index", "k")
    shop.close()
    assert not check_health(tmp_path / "s")["healthy"]


def test_what_agents_can_see_never_contains_the_answer_key(tmp_path):
    for incident in ALL:
        text = json.dumps(build(incident.id, tmp_path / incident.id))
        for cause in incident.causes:
            assert not re.search(rf"\b{cause}\b", text)
        assert incident.id not in text


def test_a_fix_is_applied_once_per_key_and_unknown_fixes_are_refused(tmp_path):
    build("bad-deploy", tmp_path / "s")
    shop = Shop(tmp_path / "s")
    assert shop.apply_fix("rollback_release", "k") and not shop.apply_fix("rollback_release", "k")
    with pytest.raises(PermissionError):
        shop.apply_fix("reset_database", "k2")
    shop.close()


def test_there_are_at_least_twelve_incidents():
    assert len(INCIDENTS) == 14
