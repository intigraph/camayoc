# Competency questions — GitHub activity

The questions that earn the GitHub vocabulary (`shapes/github.shapes.ttl`,
design `docs/design/github-ingress.md`, aegis-c01c.3). One ingress writes
GitHub activity as typed facts; these are what chaski's rules and the crew
ask of it. Per the house rule, every GitHub term is owed to a question here.

Conventions: entities (`aegis:GitHubPullRequest`, `aegis:GitHubReview`,
`aegis:GitHubWorkflowRun`, ...) carry only facts that never change and are
keyed by GitHub node id. Every changing state rides on an append-only
`aegis:GitHubActivity` (`aegis:githubEventKind`, `aegis:occurredAt`), so
"current" refers to the latest activity. The open set indexes that evidence.

## Pull requests

1. What is the current state of pull request `<repo>#<n>`: open or closed,
   merged, draft, and its head commit, as left by its latest
   `pull_request.*` activity?
2. Which reviews of pull request `<pr>` were submitted on its current head
   commit, by whom and with what verdict, and is any of them by someone other
   than the author? (the "no non-author review" input to the review job)
3. Which open, non-draft pull requests have a green `workflow_run.completed`
   on their head commit and no non-author review submitted after it?

## CI

4. For repository `<r>` and workflow `<w>`, what was the conclusion of the
   latest completed run on the default branch, and since when has it been
   failing? (gh-ci-watch's question, answered from facts instead of polling)

## Releases and pushes

5. Which releases were published in repository `<r>` since `<t>`, and which
   pushes reached its default branch since then?

## Participation

6. On which pull requests and issues did login `<l>` author, act or get
   @-mentioned, and which of those threads had activity by someone else after
   `<l>`'s latest activity? (aegis-2no's GitHub half)

## Discussions

7. Which repository discussions and discussion comments were created or edited
   after `<t>`, by which observed sender, and on which distinct discussion
   thread? This earns `GitHubDiscussion`; a discussion is not an issue.

## Deadline subjects

8. Which `GitHubBranch` and repository (`inGitHubRepository`) match the `githubRef`
   seen on a push or either side of a pull request?
9. Which `GitHubLabel` does a PR link to via `githubLabel`, and which
   activity added or removed it? Can a deadline still address the label
   by repository and node id or `githubName` after removal?

## Open pull request index

Which activity won for each PR, including closed PRs that might receive a
late delivery (`githubLatestPRActivity`)? Which winners are open in this
repository (`githubOpenPRActivity`)? Has the repository been reconciled
(`githubPRIndexReady`), and which accepted events still await indexing
(`githubPendingPRActivity`)?
Can we list the PR, number, instant, action, optional head and draft flag
without joining history (`githubOpenPR`, `githubOpenNumber`, `githubOpenAt`,
`githubOpenKind`, `githubOpenHead`, `githubOpenDraft`)?
