import initQuipu, { Database } from '/quipu/quipu_wasm_explorer.js';

const NS = 'https://example.org/ns/';
const SHAPES = `@prefix sh: <http://www.w3.org/ns/shacl#> . @prefix ex: <${NS}> .
ex:CommitShape a sh:NodeShape ; sh:targetClass ex:GitCommit ;
  sh:property [ sh:path ex:implements ; sh:nodeKind sh:IRI ; sh:maxCount 1 ] .`;

const next = (worker) => new Promise((resolve, reject) => {
  worker.onmessage = ({ data }) => resolve(data);
  worker.onerror = (event) => reject(new Error(event.message));
});

window.startPython = async () => {
  const started = performance.now();
  const worker = new Worker('/probe/browser/worker.js', { type: 'module' });
  const { version } = await next(worker);
  return { worker, version, ms: performance.now() - started };
};

window.runRecipe = async (worker, request, timeout = 2000) => {
  const reply = next(worker);
  worker.postMessage(request);
  const started = performance.now();
  let timer;
  const late = new Promise((resolve) => { timer = setTimeout(resolve, timeout); });
  const done = await Promise.race([reply, late]);
  clearTimeout(timer);
  if (typeof done?.text === 'string') return done;
  worker.terminate(); // late, or its runtime died; neither is reused
  if (done) return { text: '{"status":"failed"}', ms: done.ms };
  return { text: '{"status":"timeout"}', ms: performance.now() - started };
};

window.startQuipu = async () => {
  const started = performance.now();
  await initQuipu();
  const store = new Database();
  store.setBaseNs(NS);
  const call = (name, input) => JSON.parse(store.invoke(name, JSON.stringify(input)));
  call('quipu_shapes', { action: 'load', name: 'demo', turtle: SHAPES });
  const knot = (facts) => call('quipu_knot', {
    turtle: facts.map((fact) => `${fact.join(' ')} .`).join('\n'), timestamp: '2026-12-23T00:00:00Z' });
  const query = (sparql) => call('quipu_query', { query: sparql }).rows;
  // The pendant view. Not query rows: those shorten IRIs to prefixed names.
  const pendant = () => call('quipu_export', { format: 'ntriples' }).rdf.trim().split('\n')
    .map((line) => line.match(/^(\S+) (\S+) (.*) \.$/).slice(1));
  return { knot, query, pendant, ms: performance.now() - started };
};
window.ready = true;
