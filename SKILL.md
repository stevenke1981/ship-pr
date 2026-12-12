---
name: ship-pr
description: 'Ship scoped Git changes as a GitHub pull request (送 PR / 開 PR / 提交並合併): isolate task files, verify base/head and forks, run checks, push a feature branch, open or update the PR, track CI on the exact head SHA, and merge/sync main when authorized. Use when the user asks to "ship PR", "open a PR", "commit and push PR", "open a draft PR", "update PR and watch CI", "merge PR into main", "送 PR", "開 PR", "開 draft PR", "續送 PR", "追到 CI 完成", "提交並合併", or requests an earlier stop point (local PR draft only, push branch only). Do NOT use for cutting versioned GitHub Releases or tags, reviewing another author''s PR without shipping local changes, or routine local commits unrelated to a PR.'
license: MIT
compatibility: Works across Claude Code, Codex, Antigravity (AGY), and Gemini CLI. Helper scripts require Python 3.9+, git, and GitHub CLI (gh) for remote GitHub operations.
metadata:
  author: stevenke1981
  version: "1.0.0"
  standard: agentskills.io
---

# Ship PR

Deliver a clean, reviewable GitHub pull request where a reviewer can immediately see what changed, why it changed, and exactly what was verified. Repository rules (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, CI workflows) override defaults below.

`<skill>` refers to the directory containing this `SKILL.md`. On POSIX systems replace `python` with `python3` if needed.

## Stop-Point & Authorization Matrix

Honor the exact stop point the user asked for. Never escalate past it (for example, do not merge when the user only asked to open a PR, and do not delete remote branches unless asked).

| User intent / examples | Stop point | Authorized actions |
|---|---|---|
| 「只給我 PR 文案」「draft PR body locally」 | `local-draft` | Read-only preflight + checks; output PR title/body only (no commit/push/PR) |
| 「提交並推分支」「push branch only」 | `push-branch` | Branch, scoped commit, normal push, verify remote head SHA |
| 「開 draft PR」「open a draft PR」 | `draft-pr` | Branch, scoped commit, push, create/update Draft PR on GitHub |
| 「送 PR」「開 PR」「ship PR」「續送 PR」 | `open-pr` | Branch, scoped commit, push, create/update Open PR, read back URL/SHA/checks |
| 「開 PR 並追到 CI 完成」「watch CI until green」 | `track-ci` | Everything in `open-pr`, then track exact head SHA checks to terminal state (fix in-scope failures & re-track) |
| 「提交並合併」「開 PR 並合併到 main」「ship and merge」 | `merge-sync` | Everything in `track-ci`, then verify required checks/reviews/protection, merge with `--match-head-commit`, and sync local base branch |

- Asking to "open a PR" (`open-pr` / `draft-pr`) covers the scoped commit and feature-branch push required to deliver it.
- Enabling auto-merge, deleting branches, force-pushing, or cutting a release always requires explicit authorization.

## 1. Preflight & Scope Isolation (Read-Only)

Run the read-only preflight inspector first:

```bash
python "<skill>/scripts/pr_preflight.py" --json
```

1. **Read repo conventions:** Inspect `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, PR templates, and `.github/workflows/` listed by preflight.
2. **Isolate task scope strictly:** Separate files changed for THIS task from pre-existing unrelated modifications, pre-existing staged entries, and untracked scratch files.
   - **Never** run `git add -A` or `git add .`.
   - If a file mixes task edits and unrelated edits, isolate only in-scope hunks. If ownership is genuinely ambiguous, pause and ask the user before staging.
3. **Verify base vs. head identity (fork-safe):** Confirm `base` (`owner/repo` + branch) and `head` (`owner/repo` + branch). On forks, the push remote (`origin`) often differs from the PR target (`upstream`). Inspect the three-dot diff (`<base_ref>...HEAD`) and commit list to ensure commits from unrelated earlier work do not ride along.
4. **Check hygiene warnings:** Stop before committing if preflight flags secrets, private keys, `.env` files, backup/scratch artifacts, or merge/rebase in progress.
5. **Nothing to ship:** If there are no in-scope working-tree changes and no unpushed in-scope commits ahead of base, stop and report clearly.

## 2. Local Verification (Repo Gates)

1. Run the project's required and change-relevant checks (format, lint, typecheck, targeted tests, CI parity commands).
2. Capture exact commands, exit codes (never hide failures behind filtered pipes), pass/fail counts, and honest skip reasons.
3. Fix regressions caused by this task and re-run affected checks.
4. Pre-existing environment-only failures verified identically on base may proceed only if explicitly documented in the PR body. For `draft-pr`, incomplete or pending checks may be labeled honestly as WIP.

## 3. Branch & Scoped Commit

*(Skip committing/branching for `local-draft`.)*

1. If currently on the default/base branch (or detached HEAD), create a feature branch from the intended base commit:
   ```bash
   git switch -c <type>/<short-kebab-topic>
   ```
   (`feat/`, `fix/`, `docs/`, `refactor/`, `chore/`, `test/`). Uncommitted edits travel with the switch.
2. Stage **only** in-scope files (`git add -- <paths>`) or hunks. Review `git diff --cached` before committing.
3. Write the commit message (matching repo convention; default to imperative Conventional Commits `type(scope): summary` <= 72 chars plus a short body explaining what and why) to a UTF-8 temporary file, commit with `git commit -F <msg-file>`, and remove the temporary file. Using a file avoids PowerShell/shell quoting and backslash bugs.

## 4. Push & Idempotent PR Creation / Update

1. **Push normally:** `git push -u <head-remote> <head-branch>` and confirm the remote head SHA matches `git rev-parse HEAD`.
   - Never `--force` push without explicit user authorization. If the remote branch diverged, inspect incoming commits and preserve other authors' work first.
   - If the stop point is `push-branch`, stop here and report.
2. **Idempotent lookup before creation:** Check preflight's `existing_open_prs` (or query open PRs for the exact `base` repo/branch and `head` branch, verifying **both** `headRepositoryOwner` and `headRepository` to avoid fork branch name collisions — note `gh pr list --head` does not accept `owner:branch`).
   - **Existing open PR found:** Reuse its URL. Preserve author-written context and existing draft state; update title/body only where needed to cover the new commits.
   - **No open PR exists:** Build the PR body using the repo's PR template if present, else use `assets/pr-body-template.md`. Include behavior changes, rationale, honest test evidence, known limitations, and any left-out local files. Wrap code tokens like `@scope/pkg` in backticks to avoid unintended GitHub mentions.
3. **Create PR cleanly:** Write the body to a UTF-8 file and pass explicit flags:
   ```bash
   gh pr create --repo <base_owner>/<base_repo> --base <base_branch> --head <head_owner>:<head_branch> --title "<title>" --body-file <body-file>
   ```
   Add `--draft` for `draft-pr`. Clean up the temporary body file afterward.
4. **Timeout recovery:** If `gh pr create` times out or disconnects, re-query remote open PRs for the same `(base, head)` **before** retrying so you never create duplicate PRs.

For fork details, partial staging, commit hygiene, and merge strategies, read `references/workflow-details.md`.

## 5. Verify PR & Track CI

Re-read the PR and inspect checks with the deterministic checker:

```bash
python "<skill>/scripts/pr_checks.py" <pr-number-or-url> --repo <base_owner>/<base_repo> --json
```

- Confirm URL, `base`, `head`, exact `headRefOid`, draft status, and normalized check states (`passed`, `pending`, `failed`, `cancelled`, `skipped`, `no_checks`).
- For `track-ci` or `merge-sync`, poll to terminal state:
  ```bash
  python "<skill>/scripts/pr_checks.py" <pr-number-or-url> --repo <base_owner>/<base_repo> --watch --interval 30 --timeout 900 --json
  ```
- Verify workflow runs belong to the current `headRefOid` (or its synthetic merge commit `potentialMergeCommit.oid`) and evaluate the latest attempt on reruns.
- **No checks reported (`exit 4`):** Inspect `.github/workflows/` for event triggers, branch/path filters, draft guards, or fork approval requirements to distinguish "legitimately skipped" from "should have triggered".
- **Check failure (`exit 1`):** Read the failed step logs. If caused by an in-scope bug, fix, commit, push, and re-track the new head SHA. If blocked by manual approval, missing runner, or external permissions, stop and report the concrete dependency.

For synthetic merge commits, rerun attempts, and missing-run diagnostics, read `references/ci-and-checks.md`.

## 6. Merge & Sync Base Branch (Authorized `merge-sync` Only)

1. Confirm the user explicitly authorized merging.
2. Re-verify on the live PR: `headRefOid` equals the verified commit, `isDraft == false`, no conflicts (`mergeStateStatus`), required checks are green, and required reviews/branch protection rules are satisfied.
   - **Stale green:** check when the passing run finished. If it is more than a few days old, or the toolchain or dependencies are unpinned (`nightly`, `latest`, no lockfile), re-run CI before merging; the same SHA can fail on a newer compiler.
3. Pick the merge method allowed by the repository (check preflight's `allowed_merge_methods` and repo history; default to `--merge`, or `--squash` / `--rebase` when the repo or user specifies it) and **always** guard against races with `--match-head-commit`:
   ```bash
   gh pr merge <pr-number> --repo <base_owner>/<base_repo> --merge --match-head-commit <head_sha>
   ```
   Do not pass `--delete-branch` unless the user requested branch cleanup.
4. If merge is blocked (conflicts, missing approval, branch protection, failing check), stop and report the reason and PR URL without bypassing rules.
5. Sync local base branch:
   ```bash
   git switch <base_branch> && git pull --ff-only <base_remote> <base_branch> && git log -3 --oneline
   ```
   Confirm any intentionally untouched unrelated working-tree files are still intact.

## 7. Output Contract (Report in User's Language)

Always deliver a concise, truthful report containing:

- **Stop point reached & deliverable:** PR URL + number (or pushed branch / local draft).
- **Git identity:** `base` (`owner/repo:branch`), `head` (`owner/repo:branch`), head SHA, and merge commit SHA (if merged).
- **Files:** Committed files vs. intentionally untouched local changes.
- **Verification & CI:** Local commands and outcomes, remote CI status for the exact head SHA, and anything **not** verified.
- **Blockers / follow-ups:** Exact step that succeeded and what remains (if stopped early).

## Guardrails

- **No blind staging:** Never run `git add -A` or `git add .` when unrelated files exist.
- **No secret leaks:** Never commit detected credentials, private keys, or `.env` files.
- **No unrequested destructive actions:** Never `--force` push, merge, enable auto-merge, or delete remote branches without explicit authorization.
- **No fabricated verification:** Report exact commands and failures honestly; never claim checks passed if they were skipped or failed.
- **No vendor lock-in:** Do not inject tool-branded footers or hardcoded personal/project toolchains unless the repository explicitly requires them.
