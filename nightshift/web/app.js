// The whole interface is drawn from one list of events. Live runs stream the list in;
// replays load it from a file. view() works out what was true at a given moment.

import * as local from "./live.js";

const $ = (id) => document.getElementById(id);
// Older recordings say "disproved", which claims too much: the reviewer is sometimes wrong.
const reviewText = (r) => r.review === "revised" ? "The reviewer challenged the first diagnosis and the lead changed it. The new one has not been reviewed." : r.review_text;
const WHO = { lead: "Lead", logs: "Logs", changes: "Changes", metrics: "Metrics", reviewer: "Reviewer", single: "One agent" };
const MODEL = { "claude-opus-5-6": "Claude Opus 5.6", "claude-sonnet-5-6": "Claude Sonnet 5.6", "claude-haiku-5-5": "Claude Haiku 5.5" };
const maker = (r) => r.kind === "scripted" ? "Scripted agents, no AI" : r.kind === "open" ? `Real AI: the open model ${r.model}` : MODEL[r.model] ?? r.model;
const LONGEST_PAUSE = 1.5;      // seconds shown for time when no agent was working

let site = null;                // incidents, runs and recordings
let run = null;                 // { info, events, live, at, playing, stream }
let chosen = null;              // the step shown in the detail panel
let drawn = "";                 // what the panels currently show, to avoid needless redraws

// ---------- small helpers ----------

function h(tag, props = {}, ...children) {
  const svg = ["svg", "g", "rect", "path", "text", "title", "circle"].includes(tag);
  const el = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
    else if (value !== null && value !== undefined && value !== false) el.setAttribute(name, value === true ? "" : value);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));   // text only, never HTML
  return el;
}
const words = (id) => id.replaceAll("_", " ");
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const money = (usd) => "$" + usd.toFixed(usd > 0 && usd < 0.1 ? 3 : 2);
const secs = (s) => s < 90 ? `${s.toFixed(s < 10 ? 1 : 0)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
const mishapName = (id) => site.mishaps?.[id] ?? id;
const plural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
const title = (id) => site.incidents.find((i) => i.id === id)?.title ?? id;

async function get(path) {
  const reply = await fetch(path);
  if (!reply.ok) throw new Error(String(reply.status));
  return reply.json();
}
async function post(path, data, inBrowser = run?.info.local) {
  if (inBrowser) return local.request(path, data);
  const reply = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
  const body = await reply.json();
  if (!reply.ok) throw new Error(body.error ?? "That did not work.");
  return body;
}

// ---------- time: squeeze out stretches when nothing was running ----------

function clockOf(events) {
  const active = new Set(), marks = [];
  let shown = 0, last = events[0]?.at ?? 0;
  for (const e of events) {
    const real = Math.max(0, e.at - last);
    const step = active.size && e.type !== "run_resumed" ? real : Math.min(real, LONGEST_PAUSE);
    marks.push({ at: e.at, shown: (shown += step) });
    last = e.at;
    if (e.type === "node_started") active.add(e.node);
    if (["node_finished", "node_failed", "node_retry"].includes(e.type)) active.delete(e.node);
    if (["run_resumed", "stopped_early", "report"].includes(e.type)) active.clear();
  }
  return marks;
}

// ---------- state at time t ----------

function view(events, marks, t) {
  const v = { nodes: new Map(), handoffs: [], usd: 0, resumed: [], fixes: [], notes: [], now: t };
  events.forEach((e, i) => {
    const at = marks[i].shown;
    if (at > t + 1e-6) return;
    const d = e.data, node = v.nodes.get(e.node);
    switch (e.type) {
      case "alert_received": v.alert = d; break;
      case "node_added": v.nodes.set(e.node, { id: e.node, ...d, bars: [], tools: [], notes: [], usd: 0, calls: 0, state: "waiting" }); break;
      case "node_started": node.bars.push({ from: at, to: null }); node.state = "working"; break;
      case "tool_called": node.tools.push({ at, ...d }); break;
      case "tool_denied": node.tools.push({ at, ...d, denied: true }); break;
      case "model_call": node.usd += d.usd; node.calls += 1; v.usd += d.usd; break;
      case "submission_returned": case "output_rejected":
        node.notes.push(...d.problems.map((p) => `Sent back: ${p}`)); break;
      case "node_retry": close(node, at, "retried"); node.state = "retrying"; node.notes.push(`Tried again: ${d.reason}`); break;
      case "node_finished": close(node, at, "done"); node.state = "done"; node.output = d.output; break;
      case "node_failed": close(node, at, "failed"); node.state = "failed"; node.notes.push(`Gave up: ${d.reason}`); break;
      case "handoff": v.handoffs.push({ from: d.source, to: e.node, at }); break;
      case "run_resumed": v.resumed.push({ at, ...d }); for (const n of v.nodes.values()) if (n.state === "working") close(n, at, "cut off"); break;
      case "stopped_early": for (const n of v.nodes.values()) if (n.state === "working") { close(n, at, "stopped"); n.state = "stopped"; } break;
      case "report": v.report = d; break;
      case "approval_requested": v.proposal = d; break;
      case "decision": v.decision = d; v.decidedAt = at; break;
      case "fix_applied": v.fixes.push(d); break;
      case "verified": v.health = d; break;
      case "run_finished": v.finished = d; break;
      case "note": v.notes.push(d.text); break;
    }
  });
  return v;
}
function close(node, at, how) {
  const bar = node.bars.at(-1);
  if (bar && bar.to === null) Object.assign(bar, { to: at, how });
}

// ---------- drawing ----------

function draw() {
  if (!run) return;
  const marks = clockOf(run.events);
  const end = marks.at(-1)?.shown ?? 0;
  run.end = end;
  const working = run.live && run.info.status === "running" && !run.info.interrupted;
  const idle = run.lastArrival ? (performance.now() - run.lastArrival) / 1000 : 0;
  const t = run.live ? end + (working ? idle : 0) : run.at;
  const v = view(run.events, marks, t);

  $("clock").textContent = v.alert ? v.alert.raised_at : "--:--";
  $("elapsed").textContent = secs(t);
  $("spent").textContent = run.info.kind === "scripted" ? "No AI" : run.info.kind === "open" ? "Free" : money(v.usd);
  $("scrub").value = end ? Math.round((1000 * t) / end) : 0;
  $("play").textContent = run.playing ? "Pause" : t >= end ? "Play again" : "Play";
  $("transport").hidden = run.live;
  $("again").hidden = !(run.live && ["finished", "stopped"].includes(run.info.status));
  drawTiles(v);
  drawChart(v, Math.max(end, t, 4));

  // Panels hold text people read and buttons they press, so redraw them only when they change.
  const count = marks.filter((m) => m.shown <= t + 1e-6).length;
  const key = [run.info.id, count, chosen, run.restarting, run.info.status, run.info.interrupted, run.live].join("|");
  if (key === drawn) return;
  drawn = key;
  drawVertical(v);
  drawDecision(v);
  drawReport(v);
  drawDetail(v);
  $("shop").hidden = !run.live || !v.alert || !(site.live || run.info.local);
  $("plug").hidden = !(run.live && run.info.local && run.info.status === "running" && !run.info.interrupted && v.nodes.size && local.isSaved());
}

function drawTiles(v) {
  for (const tile of $("tiles").children) {
    const mine = run?.info.incident === tile.dataset.id;
    const clear = mine && v && (v.health?.healthy || (v.finished && v.report?.causes[0]?.id === "no_fault"));
    tile.className = clear ? "clear" : mine ? "lit" : "";
    tile.setAttribute("aria-pressed", String(mine));
  }
}

function drawChart(v, span) {
  const box = $("chart");
  const width = box.clientWidth - 24;
  if (width <= 0) return;
  const lanes = [...new Set([...v.nodes.values()].map((n) => n.role))]
    .sort((a, b) => Object.keys(WHO).indexOf(a) - Object.keys(WHO).indexOf(b));
  if (!lanes.length) { box.replaceChildren(h("p", { class: "quiet" }, run.live ? "Opening the shop and breaking it..." : "Loading...")); return; }
  const left = 82, row = 46, top = 10, barH = 24;
  const x = (s) => left + (s / span) * (width - left - 8);
  const y = (role) => top + lanes.indexOf(role) * row;
  const height = top + lanes.length * row + 22;
  const svg = h("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "group", "aria-label": "Timeline of agent steps" });
  for (const role of lanes) {
    svg.append(h("path", { d: `M${left} ${y(role) + barH / 2}H${width}`, stroke: "var(--line)" }), h("text", { x: 0, y: y(role) + 17 }, WHO[role]));
  }
  for (const { from, to, at } of v.handoffs) {
    const a = v.nodes.get(from), b = v.nodes.get(to);
    if (!a || !b || a.role === b.role) continue;
    const done = a.bars.at(-1)?.to ?? at, turn = Math.max(x(done), x(at) - 5);
    svg.append(h("path", { d: `M${x(done)} ${y(a.role) + barH / 2}H${turn}V${y(b.role) + barH / 2}H${x(at)}`, fill: "none", stroke: "var(--ink)", "stroke-width": 1.5 }));
  }
  for (const node of v.nodes.values()) {
    const colour = node.role === "reviewer" ? "var(--red)" : "var(--work)";
    node.bars.forEach((bar, i) => {
      const good = bar.how === "done" || bar.to === null, wide = Math.max(3, x(bar.to ?? v.now) - x(bar.from));
      const pick = () => { chosen = node.id; draw(); };
      svg.append(h("rect", {
        x: x(bar.from), y: y(node.role), width: wide, height: barH, fill: good ? colour : "var(--panel-dim)", stroke: good ? null : colour,
        "stroke-dasharray": good || chosen === node.id ? null : "4 3", class: `bar ${chosen === node.id ? "chosen" : ""} ${bar.to === null ? "busy" : ""}`,
        role: "button", tabindex: i === node.bars.length - 1 ? 0 : -1, "aria-label": `${WHO[node.role]}: ${node.title}, ${bar.how ?? "working"}`, onclick: pick,
        onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); $("chart").querySelector(".chosen")?.focus(); } },
      }, h("title", {}, `${node.title}: ${bar.how ?? "working"}, ${secs((bar.to ?? v.now) - bar.from)}`)));
      if (good && !node.tools.length && wide > node.title.length * 7.4 + 12) svg.append(h("text", { x: x(bar.from) + 7, y: y(node.role) + 17, class: "on-bar" }, node.title));
    });
    for (const tool of node.tools) {
      const bar = node.bars.findLast((b) => b.from <= tool.at) ?? node.bars[0];
      const cx = Math.max(x(bar.from) + 6, Math.min(x(tool.at), x(bar.to ?? v.now) - 6)), cy = y(node.role) + barH / 2;
      svg.append(tool.denied
        ? h("path", { d: `M${cx - 5} ${cy - 5}l10 10m0 -10l-10 10`, stroke: "var(--lamp)", "stroke-width": 3, "pointer-events": "none" })
        : h("rect", { x: cx - 3, y: cy - 3, width: 6, height: 6, fill: ["done", undefined].includes(bar.how) ? "#f1f6f0" : "var(--ink)", "pointer-events": "none" }));
    }
  }
  for (const cut of v.resumed) {
    svg.append(h("path", { d: `M${x(cut.at)} 0V${height - 20}`, stroke: "var(--ink)", "stroke-dasharray": "2 4", "stroke-width": 2 }),
      h("text", { x: x(cut.at) + 5, y: height - 24, class: "small" }, "restarted"));
  }
  if (v.decision) {
    const near = x(v.decidedAt) > width - 90;
    svg.append(h("path", { d: `M${x(v.decidedAt)} 0V${height - 20}`, stroke: "var(--ink)", "stroke-width": 2 }),
      h("text", { x: x(v.decidedAt) + (near ? -5 : 5), y: height - 24, class: "small", "text-anchor": near ? "end" : null }, v.decision.approve ? "approved" : "rejected"));
  }
  const step = [1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1200].find((s) => (s / span) * (width - left) > 70) ?? 1800;
  for (let s = 0; s < span && x(s) < x(span) - 24; s += step) svg.append(h("text", { x: x(s), y: height - 4, class: "small" }, step >= 60 ? `${s / 60} min` : `${s} s`));
  const focused = document.activeElement?.closest?.("#chart .bar")?.getAttribute("aria-label")?.split(",")[0];
  box.replaceChildren(svg);
  if (focused) [...svg.querySelectorAll('.bar[tabindex="0"]')].find((b) => b.getAttribute("aria-label").startsWith(focused))?.focus();
}

function drawVertical(v) {
  const focused = document.activeElement?.closest?.("#log button")?.dataset.id;
  $("log").replaceChildren(...[...v.nodes.values()].filter((n) => n.bars.length).map((n) => {
    const time = n.bars.reduce((sum, b) => sum + ((b.to ?? v.now) - b.from), 0);
    return h("li", {}, h("button", { type: "button", "data-id": n.id, class: `${n.role} ${n.state} ${chosen === n.id ? "chosen" : ""}`, onclick: () => { chosen = n.id; draw(); $("detail").scrollIntoView({ block: "nearest" }); } },
      h("span", {}, `${WHO[n.role]}: ${n.title.toLowerCase()}`), h("span", { class: "mono" }, n.state === "working" ? "..." : secs(time)),
      h("small", {}, [n.state, n.tools.length && plural(n.tools.length, "lookup"), n.usd && money(n.usd)].filter(Boolean).join(", "))));
  }));
  if (!$("log").children.length) $("log").append(h("li", { class: "opening quiet" }, run.live ? "Opening the shop and breaking it..." : "Loading..."));
  if (focused) $("log").querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus();
}

function drawDecision(v) {
  const box = $("decision");
  const live = run.live && (site.live || run.info.local);
  if (live && run.info.interrupted) {
    box.replaceChildren(h("div", { class: "ask" }, h("div", {}, h("b", {}, "This run was interrupted"), h("p", {}, "Finished steps are saved. Resuming picks up from there.")),
      h("div", { class: "buttons" }, h("button", { type: "button", class: "main", disabled: Boolean(run.restarting), onclick: (e) => act(e, `api/runs/${run.info.id}/resume`, {}) }, "Resume"))));
  } else if (v.finished) {
    const outcome = v.health ? `Errors ${v.health.error_rate_pct}%, checkout success ${v.health.checkout_success_pct}%, over ${v.health.minutes} more minutes of customers.` : "";
    box.replaceChildren(h("div", { class: "told" }, h("b", {}, v.finished.reason),
      v.fixes.length > 0 && h("p", {}, `Approved and applied: ${v.report.fixes.map((f) => f.meaning.replace(/\.$/, "").toLowerCase()).join("; ")}.`), outcome && h("p", {}, outcome)));
  } else if (v.decision) {
    box.replaceChildren(h("div", { class: "told" }, v.decision.approve ? "Approved. Applying the fix and checking the shop." : "Rejected."));
  } else if (v.proposal) {
    const waiting = live && run.info.status === "awaiting_approval";
    const send = (approve) => (e) => act(e, `api/runs/${run.info.id}/decision`, { approve, code: v.proposal.code });
    box.replaceChildren(h("div", { class: "ask" },
      h("div", {}, v.report.fixes.map((f) => h("p", {}, h("b", {}, f.meaning))), h("p", {}, reviewText(v.report)), v.report.stopped && h("p", {}, `Stopped early. ${v.report.stopped}`)),
      waiting ? h("div", { class: "buttons" }, h("button", { type: "button", class: "main", onclick: send(true) }, "Approve fix"), h("button", { type: "button", onclick: send(false) }, "Reject"))
        : h("p", {}, "The recording ends here, waiting for a person. Nothing was changed.")));
  } else box.replaceChildren();
  if (run.info.interrupted && v.notes.length) box.append(h("p", { class: "told" }, v.notes.at(-1)));
}
async function act(event, path, data) {
  const buttons = event.target.parentElement.querySelectorAll("button");
  buttons.forEach((b) => { b.disabled = true; });
  try { await post(path, data); } catch (error) { say(error.message); buttons.forEach((b) => { b.disabled = false; }); }
}

const cites = (list) => h("ul", { class: "cite" }, list.map((e) => h("li", {}, h("span", { class: "mono" }, e.ref), ` ${e.quote}`)));

function drawReport(v) {
  const r = v.report;
  if (!r) {
    $("report").replaceChildren(h("h3", {}, "Incident report"), v.alert && h("p", {}, `${v.alert.title}. ${v.alert.detail}`),
      h("p", { class: "quiet" }, "The report appears when the investigation ends."));
    return;
  }
  $("report").replaceChildren(...[
    h("h3", {}, "Incident report"), h("p", {}, r.summary),
    r.causes.length > 0 && h("p", {}, h("b", {}, `Root cause: ${r.causes.map((c) => words(c.id)).join(" and ")}. `), `Confidence: ${r.confidence}.`),
    h("p", {}, `At its worst: ${r.impact.highest_error_rate_pct}% of requests failed, checkout success was ${r.impact.lowest_checkout_success_pct}%, slow pages took ${(r.impact.slowest_p95_ms / 1000).toFixed(1)} s.`),
    r.evidence.length > 0 && h("h3", {}, "Evidence, checked against the records"), r.evidence.length > 0 && cites(r.evidence),
    r.review_text && h("h3", {}, "Review"), r.review_text && h("p", {}, reviewText(r)), r.review_reason && h("p", { class: "quiet" }, r.review_reason),
    r.gaps.length > 0 && h("p", {}, r.gaps.join(" ")), r.stopped && h("p", {}, `Stopped early. ${r.stopped}`),
  ].filter(Boolean));
}

function drawDetail(v) {
  const node = v.nodes.get(chosen) ?? [...v.nodes.values()].filter((n) => n.bars.length).at(-1);
  if (!node) { $("detail").replaceChildren(h("h3", {}, "Agent"), h("p", { class: "quiet" }, "Select a bar in the timeline to see what that agent did.")); return; }
  const o = node.output;
  $("detail").replaceChildren(...[
    h("h3", {}, `${WHO[node.role]}: ${node.title.toLowerCase()}`),
    h("p", { class: "quiet" }, [capital(node.state), node.calls && plural(node.calls, "model call"), node.usd && money(node.usd)].filter(Boolean).join(", ")),
    h("p", {}, node.task),
    node.tools.length > 0 && h("h3", {}, "Tools used"),
    node.tools.length > 0 && h("ul", { class: "cite" }, node.tools.map((t) => h("li", { class: t.denied ? "no" : null },
      h("span", { class: "mono" }, t.tool), " ", Object.values(t.args ?? {}).join(", "), t.denied ? " refused: not allowed for this agent" : ` (${t.result})`))),
    node.notes.length > 0 && h("h3", {}, "Problems"), node.notes.length > 0 && h("ul", { class: "cite" }, node.notes.map((n) => h("li", { class: "no" }, n))),
    o && h("h3", {}, "Handed over"), o && handed(o),
  ].flat().filter(Boolean));
}
function handed(o) {
  if (o.tasks) return [h("ul", { class: "cite" }, o.hypotheses.map((x) => h("li", {}, x)))];
  if (o.findings) return [h("ul", { class: "cite" }, o.findings.map((f) => h("li", {}, f.claim, h("br"), f.evidence.map((e) => h("span", { class: "mono" }, `${e.ref} `)))), o.looks_normal.map((n) => h("li", { class: "quiet" }, n)))];
  if (o.verdict) return [h("p", {}, h("b", {}, `${capital(o.verdict)}. `), o.reason), cites(o.evidence)];
  return [h("p", {}, h("b", {}, `${capital(o.causes.map(words).join(" and "))}. `), o.summary), cites(o.evidence)];
}

// ---------- runs ----------

function open(info, live) {
  run?.stream?.close();
  offline(false);
  if (!info.local && location.hash.slice(1) !== info.id) history.replaceState(null, "", `#${info.id}`);      // so the address can be shared
  run = { info, events: [], live, at: 0, playing: !live, end: 0 };
  chosen = null; drawn = "";
  $("run").hidden = false;
  $("run-title").textContent = title(info.incident);
  $("run-note").textContent = `${maker(info)}. ${info.flow === "team" ? "Team with reviewer" : "One agent"}. ${live ? (info.local ? "Live in this browser" : "Live") : info.local ? "Replayed from this browser" : `Recorded ${new Date(info.created * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}`}.${info.mishap ? ` Staged failure: ${mishapName(info.mishap).toLowerCase()}.` : ""}${info.correct === undefined ? "" : info.correct ? " Its answer was right." : " Its answer was wrong."}`;
  $("past").value = info.id;
  $("visit").textContent = "Visit a page to see what a customer sees right now.";
  draw();                                 // clears the last run straight away
}

function follow(info) {
  open(info, true);
  const mine = run;
  if (info.local) { mine.events = local.events(info.id); mine.lastArrival = performance.now(); draw(); return; }
  mine.stream = new EventSource(`api/runs/${info.id}/events`);
  mine.stream.onopen = () => { mine.events = []; drawn = ""; offline(false); };       // a reconnect sends the history again
  mine.stream.onerror = () => { mine.lastArrival = null; if (run === mine) offline(true); };        // server gone: stop the clock
  mine.stream.onmessage = (m) => { mine.events.push(JSON.parse(m.data)); mine.lastArrival = performance.now(); if (run === mine) draw(); };
  mine.stream.addEventListener("status", (m) => {
    mine.info = JSON.parse(m.data);
    Object.assign(site.runs.find((r) => r.id === mine.info.id) ?? {}, mine.info);
    if (run === mine) draw();
    if (["finished", "stopped"].includes(mine.info.status)) mine.stream.close();
  });
}
function offline(yes, text = "Lost contact with the server. Trying again. Finished steps are saved.") {
  $("offline").hidden = !yes;
  $("offline").textContent = yes ? text : "";
}

async function replay(info) {
  open(info, false);
  const mine = run;
  const path = info.recorded ? `recordings/${info.id}.json` : `api/runs/${info.id}/history`;
  try { mine.events = (await (info.local ? local.request(path) : get(path))).events; } catch { say("That recording could not be loaded."); return; }
  if (run !== mine) return;
  mine.end = clockOf(mine.events).at(-1).shown;
  $("speed").value = mine.end > 240 ? "60" : mine.end > 60 ? "12" : mine.end > 20 ? "4" : "1";
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { mine.at = mine.end; mine.playing = false; }
  draw();
}

let lastTick = performance.now();
setInterval(() => {
  const now = performance.now(), passed = (now - lastTick) / 1000;
  lastTick = now;
  if (!run?.events.length) return;
  if (run.live) { if (run.info.status === "running") draw(); return; }
  if (!run.playing) return;
  run.at = Math.min(run.end, run.at + passed * Number($("speed").value));
  if (run.at >= run.end) run.playing = false;
  draw();
}, 100);

function say(text) { $("message").textContent = text; }

async function choose(incident) {
  say("");
  const kind = $("kind").value, scripted = kind === "scripted" || kind === "browser", mishap = scripted ? $("mishap").value || null : null;
  const flow = $("flow").value;
  if (kind.startsWith("recorded")) {
    $("mishap").value = "";                  // staged failures are recorded for one fault each
    showSetup();
    const plain = site.recordings.filter((r) => r.incident === incident && !r.mishap && (r.kind === "scripted") === (kind === "recorded"));
    const found = plain.find((r) => r.flow === flow) ?? plain[0];
    if (!found) say(`There is no recording of ${title(incident).toLowerCase()} yet.`);
    else { if (found.flow !== flow) say(`There is no recording with ${flow === "team" ? "a team" : "one agent"}, so this is the other one.`); replay(found); }
    return;
  }
  const inBrowser = kind === "browser";
  if (inBrowser && !(await goLive())) return;
  try {
    const info = await post("api/runs", { incident, flow, kind: scripted ? "scripted" : "claude", model: scripted ? null : kind, mishap }, inBrowser);
    info.local = inBrowser;
    site.runs.unshift(info);
    listPast();
    follow(info);
  } catch (error) { say(error.message); }
}

function listPast() {
  const name = (r) => `${title(r.incident)}, ${r.flow === "team" ? "team" : "one agent"}, ${r.kind === "scripted" ? "scripted" : MODEL[r.model] ?? r.model}${r.mishap ? `: ${mishapName(r.mishap).toLowerCase()}` : ""}`;
  const group = (label, list) => list.length > 0 && h("optgroup", { label }, list.map((r) => h("option", { value: r.id }, name(r))));
  const recorded = new Set(site.recordings.map((r) => r.id));
  $("past").replaceChildren(...[group("On this machine", site.runs.filter((r) => !recorded.has(r.id))), group("Recordings", site.recordings)].filter(Boolean));
  if (run) $("past").value = run.info.id;
}

// ---------- experiment ----------

function drawExperiment(x) {
  const box = $("exp");
  if (!x?.total) {
    box.replaceChildren(h("p", {}, "This compares one agent with the team on the same incidents, model, tools and spending cap. It needs paid API access and has not been run, so there are no results to show."));
    return;
  }
  const { single, team } = x.total, free = !single.mean_usd && !team.mean_usd;
  const thousands = (n) => `${Math.round(n / 1000)}k`;
  const share = (s) => `${s.correct} of ${s.runs} correct (95% range ${s.low_pct} to ${s.high_pct}%), ${secs(s.median_s)} typical, ${free ? `${thousands(s.mean_tokens)} tokens` : money(s.mean_usd)} each`;
  const better = { team: "Team", single: "One agent", "single, on cost": "Tie, one agent cheaper", "team, on cost": "Tie, team cheaper",
    "single, on time": "Tie, one agent faster", "team, on time": "Tie, team faster" };
  const columns = [["correct", (s) => `${s.correct}/${s.runs}`], ["time", (s) => secs(s.median_s)], free ? ["tokens", (s) => thousands(s.mean_tokens)] : ["cost", (s) => money(s.mean_usd)]];
  box.replaceChildren(
    h("p", {}, `${x.models.map((m) => MODEL[m] ?? `The open model ${m}`).join(", ")}, ${x.dates[0]}. ${x.complete ? "" : "Partial results: not every incident has three runs on each side yet."}`),
    h("p", {}, h("b", {}, "One agent: "), share(single)), h("p", {}, h("b", {}, "Team: "), share(team)),
    !x.reviewer ? "" : h("p", {}, h("b", {}, "The reviewer: "), `the lead's first answer was right in ${x.reviewer.right_before} of ${x.reviewer.runs} team runs. The reviewer's challenges repaired ${x.reviewer.repaired} wrong answers and spoiled ${x.reviewer.spoiled} right ones, which left ${x.reviewer.right_after}.`),
    h("div", { class: "scroll", tabindex: 0, role: "region", "aria-label": "Results by incident" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Incident"), columns.flatMap(([name]) => ["One agent", "Team"].map((who) => h("th", { class: "n", scope: "col" }, `${who}, ${name}`))), h("th", { scope: "col" }, "Better"))),
      h("tbody", {}, x.incidents.map((r) => h("tr", {}, h("td", {}, r.title),
        columns.flatMap(([, show]) => ["single", "team"].map((f) => h("td", { class: "n" }, show(r[f])))), h("td", {}, better[r.better])))))));
}

// ---------- start ----------

function showSetup() {
  const kind = $("kind").value, staged = ["scripted", "browser", "recorded"].includes(kind);
  $("mishap-label").hidden = !staged;
  if (!staged) $("mishap").value = "";
  if ($("mishap").value) $("flow").value = "team";        // only the team has other agents to catch the mistake
  $("flow").disabled = Boolean($("mishap").value);
}

// ---------- the version that runs inside this browser ----------

async function goLive() {
  const button = $("golive-button");
  button.disabled = true;
  button.textContent = "Starting...";
  say("Starting the shop in your browser. The first time takes a moment, because it downloads Python.");
  try {
    await local.start();
    $("golive").hidden = true;
    $("kind").value = "browser";
    showSetup();
    say("");
    return true;
  } catch (error) {
    button.disabled = false;
    button.textContent = "Try again";
    say(`${error.message} The recordings still work.`);
    $("kind").value = "recorded";
    return false;
  }
}

local.watch((id, info) => {
  const known = site.runs.find((r) => r.id === id);
  if (known && info) Object.assign(known, info);
  if (run?.info.id !== id || !run.live) return;
  if (info) run.info = info; else run.lastArrival = performance.now();
  draw();
});

async function pull() {
  const mine = run;
  $("plug").hidden = true;
  mine.info = { ...mine.info, interrupted: true };
  mine.lastArrival = null;
  mine.restarting = true;
  offline(true, "You killed it. Everything in memory is gone. Starting again from the saved files...");
  draw();
  try {
    const past = await local.pullThePlug(mine.info.id);
    mine.events = past.events;
    drawn = "";
  } catch (error) { say(error.message); }
  mine.restarting = false;
  offline(false);
  if (run === mine) draw();
}

function openById(id) {
  const kept = site.recordings.find((r) => r.id === id), mine = site.runs.find((r) => r.id === id);
  if (kept) replay(kept);
  else if (mine) ["finished", "stopped"].includes(mine.status) ? replay(mine) : follow(mine);
  return Boolean(kept || mine);
}

async function start() {
  try { site = await get(document.documentElement.dataset.mode === "live" ? "api/state" : "state.json"); }
  catch { $("offline").hidden = false; $("offline").textContent = "Night Shift could not load. Check that the server is running, then reload."; return; }
  $("tiles").append(...site.incidents.map((i) => h("button", { type: "button", "data-id": i.id, "aria-pressed": "false", onclick: () => choose(i.id) }, i.title)));
  const options = [];
  if (site.live) options.push(...site.models.map((m) => [m, MODEL[m] ?? m]));
  if (site.live) options.push(["scripted", "Scripted agents, no AI"]);
  if (!site.live && window.Worker) options.push(["browser", "Live in this browser"]);
  if (site.recordings.some((r) => r.kind !== "scripted")) options.push(["recorded-ai", "Recordings of real AI"]);
  if (site.recordings.length) options.push(["recorded", "Recordings, no AI"]);
  $("kind").append(...options.map(([value, text]) => h("option", { value }, text)));
  $("kind").value = site.live ? (site.models.length ? site.default_model : "scripted") : site.recordings.some((r) => r.kind !== "scripted") ? "recorded-ai" : "recorded";
  $("mishap").append(...Object.entries(site.mishaps).map(([id, name]) => h("option", { value: id }, name)));
  $("kind").onchange = showSetup;
  $("golive").hidden = site.live || !window.Worker;
  $("golive-button").onclick = async () => { if (await goLive()) { say("Ready. Choose a fault, and it breaks for real."); $("tiles").scrollIntoView({ block: "center" }); } };
  $("plug").onclick = pull;
  $("mishap").onchange = () => {
    showSetup();
    const kept = $("kind").value === "recorded" && site.recordings.find((r) => r.mishap === $("mishap").value);
    if (kept) replay(kept);
    else if ($("mishap").value) say("Now choose a fault above.");
  };
  $("again").onclick = () => replay(run.info);
  addEventListener("hashchange", () => { if (location.hash.slice(1) !== run?.info.id) openById(location.hash.slice(1)); });
  showSetup();
  listPast();
  $("past").onchange = () => openById($("past").value);
  $("play").onclick = () => { if (!run.playing && run.at >= run.end) run.at = 0; run.playing = !run.playing; draw(); };
  $("scrub").oninput = (e) => { run.playing = false; run.at = (run.end * e.target.value) / 1000; draw(); };
  new ResizeObserver(() => { if (run?.events.length) draw(); }).observe($("chart").parentElement);
  $("pages").append(...[["/", "Home"], ["/search", "Search"], ["/account", "My orders"], ["/checkout", "Check out"]].map(([path, name]) =>
    h("button", { type: "button", onclick: async () => {
      try {
        const r = await post(`api/runs/${run.info.id}/visit`, { path });
        const result = r.status === 0 ? "No connection. The browser would warn that the certificate has expired." : r.status < 400 ? "Works." : r.body.error ?? "Error page.";
        $("visit").textContent = `${name}: ${r.status || "no reply"} in ${r.ms} ms. ${result}`;
      } catch (error) { $("visit").textContent = error.message; }
    } }, name)));
  const busy = site.runs.find((r) => r.interrupted || r.status === "running" || r.status === "awaiting_approval");
  if (openById(location.hash.slice(1))) { /* a shared link wins */ }
  else if (busy) follow(busy);
  else if (site.recordings.length) {
    const first = (incident, real) => site.recordings.find((r) => r.incident === incident && r.flow === "team" && (r.kind !== "scripted") === real);
    replay(first("wrong-timeout", true) ?? first("two-faults", false) ?? site.recordings[0]);      // in the first, the reviewer corrects the lead
  }
  try { drawExperiment(await get("experiment.json")); } catch { drawExperiment(null); }
}
start();
