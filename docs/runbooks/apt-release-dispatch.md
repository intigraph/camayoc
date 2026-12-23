# Signed apt repository dispatch

After the release assets are published, the **Notify signed apt repository**
job in `.github/workflows/release.yml` sends a `release-published` repository
dispatch to `scbrown/apt`, whose publisher then repackages the release.

The dispatch only makes packaging start sooner. The apt publisher also runs on
its own schedule and packages any of the three newest releases it is missing.

| `APT_DISPATCH_TOKEN` | Dispatch result | Job |
| --- | --- | --- |
| Unset | Not sent | Passes with a warning |
| Set | HTTP 204 | Passes |
| Set | Any other status, or the request cannot be sent | Fails |

## Without the token

No action is needed on the Camayoc side. The apt schedule asks for a run every
30 minutes, but GitHub starts scheduled runs irregularly and can skip them, so
do not expect the package within 30 minutes. Check the publisher runs instead:

```sh
gh run list --repo scbrown/apt --workflow publish --limit 5
```

A successful publisher run that started after the release should have packaged
it. If that run failed, read its log: the publisher refuses a release that
contains a file it has not qualified, and no dispatch fixes that.

## With the token

The secret is a fine-grained token restricted to `scbrown/apt` with Contents
write access. A person must set it. If the job fails, correct the credential or
network problem, then rerun that job alone. It rebuilds and republishes nothing:

```sh
gh run rerun <release-run-id> --job <notify-apt job id>
```

Confirm delivery in the publisher runs: a `repository_dispatch` run should
appear shortly after the release.

## Confirm the package

Either way, the release is available once the signed stable index lists it. On a
host that uses the repository:

```sh
sudo apt-get update && apt-cache policy camayoc
```

`tests/test_apt_dispatch.py` exercises the step offline with `curl` replaced by
a shell function.
