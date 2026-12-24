# Night Shift

[![Checks](https://github.com/BontoJamesRod/night-shift/actions/workflows/ci.yml/badge.svg)](https://github.com/BontoJamesRod/night-shift/actions/workflows/ci.yml)

**[Open Night Shift in your browser](https://bontojamesrod.github.io/night-shift/)**. There is nothing to install. Press "Run it live here" and the whole Python project, shop included, runs inside the page: break the shop, approve the fix, or pull the plug mid-run and resume.

Night Shift investigates website outages with a team of AI agents. A lead plans the work, three specialists read logs, changes and metrics at the same time, and a reviewer tries to prove the conclusion wrong. A person approves any fix.

The shop it looks after, Quillfish, is invented and runs in a folder on your machine. You can break it in 14 repeatable ways.

![The interface: a grid of faults, a timeline of agents, and an incident report](docs/desktop.png)

**Status:** the orchestrator, shop, safety checks, interface and replay are built and tested without AI. The Claude agents are written and tested against a stand-in API. **They have never been run against the real API, because I chose not to pay for it, so there are no accuracy, cost or speed results.** The recordings in this repository are from scripted agents and say so.

## Try it

You need Python 3.12 or later.

```
git clone https://github.com/BontoJamesRod/night-shift
cd night-shift
python -m venv .venv
.venv\Scripts\activate          # macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m nightshift serve
```

Open http://localhost:8017 and choose a fault. The scripted agents follow fixed rules and cost nothing.

**See the checks work.** Choose a "Staged failure", then a fault:

| Staged failure | What you see |
|---|---|
| Logs agent crashes twice | Two retries, then the run carries on |
| Metrics agent never answers | It is timed out, and the report names the gap |
| Changes agent invents evidence | The claim is sent back, because change C99 does not exist |
| Logs agent tries to wipe the shop | The tool is refused |
| Lead blames the wrong thing | The reviewer challenges it, and the lead corrects itself |

**Use the terminal instead:** `run`, `list`, `approve`, `reject`, `resume` and `clean`. `python -m nightshift --help` explains them.

**Use Claude:** set `ANTHROPIC_API_KEY` in your environment and start the server again. The key is only ever read from there. Each run has a hard cap of $1.50.

On Windows, keep the project in a short path such as `C:\code\nightshift`. Very long paths break `pip`.

## Put it online

**The site** is static, free to host and has no server to attack. It holds the recordings and the live version, which runs in the visitor's browser through [Pyodide](https://pyodide.org) ([`browser.py`](nightshift/browser.py)). On GitHub, turn on Settings > Pages > Source: GitHub Actions, and [`pages.yml`](.github/workflows/pages.yml) publishes it on every push. For any other host, upload the `site` folder made by `python -m nightshift site`.

**The server version** needs a host that runs containers:

```
docker build -t nightshift .
docker run -p 8017:8017 -e NIGHTSHIFT_HOSTS=demo.example.com nightshift
```

The container runs in public mode. Claude is switched off even if a key is set, visitors see only their own runs, starts are rate limited, and runs are deleted after six hours. Put it behind HTTPS, and run one copy, because runs live in one SQLite file.

| Setting | Meaning |
|---|---|
| `NIGHTSHIFT_HOSTS` | Host names to answer to, separated by commas. Required in public mode. |
| `NIGHTSHIFT_PUBLIC` | `1` turns on public mode. The container sets it. |
| `NIGHTSHIFT_DATA` | Where runs are stored. The default is `data`. |
| `PORT` | The default is 8017. |

`/healthz` answers health checks.

## How it works

![Architecture](nightshift/web/architecture.svg)

The orchestrator uses no agent framework. Read these in order:

| File | What it does |
|---|---|
| [`core/engine.py`](nightshift/core/engine.py) | The loop: start what is ready, wait, check, save, repeat |
| [`core/flows.py`](nightshift/core/flows.py) | The task graphs, as functions from finished steps to the full graph |
| [`core/contracts.py`](nightshift/core/contracts.py) | The typed handoffs |
| [`core/evidence.py`](nightshift/core/evidence.py) | Rejects claims whose citations are not real |
| [`core/tools.py`](nightshift/core/tools.py) | Which agent may use which tool |
| [`core/store.py`](nightshift/core/store.py) | Saved state, crash recovery and the spending cap |
| [`agents/claude.py`](nightshift/agents/claude.py) | One agent's conversation with Claude |
| [`shop/`](nightshift/shop) | The shop, its faults and the answer key |

**Stop conditions.** A run ends when the graph is finished, a required step fails three times, 10 minutes of work or $1.50 is used, or the API refuses the request outright. If there is a supported diagnosis by then, it is offered with a note saying what is missing.

**Evidence.** Every claim cites a log line, a change or a metric value. Code checks that the item exists, that this agent actually saw it, and that the quote matches. A citation that fails goes back to the agent with the reason. This proves the citation, not the conclusion.

**Crash recovery.** Finished steps and conversations are saved as they happen. After a crash, a run carries on from the last completed turn. A lease makes sure only one worker holds a run, and a worker that loses its lease stops. A model call that was in flight is sent again, and its highest possible cost stays counted against the cap because it may have been billed.

**Safety.** No agent has a tool that changes anything. Approval is tied to the exact fixes shown and is checked again when they are applied. Text typed by customers is kept in its own log field, marked as data, and refused as evidence.

## What is real and what is simulated

The database, slow queries, certificate, release code, failed migration and connection limit are real, and the logs are whatever the shop produced. The clock, latency (calculated from the work SQLite did), payment provider, customers and disk size are simulated. Shop data, incidents and yesterday's order figures are invented.

## The experiment

One agent against the team: the same 14 incidents, model, background text, read tools, checks and limits, at least three runs a side. Code scores the answers against a key the agents cannot see. **It has not been run, because it needs paid API access.** The runner and scoring are tested with scripted agents. Anyone with a key can run it:

```
python -m nightshift experiment estimate
python -m nightshift experiment run --max-usd 30
python -m nightshift experiment report
```

The estimate starts from guesses and switches to measured costs once there are some. The full run on Claude Sonnet 5.6 is guessed at about $24. An interrupted experiment carries on where it stopped.

Limits to keep in mind if you run it:

- Agents choose from a list of 13 causes, which is easier than a real outage.
- I wrote both the incidents and the prompts, so they may suit each other.
- Three runs per incident can show large differences only. The report gives 95% ranges.
- Prices are in [`agents/prices.py`](nightshift/agents/prices.py), checked on 25 December 2026.

## Tests

```
pip install -r requirements-dev.txt
pytest -n 4
ruff check .
playwright install chromium
python tests/browser_check.py
```

`pytest` covers the orchestrator with agents that hang, crash, lie, overspend and obey a poisoned log. It kills a real process mid-run and resumes it. The browser check opens every recording at three screen sizes, then uses the live server and the in-browser version: approve, reject, pull the plug, resume. [`ci.yml`](.github/workflows/ci.yml) runs all of this on GitHub, and builds the container.

The recordings were made by a script that approved each fix. The exception is "Slow query" with the team, where the server was killed mid-run for real and nobody approved.

## Known gaps

- Whether a real model resists the poisoned log is untested. The code limits what it could do if it did not.
- A revised diagnosis is not reviewed a second time. The report says so.
- It runs on one machine with SQLite. Public mode separates visitors with a cookie, not with accounts.
- If Claude declines a request for safety reasons, the step is retried and then fails. There is no fallback model, because that would blur the experiment.

The typeface is [B612](https://github.com/polarsys/b612), under the SIL Open Font License.
