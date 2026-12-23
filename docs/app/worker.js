// Runs the CloseTie Python engine in the browser (Pyodide). Nothing leaves this device: every file is read here.
import { loadPyodide } from "./pyodide/pyodide.mjs";

const DB = "closetie", STORE = "files", MEMORY = "/data/vendor_memory.json";

function store(mode, work) {
  return new Promise((done, fail) => {
    const open = indexedDB.open(DB, 1);
    open.onupgradeneeded = () => open.result.createObjectStore(STORE);
    open.onerror = () => fail(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction(STORE, mode);
      const request = work(tx.objectStore(STORE));
      tx.oncomplete = () => { open.result.close(); done(request.result); };
      tx.onerror = () => fail(tx.error);
    };
  });
}

let saved = "";
const ready = (async () => {
  const py = await loadPyodide({ indexURL: "pyodide/" });
  const engine = await (await fetch("engine.zip")).arrayBuffer();
  py.unpackArchive(engine, "zip", { extractDir: "/engine" });
  py.FS.mkdirTree("/data");
  saved = (await store("readonly", (s) => s.get(MEMORY)).catch(() => "")) || "";
  if (saved) py.FS.writeFile(MEMORY, saved);
  py.runPython(`
import sys
sys.path.insert(0, "/engine/src")
from pathlib import Path
from closetie.studio import Workspace, offline_request
workspace = Workspace(Path("/data/vendor_memory.json"))
`);
  return py;
})();

async function handle(message) {
  const py = await ready;
  py.globals.set("request", py.toPy([message.method, message.path, message.body || ""]));
  const answer = py.runPython("offline_request(workspace, *request)").toJs();
  const [status, ctype, name, body] = answer;
  if (py.FS.analyzePath(MEMORY).exists) {
    const now = py.FS.readFile(MEMORY, { encoding: "utf8" });
    if (now !== saved) { saved = now; await store("readwrite", (s) => s.put(now, MEMORY)).catch(() => {}); }
  }
  const bytes = new Uint8Array(body);
  self.postMessage({ id: message.id, status, ctype, name, body: bytes.buffer }, [bytes.buffer]);
}

let queue = Promise.resolve();
self.onmessage = (e) => {
  queue = queue.then(() => handle(e.data)).catch((error) => {
    const body = new TextEncoder().encode(JSON.stringify({ error: "the offline engine could not start: " + error.message }));
    self.postMessage({ id: e.data.id, status: 500, ctype: "application/json", name: "", body: body.buffer });
  });
};
