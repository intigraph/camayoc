# Hold gate

The `hold` label means a pull request must not land. A label gates nothing by
itself. Auto-merge that was armed before the label went on still fires, and the
merge queue never reads labels. `.github/workflows/hold-gate.yml` makes the
label enforceable. Its `hold-gate` check fails while the PR carries `hold` and
passes otherwise.

## What the check does

- **Pull request events** (`opened`, `synchronize`, `reopened`, `labeled`,
  `unlabeled`) re-run the check, so adding or removing `hold` turns it red or
  green within one run.
- **Merge queue** (`merge_group`) runs resolve the PR number from the queue
  branch `gh-readonly-queue/<base>/pr-<N>-<sha>`. They then read the whole
  merge queue of the base branch through the GraphQL API, page by page, find
  the entry whose head commit is the group head (it must be PR N), and take the
  members from the group's own commits: each first-parent commit from the
  group's base to its head must be the head of exactly one queue entry. Those
  entries are checked. Other entries do not decide the group, even if they are
  listed ahead of it. Entries not yet built into a group have no head commit;
  they still count toward completeness.
  Commit subjects are never used to find members: a merge commit or a custom
  squash subject need not name its PR. If any member is held, the group fails.
  It also fails if the queue cannot be read, if the rows read across all pages
  do not match the queue's `totalCount`, if a page breaks the cursor chain,
  if no single entry has the group head, if the comparison with the base is
  unreadable, incomplete or longer than 250 commits, or if a commit on that path
  is not the head of a single entry.
  The queue can change while it is read, and it can list a new group late. A
  failed or inconsistent read, or one without the group head, is therefore
  repeated from the start, up to five times within about 30 seconds, before the
  group fails.
- **The comparison and the labels** are repeated in the same way when the call
  fails or the comparison is incomplete. Labels that were read are final: a held
  PR fails at once.
- Labels are read live through the REST API at run time and never taken from
  the event payload. A re-run therefore reports the label state at the time it
  runs.
- Permissions are `contents: read` and `pull-requests: read`. The job has no
  checkout and uses no secrets. Any failure to resolve or read a PR fails the
  check, so an error never lets a PR through.

The check alone cannot stop a merge group whose run already passed before
`hold` went on. The dequeue workflow below closes that gap, and also removes a
PR that enters the queue while it already carries `hold`.

## Dequeue and disarm on labeling or queue entry

`.github/workflows/hold-dequeue.yml` runs on two `pull_request` events:

- `labeled`, and its job runs only when the added label is `hold`.
- `enqueued`, when the PR enters the merge queue. A PR queued while it already
  carries `hold` fires no `labeled` event, so this is what removes it within
  seconds instead of waiting for `hold-gate` to fail its merge group.

Either way it re-reads the PR's live labels, never the event payload, and does
nothing if the PR does not carry `hold`. Otherwise it reads the PR's state
through GraphQL and acts:

| PR state                    | Action                                                   |
| --------------------------- | -------------------------------------------------------- |
| In the merge queue          | `dequeuePullRequest`, then a comment on the PR           |
| Auto-merge armed            | `disablePullRequestAutoMerge`, then a comment on the PR  |
| Both                        | Both mutations, one comment                              |
| Neither                     | Nothing; the `hold-gate` check holds the PR              |

A refused mutation fails the job with an `::error::` that names the mutation
and the token. The other mutation is still attempted, and the comment says
which steps did not happen and that a maintainer must finish them by hand. A
state that cannot be read or comes back incomplete fails the job before any
mutation. A failed comment also fails the job. The comment says whether the
label was added or the PR was queued while it carried the label. If the PR
has already left the queue when an `enqueued` run reads its state, the job
still disarms auto-merge and comments if auto-merge is armed. It warns and
leaves enforcement to `hold-gate` only when the PR is neither queued nor armed.

Release a held PR by removing `hold`, then re-queueing it or re-arming
auto-merge. The workflow does not undo itself.

### Token

The job declares `contents: write` and `pull-requests: write` and uses
`GITHUB_TOKEN` by default. The first log line names the token it used,
`GITHUB_TOKEN` or the `HOLD_DEQUEUE_TOKEN` secret.

- `disablePullRequestAutoMerge` works with `GITHUB_TOKEN` and
  `pull-requests: write`.
- `dequeuePullRequest` needs a token that may merge the PR. If the job logs
  `dequeuePullRequest was refused ... with GITHUB_TOKEN`, add a repository
  secret `HOLD_DEQUEUE_TOKEN`. Use a GitHub App installation token or a
  fine-grained token with **Contents: read and write** and **Pull requests:
  read and write** on this repository, issued to an identity that may merge.
  The job prefers that secret when it is set.

Until a refused dequeue is fixed, remove the PR from the queue by hand in the
PR's merge box, or with `gh pr merge <N> --disable-auto` while it is still only
armed.

The trigger is `pull_request` with `types: [labeled, enqueued]`. Same-repository PRs
receive the declared write permissions. Fork PRs log a clear skip before any
API call because their token is read-only; a maintainer must dequeue and
disarm those PRs manually. This avoids the public-repository Actions policy
restriction on `pull_request_target` without changing repository policy. The
job never checks out or runs PR code.

## The check only blocks when it is required

A failing check that is not required changes nothing. An administrator has to
add `hold-gate` as a required status check. Do this only after the workflow is
on the default branch. Otherwise every PR waits for a check that never reports.

The ruleset below adds that requirement without editing the repository's
existing rulesets or branch protection. It requires the check from the GitHub
Actions app (`integration_id` 15368), so a status posted under the same name by
some other source does not satisfy it. A ruleset's required checks also apply to
the merge queue.

```json
{
  "name": "hold-gate required",
  "target": "branch",
  "enforcement": "active",
  "conditions": {
    "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] }
  },
  "rules": [
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "required_status_checks": [
          { "context": "hold-gate", "integration_id": 15368 }
        ]
      }
    }
  ]
}
```

Save it as `hold-gate-ruleset.json`, then apply it, per repository:

```bash
repo=intigraph/camayoc
# Read-only: does a merge queue rule already exist on the default branch?
gh api "repos/$repo/rules/branches/main" --jq '[.[].type] | index("merge_queue") != null'
# Read-only: is a hold-gate ruleset already present?
gh api "repos/$repo/rulesets" --jq '.[] | select(.name == "hold-gate required") | .id'
# Apply (admin):
gh api -X POST "repos/$repo/rulesets" --input hold-gate-ruleset.json
```

Roll back by deleting that ruleset:
`gh api -X DELETE "repos/$repo/rulesets/<id>"`.

## Verifying on a test PR

Use a disposable same-repository PR after the workflow lands. Leave auto-merge
off and keep `hold` in place throughout the queue test.

1. Add `hold` before requesting queue entry. Wait for the `labeled` run to
   finish and confirm that `hold-gate` is red.
2. Request queue entry with `gh pr merge <N> --auto`. Confirm the PR timeline
   shows actual queue entry. If GitHub only arms auto-merge or refuses entry,
   disable any armed auto-merge and close the PR. Record the outcome as
   inconclusive. Do not bypass required checks.
3. Record the **Hold dequeue** run ID for the `enqueued` action and the PR
   timeline's `RemovedFromMergeQueueEvent` by `github-actions`. Compare the
   entry and removal timestamps. Verify the workflow comment explains the
   removal and that auto-merge is off.
4. Close the PR without removing `hold`. If the workflow failed, manually
   dequeue and disarm the PR first.

To test disarming on label addition separately, use another disposable PR
with a required check still pending. Arm auto-merge and add `hold` while
that check is pending. Verify that the job disarms auto-merge and comments,
then close the PR with `hold` still in place.

Rollback: revert `hold-dequeue.yml`. `hold-gate` stays the backstop.

## Other repositories

The workflows do not depend on anything else in this repository, and they can
be copied into any repository that uses auto-merge or a merge queue. Neither
file uses an action, so there is nothing to pin. This copy has no job-level
`concurrency` block, because this repository has no per-PR runner budget; a
repository that has one adds its own. Then apply the ruleset above to that
repository.
