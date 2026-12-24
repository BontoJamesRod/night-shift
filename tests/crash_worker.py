"""Run as a real process and killed by test_recovery.py. Counts every step it starts."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from nightshift.agents.scripted import RuleAgent
from nightshift.core.engine import Engine, Limits
from nightshift.core.store import Store

home, hang_on = Path(sys.argv[1]), sys.argv[2]
run_id = sys.argv[3] if len(sys.argv) > 3 else None


class Counted(RuleAgent):
    async def run(self, ctx):
        with open(home / "started.txt", "a") as f:
            f.write(ctx.node.id + "\n")
        if ctx.node.id == hang_on:
            reservation = ctx.budget.reserve(ctx.node.id, 0.05)        # a paid call is in flight...
            ctx.save({"turn": 1})
            print("HANGING", flush=True)
            await asyncio.sleep(60)                                     # ...when the process is killed
            ctx.budget.settle(reservation, 0.01, {})
        if ctx.node.id == "review" and ctx.saved:
            with open(home / "continued.txt", "w") as f:
                f.write(str(ctx.saved["turn"]))
        return await super().run(ctx)


engine = Engine(Store(home / "night.db"), home / "shops", Counted, Limits(backoff_s=0.01))
run_id = run_id or engine.create("bad-deploy")
print("RUN", run_id, flush=True)
print("STATUS", asyncio.run(engine.run(run_id))["status"], flush=True)
