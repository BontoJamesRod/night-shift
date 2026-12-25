# Ten questions an interviewer will ask

Read the code before you use these answers. Only say what you can show.

**1. Why not use LangGraph or another framework?**
I wanted to be able to explain every line. The core is a loop, a graph function and a SQLite file. For a team product I would look at a framework or a workflow engine such as Temporal, mainly for operations and support. The cost of my choice is that I own the bugs.

**2. Is several agents really better than one?**
Not here. I ran both on 14 faults, three times each, with a small open model. One agent was right in 35 of 42 runs and the team in 24, and the team used over three times the tokens. When I looked into it, the lead was right in 30 runs before the reviewer spoke. The reviewer repaired 5 answers and spoiled 11, because this model gives way when challenged. Handoffs also lose detail. I would start with one agent, and add others only when work truly splits, when agents need different permissions, or when a stronger model does the checking. I have not tested that last idea, and I have not tested Claude.

**3. What happens if the process dies halfway?**
Each finished step is saved in the same transaction as its event. The graph is calculated from saved steps, so a restart rebuilds it. Conversations are saved after each turn. A call in flight is lost and may be paid for twice, so I keep counting its highest possible cost. A test kills a real process to prove this. A lease stops two workers from sharing a run. An early version got that wrong: starting the same run twice in one process wrecked its sandbox, so now each worker holds its own token.

**4. How do you stop agents making things up?**
Each claim needs a citation. Code checks that it exists, that this agent saw it, and that the quote matches. That catches invented evidence. It does not catch a wrong conclusion from real evidence, which is what the reviewer is for. The reviewer can be wrong too.

**5. How do you handle prompt injection in the logs?**
I assume the model might be fooled. Customer text sits in a separate field and cannot be used as evidence. No agent has a tool that changes anything. A person approves an exact list of allowed fixes. A test uses a scripted agent that obeys the attack, and it gets nowhere. I cannot say whether a real model would obey, because in the real runs no agent came across the planted text. The remaining risk is an attacker misleading the diagnosis in subtler ways, or persuading the person.

**6. How does the spending cap work with agents running in parallel?**
Before each call I set aside the most it could cost, then replace that with the real cost. Checking only what has already been spent would let three calls pass the check together and overshoot. The downside is that a run can stop slightly before the cap.

**7. How do you know the comparison is fair?**
Both sides use the same model, background text, tools, checks and limits per step, and each pair ran on the same machine. Code does the scoring, not a model. The weak points: I wrote both the incidents and the prompts, the cause list makes it multiple choice, three runs per incident is small, and I picked the model from a trial that used two of the same incidents. Time is the least fair measure, because those machines answer one request at a time, so the team's parallel steps could not help. My explanation of why the team lost came after I saw the scores, so it needs its own test.

**8. Why does the reviewer only get one round?**
Two agents can disagree forever, and each round costs money. After one challenge the lead decides again. If it keeps the same answer, the report is marked as disputed, and the person sees both sides. The experiment showed the weak spot: with a small model, one challenge was often enough to change a right answer.

**9. What would you change for production?**
The demo can already go online: public mode separates visitors, limits runs and never uses a key. For real incidents I would add real log, metric and deploy connections with read-only credentials, a proper queue and database, sign-in with an audit trail, and alerts on cost and failure rate. I would begin by only suggesting causes, with no fixes at all, and compare it with what the on-call engineers found.

**10. What was hard, and how much did AI help?**
I directed the project and an AI coding tool, Claude Code, wrote most of the code. One bug from the build: the scripted lead crashed in its second round because the reviewer's output has a different shape from a specialist's, and only the test for a wrong first diagnosis caught it. *(Add what you decided, changed or found yourself. An interviewer will follow up on this one.)*
