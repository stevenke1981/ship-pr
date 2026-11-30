# ship-pr

A cross-platform **Agent Skill** (`agentskills.io`) for shipping scoped Git changes to GitHub pull requests cleanly and safely across **Claude Code**, **Codex**, **Antigravity (AGY)**, and **Gemini CLI**.

給 AI 編碼代理使用的跨平台 GitHub PR 交付技能：精準隔離本次任務的變更範圍、核對 `base`/`head` 與 fork 身分、執行專案檢查、推分支並冪等開立/更新 PR、追蹤最新 head SHA 的 CI 狀態，並在明確授權時安全合併與同步主分支。

## Features

- **Explicit Stop Points & Authorization Boundaries:** Supports `local-draft`, `push-branch`, `draft-pr`, `open-pr`, `track-ci`, and `merge-sync` — never silently merges, force-pushes, or deletes branches beyond what you asked for.
- **Read-Only Preflight Inspector (`scripts/pr_preflight.py`):** Captures repo root, branch/detached HEAD, `base` vs. `head` remotes (fork-aware), three-dot divergence, staged/unstaged/untracked scope, PR templates, repo guidelines (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`), matching open PRs (guarding against `gh pr list --head` fork collisions), allowed merge methods, and secret/scratch hygiene warnings without mutating the repo.
- **Deterministic CI & PR Checker (`scripts/pr_checks.py`):** Inspects or `--watch` polls a PR's exact `headRefOid`, synthetic merge commit (`potentialMergeCommit`), deduplicated Check Runs & Commit Statuses, latest workflow `run_attempt`, and clear exit codes (`0` passed, `1` failed, `2` pending, `3` error, `4` no checks).
- **Cross-Platform & Zero Vendor Lock-In:** Standard `SKILL.md` + Codex `agents/openai.yaml` + progressive-disclosure `references/` + fallback PR template + Python 3.9+ stdlib helper scripts.

## Requirements

- `git`
- Python 3.9+ (stdlib only — no `pip install` needed)
- GitHub CLI (`gh`) authenticated via `gh auth login` (for remote GitHub operations)

## Installation

### Windows (PowerShell 5.1 / 7)

```powershell
git clone https://github.com/stevenke1981/ship-pr
cd ship-pr
pwsh -NoProfile -File scripts\install.ps1 -Agent all -DryRun
pwsh -NoProfile -File scripts\install.ps1 -Agent all
```

### macOS / Linux (Bash)

```bash
git clone https://github.com/stevenke1981/ship-pr
cd ship-pr
bash scripts/install.sh --agent all --dry-run
bash scripts/install.sh --agent all
```

### Install Targets

| Agent | Flag value | Target directory |
|---|---|---|
| Claude Code | `claude` | `~/.claude/skills/ship-pr` |
| Codex | `codex` | `~/.codex/skills/ship-pr` |
| Antigravity (AGY) | `agy` | `~/.gemini/config/skills/ship-pr` |
| Gemini CLI / Shared Standard | `agents` | `~/.agents/skills/ship-pr` |

- Pass a comma-separated list (for example `-Agent claude,codex,agy` or `--agent claude,codex`) to install selectively.
- Existing non-git installations are automatically backed up outside every skills directory (`~/.agents/skill-backups/`) before replacement, and every installed file is SHA-256 verified.
- Start a new agent session after installing.

## Usage

Ask your agent naturally (or invoke `/ship-pr` / `$ship-pr`):

- 「幫我把這次改動開成 PR」 / `"Ship these changes as a PR"` (`open-pr`)
- 「先開 draft PR，不要合併」 / `"Open a draft PR for this task"` (`draft-pr`)
- 「只給我這批改動的本機 PR 文案」 / `"Draft the PR description locally only"` (`local-draft`)
- 「只提交並推功能分支」 / `"Commit scoped files and push the branch only"` (`push-branch`)
- 「把改動送 PR 並追到 CI 全綠」 / `"Open the PR and watch CI until green"` (`track-ci`)
- 「提交、開 PR、等 CI 通過後合併並同步 main」 / `"Ship PR, wait for CI, merge into main and sync"` (`merge-sync`)

You can also invoke the helper scripts directly:

```bash
python scripts/pr_preflight.py --json
python scripts/pr_checks.py 42 --repo owner/repo --watch --interval 30 --timeout 900 --json
```

## Repository Structure

```text
SKILL.md                         Core cross-platform skill workflow & guardrails
agents/openai.yaml               Codex interface metadata
assets/pr-body-template.md       Fallback PR body template when repo has none
references/workflow-details.md   Forks, surgical staging, commit hygiene, merge/sync rules
references/ci-and-checks.md      Check runs, synthetic merge commits, reruns & no-check diagnostics
scripts/pr_preflight.py          Read-only Git + GitHub preflight inspector
scripts/pr_checks.py             Read-only PR & CI status checker / watcher
scripts/install.ps1              Windows installer with backup & SHA-256 verification
scripts/install.sh               macOS/Linux installer with backup & SHA-256 verification
tests/run_tests.py               Offline automated test suite (isolated temp dirs)
```

## Testing

```bash
python -B tests/run_tests.py
```

All tests run offline in isolated temporary directories and do not modify your real skill directories or call GitHub APIs.

## License

[MIT](LICENSE)
