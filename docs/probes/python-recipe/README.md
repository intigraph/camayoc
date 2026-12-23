# Python recipe probe

One pure Python function, `link_commits.py`, run in a confined subprocess and in
a browser worker beside Quipu. No Camayoc command uses this. Findings and the
recommendation are in
[docs/design/python-command-bodies.md](../../design/python-command-bodies.md).

| File | Role |
|---|---|
| `sandbox.py` | Checks the source, runs it and checks the result. Shared by both hosts. |
| `child.py` | Confines its own process, then runs one body. 64-bit Linux only. |
| `host.py` | Starts the child and applies the time limit. |
| `browser/` | The page, the Pyodide worker and the Chrome driver. |

Run the example and the tests from the repository root:

```sh
python docs/probes/python-recipe/host.py
python -m unittest tests.test_python_recipe_probe
```

Run the browser half from a scratch directory. It needs Chrome, and `CHROME` sets
its path:

```sh
npm install pyodide@314.0.8 playwright-core@1.66.1
gh release download quipu-ai-v0.19.27 -R intigraph/quipu -p '*-wasm.tar.gz'
tar xzf quipu-quipu-ai-v0.19.27-wasm.tar.gz
node <camayoc>/docs/probes/python-recipe/browser/run.mjs \
  quipu-quipu-ai-v0.19.27-wasm node_modules/pyodide
```

It prints one JSON report and fails if the browser and subprocess results differ.
