// Runs the real Python project in a web worker. See nightshift/browser.py.
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
let browser = null;

async function open({ code, saved }) {
  const { loadPyodide } = await import(PYODIDE + "pyodide.mjs");
  const py = await loadPyodide({ indexURL: PYODIDE });
  await py.loadPackage(["pydantic", "cryptography"], { messageCallback: () => {} });
  const zip = await fetch(code);
  if (!zip.ok) throw new Error("The project files did not load.");
  py.unpackArchive(await zip.arrayBuffer(), "zip", { extractDir: "/project" });
  py.globals.set("tell", (kind, value) => {
    if (kind !== "saved") { postMessage({ kind, value: JSON.parse(value) }); return; }
    const bytes = value.toJs();
    value.destroy?.();
    postMessage({ kind, value: bytes }, [bytes.buffer]);
  });
  py.globals.set("saved", saved ? py.toPy(saved) : false);
  browser = await py.runPythonAsync(`
import os, sys
sys.path.insert(0, "/project")
os.environ["NIGHTSHIFT_DATA"] = "/night"
from nightshift.browser import Browser
Browser(tell, bytes(saved) if saved else None)
`);
}

self.onmessage = async ({ data }) => {
  try {
    if (data.open) { await open(data.open); postMessage({ kind: "ready" }); return; }
    postMessage({ kind: "reply", id: data.id, value: JSON.parse(browser.handle(data.path, JSON.stringify(data.body ?? {}))) });
  } catch (error) {
    postMessage({ kind: data.open ? "broken" : "reply", id: data.id, value: { error: String(error.message ?? error).split("\n").filter(Boolean).at(-1) } });
  }
};
