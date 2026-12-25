"""The experiment's bookkeeping, checked with scripted agents. These are not results."""
import asyncio

import pytest

from nightshift import experiment
from nightshift.agents.scripted import RuleAgent
from nightshift.core.engine import Engine


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for name in ("DATA", "RESULTS"):
        monkeypatch.setattr(experiment, name, tmp_path)
    monkeypatch.setattr(experiment, "record", lambda *a, **k: None)
    monkeypatch.setattr(experiment, "engine_for", lambda store, kind, model, limits: Engine(store, tmp_path / "shops", RuleAgent, limits))
    return tmp_path


def test_runs_are_scored_saved_and_not_repeated(lab, capsys):
    run = lambda: asyncio.run(experiment.run_all("m", ["bad-deploy", "false-alarm"], 1, 10, "scripted"))
    run()
    rows = experiment.load("m")
    assert len(rows) == 4 and all(r["correct"] and r["fix_correct"] for r in rows)
    run()
    assert len(experiment.load("m")) == 4


def test_the_money_limit_stops_new_runs(lab, capsys):
    asyncio.run(experiment.run_all("m", ["bad-deploy"], 1, 1.0))      # less than one run's cap
    assert experiment.load("m") == [] and "Stopped early" in capsys.readouterr().out


def answer(causes, fixes):
    return [{"type": "report", "data": {"causes": [{"id": c} for c in causes], "fixes": [{"id": f} for f in fixes], "review": "upheld"}}]


@pytest.mark.parametrize("causes, fixes, correct, partly, fix_ok", [
    (["bad_config", "missing_index"], ["create_index", "revert_config"], True, False, True),
    (["bad_config"], ["revert_config"], False, True, False),
    (["dns_failure"], ["scale_out"], False, False, False),
    ([], [], False, False, False)])
def test_scoring(causes, fixes, correct, partly, fix_ok):
    s = experiment.score({"incident": "two-faults", "reason": None}, answer(causes, fixes))
    assert (s["correct"], s["partly"], s["fix_correct"]) == (correct, partly, fix_ok)


def test_saying_nothing_does_not_count_as_spotting_a_false_alarm():
    s = experiment.score({"incident": "false-alarm", "reason": None}, answer([], []))
    assert not s["correct"] and not s["fix_correct"]


def test_a_single_agent_win_is_reported_as_one():
    row = lambda flow, ok, usd: {"incident": "bad-deploy", "flow": flow, "correct": ok, "partly": False, "fix_correct": ok, "seconds": 5, "usd": usd, "repeat": 0, "model": "m", "date": "d"}
    assert experiment.summarise([row("single", True, .1), row("team", False, .3)])["incidents"][0]["better"] == "single"
    assert experiment.summarise([row("single", True, .1), row("team", True, .3)])["incidents"][0]["better"] == "single, on cost"


def test_intervals_are_wide_for_few_runs():
    low, high = experiment.wilson(3, 3)
    assert low < 0.5 and high == pytest.approx(1)


def test_a_run_where_no_model_answered_is_not_a_result(lab, capsys):
    asyncio.run(experiment.run_all("m", ["bad-deploy"], 1, 10, "open"))      # the scripted stand-ins never call a model
    assert experiment.load("m") == [] and "no model ever answered" in capsys.readouterr().out


def test_results_from_several_machines_are_joined_once(lab, tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(experiment, "RECORDINGS", tmp_path / "kept")
    (tmp_path / "kept").mkdir()
    parts = tmp_path / "parts"
    for machine in range(3):
        (parts / str(machine)).mkdir(parents=True)
        row = {"incident": "bad-deploy", "flow": "team", "repeat": machine % 2, "run_id": f"r{machine}"}
        (parts / str(machine) / "runs-m.jsonl").write_text(json.dumps(row) + "\n")
        (parts / str(machine) / f"r{machine}.json").write_text("{}")
    assert experiment.collect("m", parts) == 2 and experiment.collect("m", parts) == 2
    assert [r["run_id"] for r in experiment.load("m")] == ["r0", "r1"]


def test_one_machine_can_run_one_repeat(lab, capsys):
    asyncio.run(experiment.run_all("m", ["false-alarm"], 3, 10, "scripted", only=2))
    assert {r["repeat"] for r in experiment.load("m")} == {2}


def test_the_summary_counts_what_the_reviewer_changed():
    def row(flow, repeat, correct, first=None):
        return {"incident": "bad-deploy", "flow": flow, "repeat": repeat, "model": "m", "date": "d", "usd": 0, "seconds": 1, "correct": correct,
                "partly": False, "fix_correct": correct, **({"first_correct": first} if flow == "team" else {})}
    s = experiment.summarise([row("single", 0, True), row("single", 1, True), row("single", 2, False),
                              row("team", 0, False, True), row("team", 1, True, False), row("team", 2, False, None)])
    assert s["reviewer"] == {"runs": 3, "right_before": 1, "right_after": 1, "repaired": 1, "spoiled": 1}
    assert s["pairs"] == {"both": 1, "only_single": 1, "only_team": 0, "neither": 1}
