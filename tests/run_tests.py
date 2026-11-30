#!/usr/bin/env python3
"""Offline test suite for the ship-pr Agent Skill.

Uses isolated temporary directories only; never touches real user skill folders
or makes network calls.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
PREFLIGHT_SCRIPT = SCRIPTS_DIR / "pr_preflight.py"
CHECKS_SCRIPT = SCRIPTS_DIR / "pr_checks.py"
INSTALL_PS1 = SCRIPTS_DIR / "install.ps1"
INSTALL_SH = SCRIPTS_DIR / "install.sh"

sys.path.insert(0, str(SCRIPTS_DIR))
import pr_checks  # noqa: E402
import pr_preflight  # noqa: E402


def run_proc(args: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    merged_env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env:
        merged_env.update(env)
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=merged_env,
        timeout=60,
        check=False,
    )


def git_run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    res = run_proc(["git", *args], cwd=cwd)
    if res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
    return res


class SkillSpecTests(unittest.TestCase):
    def test_skill_md_frontmatter_and_links(self) -> None:
        skill_md = REPO_ROOT / "SKILL.md"
        text = skill_md.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertTrue(text.startswith("---\n"), "SKILL.md must start with YAML frontmatter")
        self.assertLessEqual(len(lines), 500, "SKILL.md must stay under 500 lines")

        end_idx = lines.index("---", 1)
        fm_text = "\n".join(lines[1:end_idx])
        self.assertIn("name: ship-pr", fm_text)
        self.assertIn("description:", fm_text)
        self.assertIn("Do NOT use", fm_text)

        # Verify description length <= 1024
        for line in lines[1:end_idx]:
            if line.startswith("description:"):
                desc = line.split(":", 1)[1].strip()
                self.assertGreaterEqual(len(desc), 40)
                self.assertLessEqual(len(desc), 1024)

        # Verify every relative resource path mentioned in SKILL.md exists
        for rel in (
            "scripts/pr_preflight.py",
            "scripts/pr_checks.py",
            "assets/pr-body-template.md",
            "references/workflow-details.md",
            "references/ci-and-checks.md",
        ):
            self.assertIn(rel, text)
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing referenced file: {rel}")

    def test_openai_yaml_exists(self) -> None:
        yaml_path = REPO_ROOT / "agents" / "openai.yaml"
        content = yaml_path.read_text(encoding="utf-8")
        self.assertIn("interface:", content)
        self.assertIn("display_name:", content)
        self.assertIn("short_description:", content)


class PreflightUnitTests(unittest.TestCase):
    def test_parse_github_remote(self) -> None:
        cases = [
            ("https://github.com/octocat/hello-world.git", "github.com", "octocat", "hello-world"),
            ("https://github.com/octocat/hello-world", "github.com", "octocat", "hello-world"),
            ("https://user@github.com/octocat/hello-world.git", "github.com", "octocat", "hello-world"),
            ("git@github.com:octocat/hello-world.git", "github.com", "octocat", "hello-world"),
            ("ssh://git@github.com:22/octocat/hello-world.git", "github.com", "octocat", "hello-world"),
            ("git@git.example.com:team/service.git", "git.example.com", "team", "service"),
        ]
        for url, host, owner, repo in cases:
            parsed = pr_preflight.parse_github_remote(url)
            self.assertIsNotNone(parsed, url)
            assert parsed is not None
            self.assertEqual(parsed["host"], host)
            self.assertEqual(parsed["owner"], owner)
            self.assertEqual(parsed["repo"], repo)
            self.assertEqual(parsed["full_name"], f"{owner}/{repo}")

        self.assertIsNone(pr_preflight.parse_github_remote(""))
        self.assertIsNone(pr_preflight.parse_github_remote("/local/path/repo"))

    def test_parse_porcelain_z(self) -> None:
        raw = (
            "M  staged.txt\0"
            " M unstaged.txt\0"
            "MM both.txt\0"
            "R  new name.txt\0old name.txt\0"
            "UU conflict.txt\0"
            "?? untracked 檔案.md\0"
        )
        parsed = pr_preflight.parse_porcelain_z(raw)
        self.assertEqual([x["path"] for x in parsed["staged"]], ["staged.txt", "both.txt", "new name.txt"])
        self.assertEqual(parsed["staged"][2]["orig_path"], "old name.txt")
        self.assertEqual([x["path"] for x in parsed["unstaged"]], ["unstaged.txt", "both.txt"])
        self.assertEqual([x["path"] for x in parsed["unmerged"]], ["conflict.txt"])
        self.assertEqual([x["path"] for x in parsed["untracked"]], ["untracked 檔案.md"])

    def test_match_open_prs_prevents_fork_collision(self) -> None:
        prs = [
            {
                "number": 10,
                "url": "https://github.com/upstream/repo/pull/10",
                "title": "Someone else's fork PR",
                "isDraft": False,
                "baseRefName": "main",
                "headRefName": "fix/typo",
                "headRefOid": "1111111",
                "headRepositoryOwner": {"login": "other-user"},
                "headRepository": {"name": "repo"},
            },
            {
                "number": 11,
                "url": "https://github.com/upstream/repo/pull/11",
                "title": "My fork PR",
                "isDraft": True,
                "baseRefName": "main",
                "headRefName": "fix/typo",
                "headRefOid": "2222222",
                "headRepositoryOwner": {"login": "MyUser"},
                "headRepository": {"name": "Repo"},
            },
        ]
        matched = pr_preflight.match_open_prs(
            prs,
            expected_base_branch="main",
            expected_head_branch="fix/typo",
            expected_head_owner="myuser",
            expected_head_repo="repo",
        )
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["number"], 11)
        self.assertTrue(matched[0]["isDraft"])

    def test_preflight_end_to_end_temp_repo(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ship-pr-git-") as tmp:
            root = Path(tmp)
            upstream_bare = root / "upstream.git"
            fork_bare = root / "fork.git"
            work = root / "work"
            git_run(["init", "--bare", str(upstream_bare)], cwd=root)
            git_run(["init", "--bare", str(fork_bare)], cwd=root)

            work.mkdir()
            git_run(["init", "-b", "main"], cwd=work)
            git_run(["config", "user.name", "Test User"], cwd=work)
            git_run(["config", "user.email", "test@example.com"], cwd=work)

            (work / "README.md").write_text("# Demo\n", encoding="utf-8")
            (work / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
            (work / ".github" / "workflows").mkdir(parents=True)
            (work / ".github" / "pull_request_template.md").write_text("## Summary\n", encoding="utf-8")
            (work / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            git_run(["add", "."], cwd=work)
            git_run(["commit", "-m", "chore: initial commit"], cwd=work)

            git_run(["remote", "add", "upstream", "https://github.com/org/demo.git"], cwd=work)
            git_run(["remote", "add", "origin", "https://github.com/forkuser/demo.git"], cwd=work)
            # Push to local bare repos using explicit paths to populate remote-tracking refs
            git_run(["push", str(upstream_bare), "main:refs/heads/main"], cwd=work)
            git_run(["fetch", str(upstream_bare), "refs/heads/main:refs/remotes/upstream/main"], cwd=work)
            git_run(["symbolic-ref", "refs/remotes/upstream/HEAD", "refs/remotes/upstream/main"], cwd=work)

            # Confirm on_base_branch == True while on main
            res_main = run_proc([sys.executable, "-B", str(PREFLIGHT_SCRIPT), "--repo-path", str(work), "--no-gh", "--json"])
            self.assertEqual(res_main.returncode, 0, res_main.stderr)
            data_main = json.loads(res_main.stdout)
            self.assertTrue(data_main["branch"]["on_base_branch"])

            # Switch to feature branch and add commit + staged/unstaged/untracked + hygiene triggers
            git_run(["switch", "-c", "feat/add-widget"], cwd=work)
            (work / "widget.txt").write_text("hello\n", encoding="utf-8")
            git_run(["add", "widget.txt"], cwd=work)
            git_run(["commit", "-m", "feat: add widget"], cwd=work)

            fake_token = "ghp_" + ("a" * 36)
            (work / "secret_staged.txt").write_text(f"TOKEN={fake_token}\n", encoding="utf-8")
            git_run(["add", "secret_staged.txt"], cwd=work)

            (work / "widget.txt").write_text("hello modified\n", encoding="utf-8")
            (work / "notes_bak.md").write_text("scratch\n", encoding="utf-8")
            (work / ".env").write_text("API=1\n", encoding="utf-8")
            (work / ".env.example").write_text("API=placeholder\n", encoding="utf-8")

            res = run_proc([sys.executable, "-B", str(PREFLIGHT_SCRIPT), "--repo-path", str(work), "--no-gh", "--json"])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn(fake_token, res.stdout, "Preflight must never echo secret values")
            data = json.loads(res.stdout)

            self.assertEqual(data["branch"]["current"], "feat/add-widget")
            self.assertFalse(data["branch"]["on_base_branch"])
            self.assertEqual(data["base"]["remote"], "upstream")
            self.assertEqual(data["base"]["repo"], "org/demo")
            self.assertEqual(data["base"]["branch"], "main")
            self.assertEqual(data["head"]["remote"], "origin")
            self.assertEqual(data["head"]["repo"], "forkuser/demo")
            self.assertTrue(data["head"]["is_fork"])
            self.assertEqual(data["divergence"]["ahead_count"], 1)
            self.assertEqual(data["divergence"]["behind_count"], 0)
            self.assertEqual(len(data["working_tree"]["staged"]), 1)
            self.assertEqual(len(data["working_tree"]["unstaged"]), 1)
            self.assertEqual(len(data["working_tree"]["untracked"]), 3)
            self.assertIn(".github/pull_request_template.md", data["repo_files"]["pr_templates"])
            self.assertIn("AGENTS.md", data["repo_files"]["guideline_files"])
            self.assertIn(".github/workflows/ci.yml", data["repo_files"]["workflows"])

            warn_categories = {w["category"] for w in data["hygiene_warnings"]}
            warn_paths = {w["path"] for w in data["hygiene_warnings"]}
            self.assertIn("staged-secret:github-classic-token", warn_categories)
            self.assertIn("secret-file", warn_categories)
            self.assertIn("scratch-or-backup", warn_categories)
            self.assertNotIn(".env.example", warn_paths)

            # Simulate merge-in-progress
            (work / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
            res_merge = run_proc([sys.executable, "-B", str(PREFLIGHT_SCRIPT), "--repo-path", str(work), "--no-gh", "--json"])
            data_merge = json.loads(res_merge.stdout)
            self.assertIn("merge", data_merge["in_progress_ops"])


class PrChecksTests(unittest.TestCase):
    def _run_offline(self, payload: dict, extra_args: list[str] | None = None) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory(prefix="ship-pr-checks-") as tmp:
            fp = Path(tmp) / "pr.json"
            fp.write_text(json.dumps(payload), encoding="utf-8")
            cmd = [sys.executable, "-B", str(CHECKS_SCRIPT), "--input-json", str(fp), "--json"]
            if extra_args:
                cmd.extend(extra_args)
            res = run_proc(cmd)
            return res.returncode, json.loads(res.stdout)

    def _base_pr(self, rollup: list[dict]) -> dict:
        return {
            "number": 42,
            "url": "https://github.com/org/repo/pull/42",
            "title": "feat: widget",
            "state": "OPEN",
            "isDraft": False,
            "baseRefName": "main",
            "baseRefOid": "aaaa1111",
            "headRefName": "feat/widget",
            "headRefOid": "bbbb2222",
            "headRepositoryOwner": {"login": "org"},
            "headRepository": {"name": "repo"},
            "isCrossRepository": False,
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "autoMergeRequest": None,
            "potentialMergeCommit": {"oid": "cccc3333"},
            "statusCheckRollup": rollup,
        }

    def test_passed_and_rerun_dedup(self) -> None:
        rollup = [
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": "test",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "startedAt": "2026-12-01T00:00:00Z",
                "completedAt": "2026-12-01T00:01:00Z",
            },
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": "test",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
                "startedAt": "2026-12-01T00:05:00Z",
                "completedAt": "2026-12-01T00:06:00Z",
            },
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": "docs-only",
                "status": "COMPLETED",
                "conclusion": "SKIPPED",
                "completedAt": "2026-12-01T00:06:00Z",
            },
            {
                "__typename": "StatusContext",
                "context": "lint/external",
                "state": "SUCCESS",
            },
        ]
        workflow_runs = [
            {"id": 100, "workflow_id": 1, "name": "CI", "event": "pull_request", "head_sha": "old0000", "run_attempt": 1, "status": "completed", "conclusion": "failure"},
            {"id": 101, "workflow_id": 1, "name": "CI", "event": "pull_request", "head_sha": "bbbb2222", "run_attempt": 1, "status": "completed", "conclusion": "failure"},
            {"id": 101, "workflow_id": 1, "name": "CI", "event": "pull_request", "head_sha": "bbbb2222", "run_attempt": 2, "status": "completed", "conclusion": "success"},
            {"id": 102, "workflow_id": 2, "name": "MergeGate", "event": "pull_request", "head_sha": "cccc3333", "run_attempt": 1, "status": "completed", "conclusion": "success"},
        ]
        code, report = self._run_offline(
            {"pr": self._base_pr(rollup), "workflow_runs": workflow_runs},
            extra_args=["--expected-head-sha", "bbbb2222"],
        )
        self.assertEqual(code, 0)
        self.assertEqual(report["checks_summary"]["state"], "passed")
        self.assertEqual(report["checks_summary"]["passed"], 2)
        self.assertEqual(report["checks_summary"]["skipped"], 1)
        self.assertEqual(report["checks_summary"]["failed"], 0)
        self.assertEqual(report["stale_runs_ignored"], 1)
        self.assertEqual(len(report["workflow_runs"]), 2)
        self.assertEqual(report["workflow_runs"][0]["run_attempt"], 2)
        self.assertTrue(report["pr"]["head_sha_matches"])

    def test_pending_failed_cancelled_and_fail_fast(self) -> None:
        code, rep = self._run_offline(
            self._base_pr([{"__typename": "CheckRun", "name": "build", "status": "IN_PROGRESS", "conclusion": ""}])
        )
        self.assertEqual(code, 2)
        self.assertEqual(rep["checks_summary"]["state"], "pending")

        code_fail, rep_fail = self._run_offline(
            self._base_pr([{"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "CANCELLED"}])
        )
        self.assertEqual(code_fail, 1)
        self.assertEqual(rep_fail["checks_summary"]["cancelled"], 1)

        mixed = [
            {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "CheckRun", "name": "e2e", "status": "IN_PROGRESS", "conclusion": ""},
        ]
        code_wait, rep_wait = self._run_offline(self._base_pr(mixed))
        self.assertEqual(code_wait, 2)
        self.assertEqual(rep_wait["checks_summary"]["state"], "failing_in_progress")

        code_ff, _ = self._run_offline(self._base_pr(mixed), extra_args=["--fail-fast"])
        self.assertEqual(code_ff, 1)

    def test_empty_checks_and_head_sha_mismatch(self) -> None:
        code, rep = self._run_offline(self._base_pr([]), extra_args=["--expected-head-sha", "deadbeef"])
        self.assertEqual(code, 4)
        self.assertEqual(rep["checks_summary"]["state"], "no_checks")
        self.assertFalse(rep["pr"]["head_sha_matches"])

        code_allow, _ = self._run_offline(self._base_pr([]), extra_args=["--allow-empty-checks"])
        self.assertEqual(code_allow, 0)


class InstallerTests(unittest.TestCase):
    def test_install_ps1_flow(self) -> None:
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if platform.system() != "Windows" or not shell:
            self.skipTest("PowerShell installer test runs on Windows with pwsh/powershell")

        with tempfile.TemporaryDirectory(prefix="ship-pr-home-") as tmp:
            fake_home = Path(tmp)

            # 1. DryRun creates nothing
            dry = run_proc([shell, "-NoProfile", "-File", str(INSTALL_PS1), "-Agent", "all", "-HomePath", str(fake_home), "-DryRun"])
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("would create", dry.stdout)
            self.assertFalse((fake_home / ".claude" / "skills" / "ship-pr").exists())

            # 2. Fresh install to all 4 targets
            inst = run_proc([shell, "-NoProfile", "-File", str(INSTALL_PS1), "-Agent", "all", "-HomePath", str(fake_home)])
            self.assertEqual(inst.returncode, 0, inst.stdout + inst.stderr)
            for rel in (
                ".claude/skills/ship-pr",
                ".codex/skills/ship-pr",
                ".gemini/config/skills/ship-pr",
                ".agents/skills/ship-pr",
            ):
                dest = fake_home / rel
                self.assertTrue((dest / "SKILL.md").is_file(), f"Missing SKILL.md in {dest}")
                self.assertTrue((dest / "scripts" / "pr_preflight.py").is_file())
                self.assertFalse((dest / "scripts" / "__pycache__").exists())

            # 3. Re-install creates backup outside skills directories
            reinst = run_proc([shell, "-NoProfile", "-File", str(INSTALL_PS1), "-Agent", "claude", "-HomePath", str(fake_home)])
            self.assertEqual(reinst.returncode, 0, reinst.stdout + reinst.stderr)
            self.assertIn("backup:", reinst.stdout)
            backups = list((fake_home / ".agents" / "skill-backups").glob("ship-pr-claude-*"))
            self.assertEqual(len(backups), 1)

            # 4. Refuses to clobber a git clone
            codex_dest = fake_home / ".codex" / "skills" / "ship-pr"
            (codex_dest / ".git").mkdir()
            refused = run_proc([shell, "-NoProfile", "-File", str(INSTALL_PS1), "-Agent", "codex", "-HomePath", str(fake_home)])
            self.assertEqual(refused.returncode, 1)
            self.assertIn("git clone", refused.stdout)

            # 5. Rejects unknown agent
            bad = run_proc([shell, "-NoProfile", "-File", str(INSTALL_PS1), "-Agent", "unknown-agent", "-HomePath", str(fake_home)])
            self.assertEqual(bad.returncode, 2)

    def test_install_sh_flow(self) -> None:
        bash = None
        if platform.system() == "Windows":
            git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
            if git_bash.is_file():
                bash = str(git_bash)
        if not bash:
            found = shutil.which("bash")
            if found and not (platform.system() == "Windows" and "system32" in found.lower()):
                bash = found
        if not bash:
            self.skipTest("bash not installed")

        syntax = run_proc([bash, "-n", str(INSTALL_SH)])
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        with tempfile.TemporaryDirectory(prefix="ship-pr-sh-home-") as tmp:
            fake_home = Path(tmp).as_posix()
            script_posix = INSTALL_SH.as_posix()

            dry = run_proc([bash, script_posix, "--agent", "all", "--home", fake_home, "--dry-run"])
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("would create", dry.stdout)

            inst = run_proc([bash, script_posix, "--agent", "claude,codex", "--home", fake_home])
            self.assertEqual(inst.returncode, 0, inst.stdout + inst.stderr)
            self.assertTrue((Path(tmp) / ".claude" / "skills" / "ship-pr" / "SKILL.md").is_file())
            self.assertTrue((Path(tmp) / ".codex" / "skills" / "ship-pr" / "SKILL.md").is_file())

            reinst = run_proc([bash, script_posix, "--agent", "claude", "--home", fake_home])
            self.assertEqual(reinst.returncode, 0, reinst.stdout + reinst.stderr)
            self.assertIn("backup:", reinst.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
