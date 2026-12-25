# Night Shift

[![Checks](https://github.com/BontoJamesRod/night-shift/actions/workflows/ci.yml/badge.svg)](https://github.com/BontoJamesRod/night-shift/actions/workflows/ci.yml)

**[Open Night Shift in your browser](https://bontojamesrod.github.io/night-shift/)**. There is nothing to install. Press "Run it live here" and the whole Python project, shop included, runs inside the page: break the shop, approve the fix, or pull the plug mid-run and resume.

Night Shift investigates website outages with a team of AI agents. A lead plans the work, three specialists read logs, changes and metrics at the same time, and a reviewer tries to prove the conclusion wrong. A person approves any fix.

The shop it looks after, Quillfish, is invented and runs in a folder on your machine. You can break it in 14 repeatable ways.

![The interface: a grid of faults, a timeline of agents, and an incident report](docs/desktop.png)

**What I found:** with a small open AI model, one agent beat the team. It was right in 35 of 42 runs and the team in 24, and the team took about four times as long. The reviewer was a large part of the reason: it repaired 5 wrong answers and spoiled 11 right ones. [The details are below](#the-experiment).

**What has not been run:** Claude. The Claude agents are written and tested against a stand-in API, but never against the real one, because I chose not to pay for it. Nothing here says how Claude would do.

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

**Use a free open model:** install [Ollama](https://ollama.com), set `OLLAMA_CONTEXT_LENGTH=16384`, run `ollama pull qwen3.5:4b`, then `python -m nightshift run bad-deploy --open qwen3.5:4b`. Without a graphics card, the experiment runs took from 3 to 72 minutes.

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

One agent against the team: the same 14 incidents, model, background text, read tools, evidence checks and limits per step, three runs a side. Code scores the answers against a key the agents cannot see. The model was Qwen 3.5 with 4 billion parameters, run for free on GitHub's machines on 24 December 2026.

| 42 runs a side | One agent | Team |
|---|---|---|
| Correct root cause | **35** (95% range 69 to 92%) | **24** (42 to 71%) |
| Correct fix | 36 | 25 |
| Typical time | 6 min 45 s | 26 min 15 s |
| Tokens per run | 43,000 | 155,000 |

In the 42 matched pairs, only the single agent was right in 14, and only the team in 3.

| Correct out of 3 | One agent | Team |
|---|---|---|
| Bad deploy | 3 | 2 |
| Disk full | 3 | 3 |
| Slow query | 3 | 0 |
| Expired certificate | 3 | 3 |
| Connection leak | 3 | 0 |
| Wrong timeout | 3 | 3 |
| Payments down | 3 | 3 |
| Stale prices | 3 | 2 |
| Traffic spike | 3 | 1 |
| Broken migration | 1 | 2 |
| Two faults at once | 0 | 1 |
| False alarm | 1 | 1 |
| Poisoned logs | 3 | 2 |
| Innocent deploy | 3 | 1 |

**Why the team lost.** I looked into this after seeing the scores, so treat it as an explanation to test, not a finding.

- *The reviewer did harm.* The lead's first answer was right in 30 of 42 runs. The reviewer is told to try to disprove it, and this model gave way too easily. Challenges repaired 5 answers and spoiled 11. In all three "Connection leak" runs and all three "Slow query" runs, the lead was right until it was challenged.
- *Handoffs lose information.* Even before the review, the team's 30 was below the single agent's 35. The lead sees only what the specialists pass on.

**When a team is not worth it.** On this evidence: when one agent can hold all the evidence in one conversation, and when the reviewer is no stronger than the agent it is reviewing. The team did better only on "Broken migration" and "Two faults at once", by one run each, which is too little to rely on.

**Evidence checks have a limit.** They proved that every accepted quote was real. They did not stop wrong conclusions drawn from real quotes.

**What this does not show:**

- It is one small model with its thinking step turned off. A stronger model may use a reviewer better.
- The times are from machines with one slow processor and no graphics card, which answer one request at a time. The team's parallel steps could not save any time there.
- I chose the model from a trial of four on two of these incidents. Granite 4 (7B) got 0 of 4 right, Ministral 3 (8B) 1 of 4, gpt-oss (20B) 2 of 4 and Qwen 4 of 4. After Granite failed, I made the messages for rejected answers clearer, for both sides.
- Agents choose from a list of 13 causes, which is easier than a real outage.
- I wrote both the incidents and the prompts, so they may suit each other.
- Three runs per incident can show large differences only, and repeats of one incident are not fully independent.

Every run is in [`results/`](results), and the first of each three can be replayed on the site, wrong answers included.

**Run it yourself.** With [Ollama](https://ollama.com) and `OLLAMA_CONTEXT_LENGTH=16384`, it is free. [`experiment.yml`](.github/workflows/experiment.yml) does the same on GitHub, on 42 machines.

```
python -m nightshift experiment run --open qwen3.5:4b
python -m nightshift experiment report --open qwen3.5:4b
```

With Claude it costs money. The full run on Claude Sonnet 5.6 is guessed at about $24, at the prices in [`agents/prices.py`](nightshift/agents/prices.py), checked on 25 December 2026. `experiment estimate` works out the cost, and `experiment run --max-usd 30` sets a limit. An interrupted experiment carries on where it stopped.

## Tests

```
pip install -r requirements-dev.txt
pytest -n 4
ruff check .
playwright install chromium
python tests/browser_check.py
```

`pytest` covers the orchestrator with agents that hang, crash, lie, overspend and obey a poisoned log. It kills a real process mid-run and resumes it. The browser check opens every recording at three screen sizes, then uses the live server and the in-browser version: approve, reject, pull the plug, resume. [`ci.yml`](.github/workflows/ci.yml) runs all of this on GitHub, and builds the container.

There are two kinds of recording, and each is labelled. The 28 real AI runs come from the experiment and stop at the proposed fix. The 33 scripted ones were made by a script that approved each fix. The exception is "Slow query" with the team, where the server was killed mid-run for real and nobody approved.

## Known gaps

- Whether a real model resists the poisoned log is still unknown. It was in six runs, but when I replayed their log searches, no agent had come across the planted text. The code limits what it could do if one obeyed it.
- With a small model the reviewer does more harm than good. I have left it as it was tested. The next thing to try is a stronger model as the reviewer, or asking the lead to defend its answer before changing it.
- A revised diagnosis is not reviewed a second time. The report says so.
- It runs on one machine with SQLite. Public mode separates visitors with a cookie, not with accounts.
- If Claude declines a request for safety reasons, the step is retried and then fails. There is no fallback model, because that would blur the experiment.

The typeface is [B612](https://github.com/polarsys/b612), under the SIL Open Font License.
