// The page's side of the in-browser version: starts the worker, passes requests on,
// keeps the last saved copy of its files, and can kill it without warning.

let worker = null, starting = null, saved = null, next = 1;
const waiting = new Map();          // request id -> resolve
const history = new Map();          // run id -> events
let onStatus = () => {};

export const events = (id) => history.get(id) ?? [];
export const isSaved = () => saved !== null;
export const watch = (callback) => { onStatus = callback; };

export function start() {
  return starting ??= launch().catch(async () => {               // a big download can fail once, so try a second time
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return launch();
  }).catch((error) => { starting = null; throw error; });
}

function launch() {
  return new Promise((resolve, reject) => {
    worker = new Worker("worker.js", { type: "module" });
    worker.onerror = () => fail("This browser could not start the live version.");
    const fail = (text) => { worker?.terminate(); worker = null; reject(new Error(text)); };
    worker.onmessage = ({ data }) => {
      const { kind, value } = data;
      if (kind === "ready") resolve();
      else if (kind === "broken") fail(`The live version could not start: ${value.error}`);
      else if (kind === "reply") { waiting.get(data.id)?.(value); waiting.delete(data.id); }
      else if (kind === "saved") saved = value;
      else if (kind === "event") {
        if (!history.has(value.run_id)) history.set(value.run_id, []);
        history.get(value.run_id).push(value.event);
        onStatus(value.run_id, null);
      } else if (kind === "status") onStatus(value.id, { ...value, local: true });
    };
    worker.postMessage({ open: { code: new URL("project.zip", location.href).href, saved } });
  });
}

export async function request(path, body = {}) {
  await start();
  const value = await new Promise((resolve) => {
    const id = next++;
    waiting.set(id, resolve);
    worker.postMessage({ id, path, body });
  });
  if (value.error) throw new Error(value.error);
  return value;
}

export async function pullThePlug(runId) {
  worker?.terminate();                                  // no warning and no clean-up, like a power cut
  worker = starting = null;
  for (const resolve of waiting.values()) resolve({ error: "The worker was killed." });
  waiting.clear();
  const past = await request(`api/runs/${runId}/history`);      // a new worker, with only what had been saved
  history.set(runId, past.events);
  return past;
}
