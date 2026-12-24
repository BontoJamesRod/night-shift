# Ten questions an interviewer will ask

Read the code before you use these answers. Only say what you can show.

**1. Why not use LangGraph or another framework?**
I wanted to be able to explain every line. The core is a loop, a graph function and a SQLite file. For a team product I would look at a framework or a workflow engine such as Temporal, mainly for operations and support. The cost of my choice is that I own the bugs.

**2. Is several agents really better than one?**
I do not know for this project. I built an experiment to measure it, but I have not run it because it needs paid API access. What I have shown is that the orchestration works: parallel steps, limits, recovery and safety checks, all tested with scripted agents. My expectation, not a result, is that one agent wins on simple faults, because the evidence fits in one conversation and the team pays for extra handoffs. A team should earn its cost when work can be split, when agents need different permissions, or when a second opinion catches expensive mistakes.

**3. What happens if the process dies halfway?**
Each finished step is saved in the same transaction as its event. The graph is calculated from saved steps, so a restart rebuilds it. Conversations are saved after each turn. A call in flight is lost and may be paid for twice, so I keep counting its highest possible cost. A test kills a real process to prove this. A lease stops two workers from sharing a run. An early version got that wrong: starting the same run twice in one process wrecked its sandbox, so now each worker holds its own token.

**4. How do you stop agents making things up?**
Each claim needs a citation. Code checks that it exists, that this agent saw it, and that the quote matches. That catches invented evidence. It does not catch a wrong conclusion from real evidence, which is what the reviewer is for. The reviewer can be wrong too.

**5. How do you handle prompt injection in the logs?**
I assume the model might be fooled. Customer text sits in a separate field and cannot be used as evidence. No agent has a tool that changes anything. A person approves an exact list of allowed fixes. A test uses an agent that obeys the attack, and it gets nowhere. The remaining risk is an attacker misleading the diagnosis in subtler ways, or persuading the person.

**6. How does the spending cap work with agents running in parallel?**
Before each call I set aside the most it could cost, then replace that with the real cost. Checking only what has already been spent would let three calls pass the check together and overshoot. The downside is that a run can stop slightly before the cap.

**7. How do you know the comparison is fair?**
Both sides use the same model, background text, tools, checks and limits, in shuffled order. Code does the scoring, not a model. The weak points are that I wrote both the incidents and the prompts, the cause list makes it multiple choice, and three runs per incident is a small sample.

**8. Why does the reviewer only get one round?**
Two agents can disagree forever, and each round costs money. After one challenge the lead decides again. If it keeps the same answer, the report is marked as disputed, and the person sees both sides.

**9. What would you change for production?**
The demo can already go online: public mode separates visitors, limits runs and never uses a key. For real incidents I would add real log, metric and deploy connections with read-only credentials, a proper queue and database, sign-in with an audit trail, and alerts on cost and failure rate. I would begin by only suggesting causes, with no fixes at all, and compare it with what the on-call engineers found.

**10. What was hard, and how much did AI help?**
I directed the project and an AI coding tool, Claude Code, wrote most of the code. One bug from the build: the scripted lead crashed in its second round because the reviewer's output has a different shape from a specialist's, and only the test for a wrong first diagnosis caught it. *(Add what you decided, changed or found yourself. An interviewer will follow up on this one.)*
