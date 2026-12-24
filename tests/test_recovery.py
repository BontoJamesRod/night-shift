"""Kill a real process half-way, then carry on."""
import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import of, types

from nightshift.core.store import LEASE_SECONDS, Budget, RunBusy, Store

WORKER = Path(__file__).parent / "crash_worker.py"


def start(home, hang_on, *more):
    return subprocess.Popen([sys.executable, str(WORKER), str(home), hang_on, *more], stdout=subprocess.PIPE, text=True)


def test_a_killed_run_resumes_without_repeating_finished_steps(tmp_path):
    worker = start(tmp_path, "review")
    run_id = worker.stdout.readline().split()[1]
    assert worker.stdout.readline().strip() == "HANGING"
    store = Store(tmp_path / "night.db")
    with pytest.raises(RunBusy):                        # nobody else may touch it while it is alive
        store.take_lease(run_id)
    worker.kill()                                       # no cleanup, no goodbye
    worker.wait()
    assert set(store.steps(run_id)) == {"plan", "logs", "changes", "metrics", "diagnose"}
    assert store.run(run_id)["status"] == "running"
    time.sleep(LEASE_SECONDS + 0.3)
    assert store.is_interrupted(store.run(run_id))

    output = start(tmp_path, "nothing", run_id).communicate(timeout=60)[0]
    assert "STATUS awaiting_approval" in output
    started = (tmp_path / "started.txt").read_text().split()
    assert sorted(started) == sorted(["plan", "logs", "changes", "metrics", "diagnose", "review", "review"])
    assert (tmp_path / "continued.txt").read_text() == "1"      # and mid-step, it carried on from the saved turn
    events = store.events(run_id)
    assert set(of(events, "run_resumed")[0]["data"]["kept"]) == {"plan", "logs", "changes", "metrics", "diagnose"}
    assert types(events).count("alert_received") == 1
    budget = Budget(store, run_id, 1)                   # the call that was cut off still counts against the cap
    assert budget.used() == pytest.approx(0.05) and budget.confirmed() == 0


def test_a_crash_between_applying_and_recording_a_fix_does_not_apply_it_twice(go, monkeypatch):
    run, _, engine = go("connection-leak")
    real = go.store.event

    def power_cut(run_id, type, node=None, **data):
        if type == "fix_applied":
            raise KeyboardInterrupt
        return real(run_id, type, node, **data)
    monkeypatch.setattr(go.store, "event", power_cut)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(engine.decide(run["id"], True, "tester", run["proposal"]["code"]))
    monkeypatch.setattr(go.store, "event", real)
    assert go.store.run(run["id"])["status"] == "applying"
    run = asyncio.run(engine.run(run["id"]))
    applied = of(go.store.events(run["id"]), "fix_applied")
    assert len(applied) == 1 and applied[0]["data"]["already_done"] and run["status"] == "finished"


def test_running_a_finished_run_again_does_nothing(go):
    run, events, engine = go("false-alarm")
    asyncio.run(engine.run(run["id"]))
    assert len(go.store.events(run["id"])) == len(events)


def test_the_same_run_cannot_be_worked_on_twice_in_one_process(go):
    """Two clicks on Resume used to start two workers that wrecked each other's sandbox."""
    engine = go.engine()
    run_id = engine.create("disk-full")

    async def both():
        return await asyncio.gather(engine.run(run_id), engine.run(run_id), return_exceptions=True)
    first, second = asyncio.run(both())
    assert first["status"] == "awaiting_approval" and isinstance(second, RunBusy)
    assert types(go.store.events(run_id)).count("report") == 1


def test_a_worker_that_lost_its_lease_stops(go):
    """A laptop that slept through its lease must not carry on beside the worker that took over."""
    class Slow:
        async def run(self, ctx):
            await asyncio.sleep(30)
    engine = go.engine(lead=Slow())
    run_id = engine.create("disk-full")

    async def taken_over():
        task = asyncio.create_task(engine.run(run_id))
        await asyncio.sleep(0.5)
        go.store.update_run(run_id, lease_owner="someone else")
        return await asyncio.wait_for(task, 5)
    with pytest.raises(RunBusy):
        asyncio.run(taken_over())
    assert go.store.run(run_id)["lease_owner"] == "someone else"


def test_a_half_written_sandbox_is_rebuilt(go, tmp_path):
    engine = go.engine()
    run_id = engine.create("disk-full")
    (tmp_path / "shops" / run_id).mkdir(parents=True)
    (tmp_path / "shops" / run_id / "observed.part").write_text('{"alert":')
    assert asyncio.run(engine.run(run_id))["status"] == "awaiting_approval"
