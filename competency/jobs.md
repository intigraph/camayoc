# Jobs pack competency questions

The offline source pack is [packs/jobs](../packs/jobs/README.md).
These questions require the existing recruitment vocabulary; no new terms are minted.

## Questions

1. Which jobs react to `<reason>`, including CI red?
2. What definition does kind `<kind>` resolve to, with harness, budgets and verdict?
3. What did job `<job>` conclude on item `<item>`?

## Query coverage

| Question | Query | Offline proof |
|---|---|---|
| Which jobs react to reason X, including CI red? | `packs/jobs/queries/by-reason.rq` | CI red returns task and triage; every allowed reason pair is covered. |
| What definition does kind K resolve to, with harness, budgets and verdict? | `packs/jobs/queries/by-kind.rq` | Four canonical AgentTypes return codex and literal verdict contracts; task uses 40/5400, merge 2/2400, review and triage 40/3600 (turns/seconds). |
| What did job X conclude on item Y? | `packs/jobs/queries/run-conclusion.rq` | Placeholder for the sibling run-ingress slice; this pack contains no runs and returns no conclusions. |

Run `uv run --frozen --python 3.11 --group review python -m pytest tests/test_jobs_pack.py`.
The tests also remove a budget, misroute a Reaction and supply an invalid verdict;
each must fail SHACL validation.
