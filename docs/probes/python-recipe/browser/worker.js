// One Python runtime, one job at a time. It never holds the Quipu store.
import { loadPyodide } from '/pyodide/pyodide.mjs';

const python = await loadPyodide({
  indexURL: '/pyodide/',
  env: { PYTHONHASHSEED: '0' },
  jsglobals: {},            // Python's `js` module sees an empty object
});
python.FS.writeFile('/home/pyodide/sandbox.py', await (await fetch('/probe/sandbox.py')).text());
const execute = python.runPython(`
import json, sandbox
_builtins = sandbox.preload()
lambda text: sandbox.execute(json.loads(text), _builtins)
`);
const raw = python.runPython('lambda text: str(eval(text))');

// The runtime is loaded, so nothing here needs the network or storage again.
for (const name of ['fetch', 'XMLHttpRequest', 'WebSocket', 'WebTransport', 'EventSource',
  'indexedDB', 'caches', 'Worker', 'BroadcastChannel', 'navigator', 'importScripts']) {
  Object.defineProperty(self, name, { value: undefined, configurable: false });
}
const send = self.postMessage.bind(self);
self.onmessage = ({ data }) => {
  const started = performance.now();
  let text;
  try {
    // `raw` skips the source check, to test this worker as a layer of its own.
    text = data.raw ? raw(data.raw) : execute(data.request);
  } catch (error) {
    text = `error: ${String(error.message).trim().split('\n').pop()}`;
  }
  send({ text, ms: performance.now() - started });
};
send({ ready: true, version: python.version });
