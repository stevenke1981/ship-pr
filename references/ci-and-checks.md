# Ship PR — CI Checks, Synthetic Merge Commits & Diagnostics

Read this reference when tracking CI (`track-ci` / `merge-sync`), investigating `no_checks`, handling reruns, or debugging failing checks.

## 1. Check Data Sources on GitHub

A pull request's check status can come from three distinct GitHub mechanisms:

1. **Check Runs** (GitHub Actions jobs, GitHub Apps like CodeQL / Vercel): expose `status` (`QUEUED`, `IN_PROGRESS`, `WAITING`, `PENDING`, `REQUESTED`, `COMPLETED`) and `conclusion` (`SUCCESS`, `NEUTRAL`, `SKIPPED`, `FAILURE`, `TIMED_OUT`, `ACTION_REQUIRED`, `STARTUP_FAILURE`, `CANCELLED`, `STALE`).
2. **Commit Statuses** (`StatusContext`, legacy CI or external webhooks): expose `state` (`EXPECTED`, `PENDING`, `SUCCESS`, `FAILURE`, `ERROR`).
3. **Workflow Runs** (`/actions/runs`): track workflow-level `event` (`pull_request`, `pull_request_target`, `push`, etc.), `run_attempt`, `head_sha`, and job logs.

`gh pr view --json statusCheckRollup` aggregates Check Runs and Status Contexts for the PR head, and `scripts/pr_checks.py` normalizes them into five buckets:

| Bucket | Meaning |
|---|---|
| `passed` | `SUCCESS` or `NEUTRAL` |
| `skipped` | `SKIPPED` (evaluated and skipped by condition) |
| `pending` | `QUEUED`, `IN_PROGRESS`, `WAITING`, `PENDING`, `REQUESTED`, `EXPECTED` |
| `failed` | `FAILURE`, `TIMED_OUT`, `ACTION_REQUIRED`, `STARTUP_FAILURE`, `STALE`, `ERROR` |
| `cancelled` | `CANCELLED` |

## 2. Exact Head SHA & Synthetic Merge Commits

GitHub Actions `pull_request` workflows execute on GitHub's **synthetic merge commit** (`refs/pull/<number>/merge`), whose SHA is exposed in `gh pr view --json potentialMergeCommit`.

- `actions/runs` records the PR's **`head_sha`** (matching `pr.headRefOid`) even when the checkout uses `refs/pull/<n>/merge`.
- Stale runs from an **earlier** commit on the same branch must never be mistaken for checks on the latest push.
- Always confirm:
  1. `pr.headRefOid` matches the commit you just pushed (`git rev-parse HEAD`).
  2. Every workflow run evaluated has `head_sha == pr.headRefOid` (or matches `potentialMergeCommit.oid` for check runs attached to the merge ref).
  3. On reruns, evaluate the **highest `run_attempt`** (or latest `startedAt` / `completedAt` check run for the same `(workflowName, name)`).

## 3. Diagnosing `no_checks` (Exit Code `4`)

When `pr_checks.py` reports `no_checks`, do **not** blindly assume CI is broken or blindly assume everything is safe. Inspect `.github/workflows/*.yml` and the PR state:

| Possible cause | How to verify | What to report |
|---|---|---|
| Repo has no CI workflows | No `.github/workflows/*.yml` files | Explicitly note no CI workflows exist; rely on local verification |
| Trigger/branch filter excluded base | Workflow `on.pull_request.branches` does not include `baseRefName` | Note skipped by branch filter |
| Path filter excluded touched files | Workflow `paths` / `paths-ignore` does not match `git diff --name-only base...HEAD` | Note legitimately skipped by path filter |
| Draft PR skipped by workflow | Workflow checks `if: github.event.pull_request.draft == false` or only triggers on `ready_for_review` | Note checks wait until PR is marked ready |
| First-time fork contributor gate | Workflow run shows `action_required` / awaiting maintainer approval | Report exact maintainer approval blocker |
| Event indexing delay (10-30 s after push) | Wait briefly and re-check once before concluding `no_checks` | Report after re-check |
| Workflow syntax / YAML error | `gh run list --branch <head_branch> --limit 5` shows `startup_failure` | Inspect workflow YAML and report failure |

## 4. Handling Failing Checks

1. Identify the failed run/job URL from `pr_checks.py --json`.
2. Read the failed step log:
   ```bash
   gh run view <run-id> --repo <base_owner>/<base_repo> --log-failed
   ```
3. Classify the failure:
   - **In-scope regression:** Reproduce locally, fix cleanly, re-run local checks, commit & push to the same branch, then switch CI tracking to the **new** `headRefOid`.
   - **External / infrastructure / approval blocker** (missing secret on fork, self-hosted runner offline, manual environment approval, rate limit, flaky upstream service): Do not hack around it. Stop and report the exact job, error excerpt, and required external action.
   - **Clear transient flake:** Only re-run failed jobs (`gh run rerun <run-id> --failed`) when logs confirm an external transient error, then track the new `run_attempt` and disclose the rerun in the final report.

## 5. Required Checks & Branch Protection

Even if all visible checks are green, a PR may still be unmergeable due to:

- `mergeStateStatus == "BEHIND"`: branch protection requires being up to date with base.
- `mergeStateStatus == "DIRTY"`: merge conflict with base.
- `mergeStateStatus == "BLOCKED"` or `reviewDecision == "REVIEW_REQUIRED"` / `"CHANGES_REQUESTED"`: missing approving review, unresolved review conversations, or a required status check that has not yet reported.
- `isDraft == true`: PR is still a draft.

Always report the exact `mergeStateStatus` and `reviewDecision` when stopping on a merge block.
