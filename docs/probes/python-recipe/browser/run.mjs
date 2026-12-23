// Drives the page in a real Chrome and prints one JSON report.
// node run.mjs QUIPU_WASM_DIR PYODIDE_DIR   (playwright-core resolvable, CHROME optional)
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { loadavg } from 'node:os';
import { extname, join, normalize, resolve } from 'node:path';
import { brotliCompressSync, gzipSync } from 'node:zlib';

const { chromium } = createRequire(join(process.cwd(), 'x.js'))('playwright-core');
const probe = resolve(import.meta.dirname, '..');
const roots = { probe, quipu: resolve(process.argv[2]), pyodide: resolve(process.argv[3]) };
const types = { '.js': 'text/javascript', '.mjs': 'text/javascript', '.html': 'text/html',
  '.wasm': 'application/wasm', '.json': 'application/json' };
const served = new Map();
const outside = [];

const server = createServer((request, response) => {
  const [, root, ...rest] = normalize(new URL(request.url, 'http://x').pathname).split('/');
  try {
    const bytes = readFileSync(join(roots[root], ...rest));
    served.set(`${root}/${rest.join('/')}`, bytes);
    response.writeHead(200, {
      'content-type': types[extname(request.url)] ?? 'application/octet-stream',
      'cache-control': 'max-age=3600',
      'content-security-policy': "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; worker-src 'self'",
    });
    response.end(bytes);
  } catch {
    outside.push(request.url);
    response.writeHead(404).end();
  }
});
await new Promise((done) => server.listen(0, '127.0.0.1', done));
const origin = `http://127.0.0.1:${server.address().port}`;
const browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/google-chrome' });
const median = (values) => Math.round(values.sort((a, b) => a - b)[values.length >> 1] * 10) / 10;
const open = async (context) => {
  const page = await context.newPage();
  await page.goto(`${origin}/probe/browser/index.html`);
  await page.waitForFunction('window.ready');
  return page;
};

const source = readFileSync(join(probe, 'link_commits.py'), 'utf8');
const example = JSON.parse(readFileSync(join(probe, 'case.json'), 'utf8'));
const report = { load: loadavg().map(Math.round), chrome: browser.version() };

// Start time: a new profile each time is cold; a second page in it is warm.
const cold = [], warm = [], quipu = [];
for (let i = 0; i < 7; i += 1) {
  const context = await browser.newContext();
  let page = await open(context);
  cold.push(await page.evaluate(async () => (await startPython()).ms));
  await page.close();
  page = await open(context);
  warm.push(await page.evaluate(async () => (await startPython()).ms));
  quipu.push(await page.evaluate(async () => (await startQuipu()).ms));
  await context.close();
}
report.start_ms = { pyodide_cold: median(cold), pyodide_warm: median(warm), quipu: median(quipu) };

// The same body, over a pendant read back from the browser store.
const page = await open(await browser.newContext());
const result = await page.evaluate(async ({ source, example }) => {
  const store = await startQuipu();
  store.knot(example.pendant);
  const { worker, version } = await startPython();
  const request = JSON.stringify({ source, ...example, pendant: store.pendant() });
  const calls = [];
  let text;
  for (let i = 0; i < 50; i += 1) {
    const done = await runRecipe(worker, { request });
    calls.push(done.ms);
    text = done.text;
  }
  // Only the page writes, and Quipu's own gate decides.
  const admitted = store.knot(JSON.parse(text).propose);
  const linked = store.query(`SELECT ?c ?i WHERE { ?c <https://example.org/ns/implements> ?i } ORDER BY ?c`);

  const probes = {};
  for (const [name, raw] of Object.entries({
    network: "__import__('js').fetch('/probe/case.json')",
    http: "__import__('pyodide.http').http.open_url('/probe/case.json').read()",
    socket: "__import__('socket').create_connection(('127.0.0.1', 9), 1)",
    subprocess: "__import__('subprocess').run(['true'])",
    page_js: "__import__('pyodide_js')._api",
    disk: "__import__('os').listdir('/')",
    // Last: the refusal below also ends this Python runtime for good.
    libc_script: "__import__('ctypes').CDLL(None).emscripten_run_script(b'1')",
  })) probes[name] = (await runRecipe(worker, { raw })).text;
  const loop = JSON.stringify({ ...example, source: 'def recipe(params, pendant):\n    while True: pass\n' });
  const timeout = await runRecipe((await startPython()).worker, { request: loop }, 1000);
  return { version, text, calls, admitted, linked, probes, timeout };
}, { source, example });

const here = execFileSync('python3', [join(probe, 'host.py')], { encoding: 'utf8' }).trim();
assert.equal(result.text, here, 'the browser and the subprocess must agree byte for byte');
assert.equal(result.linked.length, 2);
assert.equal(JSON.parse(result.timeout.text).status, 'timeout');
Object.assign(report, { python: result.version, same_bytes_as_subprocess: true,
  call_ms: median(result.calls), admitted: result.admitted.conforms, linked: result.linked,
  timeout_ms: Math.round(result.timeout.ms), without_source_check: result.probes, not_found: outside });
report.bytes = {};
for (const root of ['pyodide', 'quipu']) {
  const files = [...served].filter(([path]) => path.startsWith(root));
  const total = (size) => files.reduce((sum, [, bytes]) => sum + size(bytes), 0);
  report.bytes[root] = { files: files.map(([path]) => path), raw: total((b) => b.length),
    gzip: total((b) => gzipSync(b, { level: 9 }).length), brotli: total((b) => brotliCompressSync(b).length) };
}
console.log(JSON.stringify(report, null, 2));
await browser.close();
server.close();
