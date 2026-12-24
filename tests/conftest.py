import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from nightshift.agents.scripted import RuleAgent
from nightshift.core.engine import Engine, Limits
from nightshift.core.store import Store
from nightshift.shop.incidents import build as real_build

_built: dict = {}


def cached_build(incident, folder):
    """The same incident is always identical (test_shop proves it), so build once and copy."""
    if incident not in _built:
        source = Path(tempfile.mkdtemp(prefix="nightshift-")) / incident
        real_build(incident, source)
        _built[incident] = source
    shutil.copytree(_built[incident], folder)


@pytest.fixture
def go(tmp_path, monkeypatch):
    """Run one incident with some roles replaced by misbehaving agents."""
    monkeypatch.setattr("nightshift.core.engine.build", cached_build)

    class Harness:
        store = Store(tmp_path / "night.db")

        def engine(self, limits=None, **replaced):
            limits = Limits(**{"backoff_s": 0.01, **(limits or {})})
            return Engine(self.store, tmp_path / "shops", lambda role: replaced.get(role) or RuleAgent(role), limits)

        def __call__(self, incident="bad-deploy", flow="team", limits=None, **replaced):
            engine = self.engine(limits, **replaced)
            run_id = engine.create(incident, flow)
            run = asyncio.run(engine.run(run_id))
            return run, self.store.events(run_id), engine

    return Harness()


def types(events):
    return [e["type"] for e in events]


def of(events, type):
    return [e for e in events if e["type"] == type]
