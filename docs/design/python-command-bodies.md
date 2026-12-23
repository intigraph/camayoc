# Python as a command body

**Status: SPIKE (2026-12-23).** The probe in
[`docs/probes/python-recipe/`](https://github.com/intigraph/camayoc/tree/main/docs/probes/python-recipe)
runs. No command can use it, and nothing in production changed. The
recommendation below is not ruled on.

[Commands in the graph](commands-in-the-graph.md) left one body kind open: a
Python function, run by Camayoc now and perhaps beside a browser Quipu later.
This note reports what that takes.

## Recommendation

**Go, for the contract, with Monty as the engine. Build it when a real command
needs it.**

- **Go:** add a body kind `python`, meaning one pure function in a small subset
  of Python. The same body ran unchanged on five CPython versions, Pyodide and
  Monty.
- **Engine:** [Monty](https://github.com/pydantic/monty), a Python interpreter
  written in Rust. Of the engines tested, it was the fastest to start and the
  smallest in the browser. It is also the only one built as a sandbox.
- **No-go:** CPython as the production engine, Pyodide as the default browser
  engine, and RustPython as the embedded target.
- **Wait for a user:** I did not look for a command that argument lists and
  queries cannot express. Until there is one, this adds a dependency for nothing.

The main risk is Monty's age. It releases often, and its own documentation calls
it a language-level sandbox, not an operating-system one. The contract does not
depend on it, so the engine can be replaced.

## The contract

```python
def recipe(params, pendant):
    return {'propose': [(subject, predicate, object)], 'effects': []}
```

| Part | Rule |
|---|---|
| `params` | A plain dictionary of the command's validated parameters. |
| `pendant` | A tuple of `(subject, predicate, object)` tuples, each an N-Triples term. It is a copy, so the body cannot change what anyone else reads. |
| `propose` | Facts to propose, in the same form, with no blank nodes. The body writes nothing; Quipu's gate still decides. |
| `effects` | Calls to declared commands, each a name and string arguments. The body performs none of them. An effect missing from the command's declaration is refused. |
| Imports | Named functions from nine standard modules, such as `from re import search`. Never a whole module: `import json` would expose `json.codecs.open`. |
| Purity | No clock, randomness, files or network. Results are sorted before they are compared or hashed. |

A command with reach `read` may return neither facts nor effects.

The example body links commits to the work items their messages name. It
proposes a link only when the item is in the pendant, and otherwise declares an
effect that reports the commit.

## What a safe subset costs on CPython

CPython cannot sandbox itself, so the probe uses separate layers.

| Layer | Stops | Code | Time per run |
|---|---|---|---|
| Source check | Imports, private names and syntax off the allow list | about 100 lines | 0.5 ms |
| Child process with memory and time limits | Endless loops, memory exhaustion | about 35 lines | about 40 ms, almost all of it Python starting and importing |
| System call filter | Files, sockets, new processes | about 45 lines, Linux only | about 1 ms |
| Result check | Malformed facts, undeclared effects | about 40 lines | under 1 ms |

The time is small. The upkeep is the real cost:

- **Python changes underneath it.** Python 3.14 loads part of `ast` lazily, after
  the filter is in place, so the first version of the probe was killed on 3.14
  and passed on 3.11. Every new Python version needs a retest.
- **The filter is Linux only.** Camayoc also ships for macOS and Windows. Each
  would need its own boundary, and the probe has none for them.
- **The source check is one mistake from open.** It refuses the known escapes in
  the tests. That does not show there are no others, which is why the filter is
  tested with the check removed.

Running the child in Bubblewrap instead of the filter added about 18 ms and is
also Linux only.

## The same function in a browser

It runs unchanged. A page opened Quipu 0.19.27's published browser build, loaded
the example facts, and gave the body a copy of them in a separate worker. The
result matched the subprocess result byte for byte. The page then wrote the
proposed links, and Quipu's own validation accepted them.

| Chrome 151 | Pyodide 314.0.8 | Monty 1.7.0 | Quipu, for scale |
|---|---|---|---|
| Download, gzip | 6.3 MB | 2.6 MB | 3.9 MB |
| Download, Brotli | 5.5 MB | 1.9 MB | 2.6 MB |
| Uncompressed | 13.5 MB | 7.3 MB | 11.3 MB |
| Start, new browser profile | 2.7 to 4.0 s | 0.10 to 0.12 s | not measured |
| Start, files cached | 2.9 to 3.7 s | not measured | 0.3 to 0.6 s |
| One call | 2.4 to 2.7 ms | 1.0 to 1.9 ms | |

Both were served from the same machine, so start time leaves out the download.

Three things a real version must handle:

- **Build the pendant view from Quipu's N-Triples export.** Query results
  shorten some IRIs to prefixed names. The first browser run used them, matched
  nothing and reported success.
- **Treat the worker as untrusted.** With the source check removed, Python in
  Pyodide could not open the network, start a process or evaluate JavaScript in
  the attempts made. It could reach Pyodide's own JavaScript objects, and I did
  not explore those further. The page must check the result itself, which the
  probe page leaves to Quipu's gate.
- **Replace a worker that fails or runs late.** Terminating it stopped an endless
  loop at the 1 second limit. A blocked JavaScript call also left Pyodide
  unusable afterwards.

## Which engine to embed

| | Monty 1.7.0 | RustPython 0.6.0 | Pyodide |
|---|---|---|---|
| Ran the example unchanged | yes: Python package, npm package and in Chrome | not run | yes |
| Allowed imports available | all | not tested | all |
| Browser build, uncompressed | 7.3 MB, size-optimised | 35.0 MB, or 21.2 MB without the standard library; default settings | 13.5 MB |
| Links into a Rust `wasm32-unknown-unknown` build | yes | yes | no, it is a separate module |
| Time and memory limits | built in | not checked | none used; the page ends the worker |
| Purpose | sandbox for untrusted code | general Python | full CPython |

**Monty is the better embedded target.** From Python, a new worker process plus
one run took about 9 ms, against about 40 ms for the confined CPython child. Six
hostile bodies (reading a file, listing a directory, importing `socket`, walking
to `__subclasses__`, a huge string and an endless loop) were all stopped with no
source check in front. A set of 17 small snippets matched CPython except in two
places: `__class__` does not exist, and sets iterate in a different order. The
contract already forbids the first and sorts away the second.

Limits of that evidence:

- **RustPython was built, not run.** The two size figures are not a like-for-like
  comparison, because Monty's build was optimised for size and RustPython's was
  not. I stopped there: a tuned build would shrink it, but I saw nothing to
  suggest it would beat an engine designed as a sandbox.
- **Monty's npm browser package is much larger**, 28.3 MB uncompressed and 8.9 MB
  gzipped. The 7.3 MB figure is the Rust crate built directly.
- **In-process Monty can take its host down.** Its documentation says an abort in
  the Rust crate aborts the calling process, and recommends worker processes for
  untrusted code. In a browser, keep it in its own worker.
- **Six attempts are not a security review.** Monty's sandbox needs one before it
  runs a body that nobody has read.

Starlark, another Rust-native option, was ruled out without a test: it is a
different language, with no `try` and no standard `re`.

## If this goes ahead

1. Name the first command that needs a Python body, and say why a query cannot do
   the job.
2. Add `python` to the recipe body kinds. The body is hashed, approved and named
   on receipts like any other, and the receipt also names the engine and version.
3. Run it through Monty's Python package as an optional dependency (the Linux
   runtime is a 17 MB download). Without it, refuse the command.
4. Keep the result check, and keep the source check as a portability rule that
   gives clear errors, not as the security boundary.
5. Turn the probe's cases into a conformance suite that every engine and upgrade
   must pass.

Embedding any engine inside Quipu stays out of scope. Nothing here needs it: the
page holds the store and the engine side by side.

## How it was measured

One shared 20-core Linux host, 2026-12-23, with a load average between 30 and 58.
Read the times as upper estimates and trust the ratios more than the values. Each
browser start is the median of 7 and each process figure the median of 30 or 40.
Ranges come from separate runs.

The probe reproduces the CPython and Pyodide results. The Monty and RustPython
comparisons used throwaway scripts that are not in the repository.
