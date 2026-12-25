# Two-minute demo

Before you start: run `python -m nightshift serve`, open http://localhost:8017, set "Using" to "Scripted agents, no AI", and have `core/engine.py` open in an editor. Say out loud that these agents are scripted, and that the results at the end are from real AI.

| Time | Do | Say |
|---|---|---|
| 0:00 | Show the grid of faults | "This is a small shop I can break in 14 ways. A team of agents finds out why, and I decide on the fix." |
| 0:10 | Choose "Two faults at once" | "The lead plans, then three specialists work at the same time. Each sees only its own data." |
| 0:25 | Under "Try the shop yourself", press Check out | "This is the real broken shop. Payment fails." |
| 0:35 | Press Approve fix, then Check out again | "Nothing changed until I approved. Now fresh customers go through, and checkout works." |
| 0:50 | Set "Staged failure" to "Changes agent invents evidence", choose "Bad deploy", select the Changes bar | "This agent cites a change that does not exist. Code checks every citation, so the claim is sent back." |
| 1:05 | Set it to "Lead blames the wrong thing" and choose "Stale prices" | "The lead is wrong on purpose. The reviewer finds a log line it cannot explain, and the lead corrects itself. The reviewer gets one challenge, so they cannot argue forever." |
| 1:25 | Set it to "None", choose "Slow query", press Ctrl+C in the terminal after two seconds. Start the server again and press Resume | "I just stopped it mid-run. Finished steps are kept, and only the interrupted ones start again." |
| 1:45 | Show the loop in `engine.py` | "There is no framework. This loop is the orchestrator: start what is ready, wait, check, save." |
| 1:55 | Scroll to "Is a team worth it?" | "Then I tested it with a real open model. One agent got 35 of 42 right and my team got 24. The reviewer talked the lead out of 11 right answers. So for this job, with this model, I would use one agent." |

If the live restart feels risky, replay the "Slow query" team recording. It was made by killing the server for real, and shows the restart as a dotted line.
