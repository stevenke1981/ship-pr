# Ship PR — Workflow Edge Cases & Deep Reference

Read this reference when handling forks, mixed working trees, diverged branches, timeout recovery, or merge strategy choices.

## 1. Fork & Remote Identity Resolution

Forked repositories commonly use two remotes:

- `origin`: your fork (`<your-user>/<repo>`) — push target (`head`)
- `upstream`: parent repository (`<upstream-owner>/<repo>`) — PR target (`base`)

Always verify four values explicitly before pushing or creating a PR:

1. `base_repo` (`owner/repo`) and `base_branch` (actual default branch or target release branch)
2. `head_repo` (`owner/repo`) and `head_branch`

### Avoid `gh pr list --head` fork collisions

`gh pr list --head <branch>` filters by **branch name only** (it rejects `<owner>:<branch>`). Two forks can both have an open PR from a branch named `fix/typo`.

Always filter returned open PRs by **both** `headRepositoryOwner.login` and `headRepository.name` (case-insensitive) against your expected `head_repo`. `scripts/pr_preflight.py` performs this check automatically.

When creating the PR, `gh pr create` **does** accept `<owner>:<branch>`:

```bash
gh pr create \
  --repo <base_owner>/<base_repo> \
  --base <base_branch> \
  --head <head_owner>:<head_branch> \
  --title "<title>" \
  --body-file <utf8-body-file>
```

### Guard against stale prior commits (`base...HEAD`)

Before pushing, compare the three-dot range against the latest base ref:

```bash
git fetch <base_remote> <base_branch>
git log --oneline <base_remote>/<base_branch>..HEAD
git diff --stat <base_remote>/<base_branch>...HEAD
```

If commits from an unrelated earlier task appear in `base..HEAD`, do **not** open the PR from this branch as-is: create a fresh branch from `<base_remote>/<base_branch>` and cherry-pick or apply only this task's changes.

## 2. Surgical Staging & Mixed Working Trees

Users frequently keep scratch scripts, local config tweaks, or pre-existing staged work alongside the current task.

- **Separate files:** Stage explicit paths only (`git add -- path/a path/b`). Leave unrelated untracked/modified files untouched and list them in the final report.
- **Pre-existing index entries:** Check `git diff --cached --name-status` before staging. If unrelated changes are already staged:
  - Prefer isolating only task files, or pause and ask if unstaging the user's pre-existing index entries is acceptable. Never discard user edits (`git checkout --`, `git reset --hard`).
- **Mixed edits inside one file:** Use patch/hunk staging (`git add -p -- <file>`) or non-interactive patch application to the index when cleanly separable; if task and unrelated edits overlap on the same lines, ask the user before committing.
- **Secret & artifact hygiene:** Never commit `.env` (except `.env.example`/templates), private keys (`*.pem`, `*.key`, `id_rsa`, `id_ed25519`), credentials files, `*_bak.*` / `*.orig` scratch files, or accidentally generated build artifacts.

## 3. Commit Message & Encoding Hygiene

- Follow the repository's existing commit style (inspect `git log -10 --oneline` or `commitlint` / `CONTRIBUTING.md`).
- Default convention when none is prescribed:
  - Subject: `type(scope): imperative summary` (<= 72 characters, no trailing period)
  - Blank line + short bullet body explaining **what** changed and **why**
- Always write commit messages and PR bodies to temporary UTF-8 files **without BOM** (`git commit -F <file>`, `gh pr create --body-file <file>`) and delete the temp files immediately after. This avoids PowerShell quoting corruption, shell escaping bugs, Windows heredoc backslash truncation, and Windows PowerShell 5.1 `Set-Content -Encoding UTF8` BOM prefixes (prefer Python UTF-8 or `[IO.File]::WriteAllText(..., [Text.UTF8Encoding]::new($false))`).

## 4. Push Divergence & Timeout Recovery

### Diverged remote branch

If `git push -u <remote> <branch>` is rejected as non-fast-forward:

1. Run `git fetch <remote> <branch>` and inspect `git log --oneline HEAD..<remote>/<branch>` and `git log --oneline <remote>/<branch>..HEAD`.
2. Determine whether the remote commits belong to a collaborator, a CI bot, or an older local amendment.
3. Preserve other authors' commits (merge or rebase carefully). Never run `git push --force` or `--force-with-lease` unless the user explicitly authorizes rewriting that branch's history.

### Interrupted or timed-out `gh pr create`

Network timeouts frequently happen **after** GitHub creates the PR on the server.

1. Never blindly retry `gh pr create`.
2. Re-run `python "<skill>/scripts/pr_preflight.py" --json` (or `gh pr list --repo <base> --state open --base <base_branch> --head <head_branch> --json number,url,headRepository,headRepositoryOwner`) first.
3. If the PR already exists, reuse it and verify its title/body instead of opening a duplicate.

## 5. Merge Strategy & Post-Merge Sync

Only execute this section when the user explicitly requested merging (`merge-sync`).

1. **Choose the allowed merge strategy:** Check `allowed_merge_methods` from `pr_preflight.py` (`merge`, `squash`, `rebase`) and inspect `git log -10 --oneline --first-parent <base_remote>/<base_branch>` to match the repo's history style (unless the user explicitly named `--squash` / `--merge` / `--rebase`).
2. **Prevent merge races:** Always pass `--match-head-commit <exact_head_sha>` to `gh pr merge` so a late push cannot be merged unreviewed.
3. **Branch protection & approvals:** If `mergeStateStatus` is `BLOCKED`, `DIRTY`, `BEHIND`, or `DRAFT`, stop and report the exact condition and PR URL. Do not use `--admin` to bypass protections unless explicitly instructed by a repository administrator.
4. **Branch deletion:** Do not pass `--delete-branch` unless the user asked to remove the branch (note that some repos enable `deleteBranchOnMerge` server-side; mention it if GitHub deleted the remote branch automatically).
5. **Fast-forward local sync:**
   ```bash
   git switch <base_branch>
   git pull --ff-only <base_remote> <base_branch>
   git log -3 --oneline
   ```
   If local `<base_branch>` cannot fast-forward because of local commits, stop and report instead of resetting or force-pulling.
