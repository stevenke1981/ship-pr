#!/usr/bin/env python3
"""Read-only Git and GitHub preflight inspector for the ship-pr skill.

Collects repository identity, fork/remote mapping, working-tree scope,
commits ahead/behind base, PR templates, matching open PRs, and hygiene
warnings without mutating the repository.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

LARGE_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB

SECRET_PATH_EXACT = {
    ".env",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "credentials.json",
    ".npmrc",
    ".pypirc",
}
SECRET_PATH_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")
ENV_ALLOWLIST_SUFFIXES = (".example", ".sample", ".template", ".dist")
SCRATCH_PATH_PATTERNS = (
    re.compile(r"(^|/)[^/]*_bak\.[^/]+$", re.IGNORECASE),
    re.compile(r"\.(bak|orig|rej|tmp|swp)$", re.IGNORECASE),
    re.compile(r"(^|/)\.DS_Store$"),
    re.compile(r"(^|/)Thumbs\.db$", re.IGNORECASE),
)

# Built without literal credential strings to keep static scanners clean.
DIFF_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key-header", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github-classic-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}\b")),
    ("github-fine-grained-token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws-access-key-id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api-sk-key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
)


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def run_cmd(
    args: list[str],
    cwd: Path,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def git_cmd(args: list[str], cwd: Path, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return run_cmd(["git", "-c", "core.quotepath=false", *args], cwd=cwd, timeout=timeout)


def parse_github_remote(url: str) -> dict[str, str] | None:
    """Parse HTTPS, SSH, or SCP-style Git remote URLs into host/owner/repo."""
    text = url.strip()
    if not text:
        return None

    # SCP-like syntax: git@github.com:owner/repo.git
    scp_match = re.match(r"^(?:[^@/\s]+@)?([^:/\s]+):([^/\s]+)/([^\s]+?)(?:\.git)?/?$", text)
    if scp_match and "://" not in text:
        host, owner, repo = scp_match.groups()
        if "/" in repo:
            return None
        return {
            "host": host,
            "owner": owner,
            "repo": repo,
            "full_name": f"{owner}/{repo}",
        }

    # URL syntax: https://[user@]host[:port]/owner/repo(.git) or ssh://...
    url_match = re.match(
        r"^(?:https?|ssh|git)://(?:[^@/\s]+@)?([^:/\s]+)(?::\d+)?/([^/\s]+)/([^\s/?#]+?)(?:\.git)?/?$",
        text,
    )
    if url_match:
        host, owner, repo = url_match.groups()
        return {
            "host": host,
            "owner": owner,
            "repo": repo,
            "full_name": f"{owner}/{repo}",
        }
    return None


def parse_porcelain_z(raw: str) -> dict[str, list[dict[str, str]]]:
    """Parse `git status --porcelain=v1 -z` output accurately."""
    staged: list[dict[str, str]] = []
    unstaged: list[dict[str, str]] = []
    untracked: list[dict[str, str]] = []
    unmerged: list[dict[str, str]] = []

    tokens = raw.split("\0")
    idx = 0
    unmerged_codes = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}

    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry or len(entry) < 3:
            continue
        code = entry[:2]
        path = entry[3:]
        orig_path = ""
        if code[0] in ("R", "C") or code[1] in ("R", "C"):
            if idx < len(tokens):
                orig_path = tokens[idx]
                idx += 1

        if code == "!!":
            continue
        if code == "??":
            untracked.append({"status": "??", "path": path})
            continue
        if code in unmerged_codes:
            unmerged.append({"status": code, "path": path})
            continue

        if code[0] != " ":
            item = {"status": code[0], "path": path}
            if orig_path:
                item["orig_path"] = orig_path
            staged.append(item)
        if code[1] != " ":
            item = {"status": code[1], "path": path}
            if orig_path:
                item["orig_path"] = orig_path
            unstaged.append(item)

    return {
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
        "unmerged": unmerged,
    }


def detect_in_progress_ops(git_dir: Path) -> list[str]:
    ops: list[str] = []
    checks = (
        ("merge", git_dir / "MERGE_HEAD"),
        ("rebase", git_dir / "REBASE_HEAD"),
        ("rebase-merge", git_dir / "rebase-merge"),
        ("rebase-apply", git_dir / "rebase-apply"),
        ("cherry-pick", git_dir / "CHERRY_PICK_HEAD"),
        ("revert", git_dir / "REVERT_HEAD"),
        ("bisect", git_dir / "BISECT_LOG"),
    )
    for label, marker in checks:
        if marker.exists():
            ops.append(label)
    return ops


def discover_repo_files(repo_root: Path) -> dict[str, list[str]]:
    templates: list[str] = []
    seen_templates: set[str] = set()

    def add_template(path: Path) -> None:
        if path.is_file():
            rel = path.relative_to(repo_root).as_posix()
            key = rel.lower()
            if key not in seen_templates:
                seen_templates.add(key)
                templates.append(rel)

    for candidate in (
        ".github/pull_request_template.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        "docs/pull_request_template.md",
        "docs/PULL_REQUEST_TEMPLATE.md",
        "pull_request_template.md",
        "PULL_REQUEST_TEMPLATE.md",
    ):
        add_template(repo_root / candidate)

    for folder in (".github/PULL_REQUEST_TEMPLATE", ".github/pull_request_template"):
        tpl_dir = repo_root / folder
        if tpl_dir.is_dir():
            for child in sorted(tpl_dir.glob("*.md")):
                add_template(child)

    guidelines: list[str] = []
    seen_guides: set[str] = set()
    for candidate in (
        "AGENTS.md",
        "CLAUDE.md",
        "CONTRIBUTING.md",
        ".github/CONTRIBUTING.md",
    ):
        p = repo_root / candidate
        if p.is_file():
            rel = p.relative_to(repo_root).as_posix()
            if rel.lower() not in seen_guides:
                seen_guides.add(rel.lower())
                guidelines.append(rel)

    workflows: list[str] = []
    wf_dir = repo_root / ".github" / "workflows"
    if wf_dir.is_dir():
        for wf in sorted(wf_dir.iterdir()):
            if wf.is_file() and wf.suffix.lower() in (".yml", ".yaml"):
                workflows.append(wf.relative_to(repo_root).as_posix())

    return {
        "pr_templates": templates,
        "guideline_files": guidelines,
        "workflows": workflows,
    }


def is_risky_secret_path(rel_path: str) -> str | None:
    norm = rel_path.replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    base_lower = base.lower()

    if base_lower in SECRET_PATH_EXACT:
        return "secret-file"
    if base_lower.startswith(".env.") and not base_lower.endswith(ENV_ALLOWLIST_SUFFIXES):
        return "dotenv-file"
    if base_lower.endswith(SECRET_PATH_SUFFIXES):
        return "private-key-or-keystore"
    if base_lower.startswith("service-account") and base_lower.endswith(".json"):
        return "service-account-json"
    return None


def scan_hygiene(
    repo_root: Path,
    status: dict[str, list[dict[str, str]]],
    staged_diff: str,
) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def add_warning(severity: str, category: str, path: str, message: str) -> None:
        key = (severity, category, path)
        if key not in seen:
            seen.add(key)
            warnings.append(
                {
                    "severity": severity,
                    "category": category,
                    "path": path,
                    "message": message,
                }
            )

    groups = (
        ("staged", "high", status["staged"]),
        ("unstaged", "warn", status["unstaged"]),
        ("untracked", "warn", status["untracked"]),
    )
    for bucket, default_sev, items in groups:
        for item in items:
            rel_path = item["path"]
            secret_kind = is_risky_secret_path(rel_path)
            if secret_kind:
                add_warning(
                    "high" if bucket == "staged" else "warn",
                    secret_kind,
                    rel_path,
                    f"Potential sensitive file in {bucket}: {rel_path}",
                )
            for pat in SCRATCH_PATH_PATTERNS:
                if pat.search(rel_path.replace("\\", "/")):
                    add_warning(
                        default_sev,
                        "scratch-or-backup",
                        rel_path,
                        f"Likely backup/scratch artifact in {bucket}: {rel_path}",
                    )
                    break

            abs_path = repo_root / rel_path
            if abs_path.is_file():
                try:
                    size = abs_path.stat().st_size
                except OSError:
                    size = 0
                if size > LARGE_FILE_BYTES:
                    mb = size / (1024 * 1024)
                    add_warning(
                        "warn",
                        "large-file",
                        rel_path,
                        f"Large file ({mb:.1f} MiB) in {bucket}: {rel_path}",
                    )

    # Scan only added lines in staged diff (never echo the matched value).
    current_file = "<unknown>"
    for line in staged_diff.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        added = line[1:]
        for rule_name, pattern in DIFF_SECRET_RULES:
            if pattern.search(added):
                add_warning(
                    "high",
                    f"staged-secret:{rule_name}",
                    current_file,
                    f"Staged diff in {current_file} matched secret pattern '{rule_name}'",
                )

    return warnings


def match_open_prs(
    prs: list[dict[str, Any]],
    expected_base_branch: str,
    expected_head_branch: str,
    expected_head_owner: str | None,
    expected_head_repo: str | None,
) -> list[dict[str, Any]]:
    """Filter open PRs strictly by base branch, head branch, and head repository identity."""
    matched: list[dict[str, Any]] = []
    want_owner = (expected_head_owner or "").lower()
    want_repo = (expected_head_repo or "").lower()

    for pr in prs:
        if pr.get("baseRefName") != expected_base_branch:
            continue
        if pr.get("headRefName") != expected_head_branch:
            continue

        owner_obj = pr.get("headRepositoryOwner") or {}
        repo_obj = pr.get("headRepository") or {}
        got_owner = str(owner_obj.get("login", "")).lower()
        got_repo = str(repo_obj.get("name", "")).lower()

        if want_owner and got_owner and got_owner != want_owner:
            continue
        if want_repo and got_repo and got_repo != want_repo:
            continue

        matched.append(
            {
                "number": pr.get("number"),
                "url": pr.get("url"),
                "title": pr.get("title"),
                "isDraft": pr.get("isDraft"),
                "baseRefName": pr.get("baseRefName"),
                "headRefName": pr.get("headRefName"),
                "headRefOid": pr.get("headRefOid"),
                "headRepository": f"{owner_obj.get('login', '')}/{repo_obj.get('name', '')}".strip("/"),
            }
        )
    return matched


def parse_remotes(cwd: Path) -> dict[str, dict[str, Any]]:
    res = git_cmd(["remote", "-v"], cwd=cwd)
    remotes: dict[str, dict[str, Any]] = {}
    if res.returncode != 0:
        return remotes
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        name, url, direction = parts[0], parts[1], parts[2].strip("()")
        entry = remotes.setdefault(name, {"fetch": None, "push": None, "github": None})
        entry[direction] = url
        if entry["github"] is None:
            entry["github"] = parse_github_remote(url)
    return remotes


def resolve_local_base_branch(cwd: Path, base_remote: str | None) -> str | None:
    if base_remote:
        sym = git_cmd(["symbolic-ref", "--short", f"refs/remotes/{base_remote}/HEAD"], cwd=cwd)
        if sym.returncode == 0 and sym.stdout.strip():
            ref = sym.stdout.strip()
            prefix = f"{base_remote}/"
            return ref[len(prefix) :] if ref.startswith(prefix) else ref

    for candidate in ("main", "master", "develop"):
        if base_remote:
            r = git_cmd(["show-ref", "--verify", "--quiet", f"refs/remotes/{base_remote}/{candidate}"], cwd=cwd)
            if r.returncode == 0:
                return candidate
        r_local = git_cmd(["show-ref", "--verify", "--quiet", f"refs/heads/{candidate}"], cwd=cwd)
        if r_local.returncode == 0:
            return candidate
    return None


def resolve_base_ref(cwd: Path, base_remote: str | None, base_branch: str | None) -> str | None:
    if not base_branch:
        return None
    if base_remote:
        remote_ref = f"refs/remotes/{base_remote}/{base_branch}"
        if git_cmd(["show-ref", "--verify", "--quiet", remote_ref], cwd=cwd).returncode == 0:
            return f"{base_remote}/{base_branch}"
    local_ref = f"refs/heads/{base_branch}"
    if git_cmd(["show-ref", "--verify", "--quiet", local_ref], cwd=cwd).returncode == 0:
        return base_branch
    return None


def query_gh_state(
    cwd: Path,
    remotes: dict[str, dict[str, Any]],
    head_remote: str | None,
    base_repo_override: str | None,
    base_branch_override: str | None,
    current_branch: str | None,
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "available": shutil.which("gh") is not None,
        "authenticated": False,
        "repo_meta": None,
        "base_repo_meta": None,
        "existing_open_prs": [],
        "notes": [],
    }
    if not info["available"]:
        info["notes"].append("gh CLI not found in PATH")
        return info

    auth = run_cmd(["gh", "auth", "status"], cwd=cwd, timeout=15)
    info["authenticated"] = auth.returncode == 0
    if not info["authenticated"]:
        info["notes"].append("gh CLI is not authenticated; skipped remote GitHub queries")
        return info

    head_gh = remotes.get(head_remote or "", {}).get("github") if head_remote else None
    repo_fields = (
        "nameWithOwner,isFork,parent,defaultBranchRef,"
        "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed,"
        "deleteBranchOnMerge,viewerDefaultMergeMethod"
    )
    target_for_view = head_gh["full_name"] if head_gh else None
    cmd = ["gh", "repo", "view", "--json", repo_fields]
    if target_for_view:
        cmd.insert(3, target_for_view)
    view_res = run_cmd(cmd, cwd=cwd, timeout=20)
    if view_res.returncode == 0 and view_res.stdout.strip():
        try:
            info["repo_meta"] = json.loads(view_res.stdout)
        except json.JSONDecodeError:
            info["notes"].append("Failed to parse `gh repo view` JSON")

    # Determine base repository for querying merge methods & open PRs
    base_full_name = base_repo_override
    if not base_full_name:
        meta = info["repo_meta"] or {}
        if meta.get("isFork") and isinstance(meta.get("parent"), dict):
            parent = meta["parent"]
            p_owner = (parent.get("owner") or {}).get("login")
            p_name = parent.get("name")
            if p_owner and p_name:
                base_full_name = f"{p_owner}/{p_name}"
        elif meta.get("nameWithOwner"):
            base_full_name = meta["nameWithOwner"]

    if base_full_name:
        if info["repo_meta"] and info["repo_meta"].get("nameWithOwner", "").lower() == base_full_name.lower():
            info["base_repo_meta"] = info["repo_meta"]
        else:
            b_res = run_cmd(["gh", "repo", "view", base_full_name, "--json", repo_fields], cwd=cwd, timeout=20)
            if b_res.returncode == 0 and b_res.stdout.strip():
                try:
                    info["base_repo_meta"] = json.loads(b_res.stdout)
                except json.JSONDecodeError:
                    info["notes"].append("Failed to parse base `gh repo view` JSON")

    base_meta = info["base_repo_meta"] or info["repo_meta"] or {}
    base_branch = base_branch_override or (base_meta.get("defaultBranchRef") or {}).get("name")

    if base_full_name and base_branch and current_branch and current_branch != base_branch:
        pr_fields = (
            "number,url,title,isDraft,baseRefName,headRefName,"
            "headRefOid,headRepository,headRepositoryOwner"
        )
        list_res = run_cmd(
            [
                "gh",
                "pr",
                "list",
                "--repo",
                base_full_name,
                "--state",
                "open",
                "--base",
                base_branch,
                "--head",
                current_branch,
                "--limit",
                "30",
                "--json",
                pr_fields,
            ],
            cwd=cwd,
            timeout=20,
        )
        if list_res.returncode == 0 and list_res.stdout.strip():
            try:
                raw_prs = json.loads(list_res.stdout)
                expected_owner = head_gh["owner"] if head_gh else None
                expected_repo = head_gh["repo"] if head_gh else None
                info["existing_open_prs"] = match_open_prs(
                    raw_prs,
                    expected_base_branch=base_branch,
                    expected_head_branch=current_branch,
                    expected_head_owner=expected_owner,
                    expected_head_repo=expected_repo,
                )
            except json.JSONDecodeError:
                info["notes"].append("Failed to parse `gh pr list` JSON")
    return info


def collect_preflight(
    repo_path: Path,
    base_repo_override: str | None = None,
    base_branch_override: str | None = None,
    head_remote_override: str | None = None,
    no_gh: bool = False,
    max_commits: int = 50,
) -> dict[str, Any]:
    top = git_cmd(["rev-parse", "--show-toplevel"], cwd=repo_path)
    if top.returncode != 0 or not top.stdout.strip():
        raise RuntimeError(f"Not a Git repository: {repo_path}")

    repo_root = Path(top.stdout.strip()).resolve()
    git_dir_res = git_cmd(["rev-parse", "--git-dir"], cwd=repo_root)
    git_dir_raw = Path(git_dir_res.stdout.strip())
    git_dir = git_dir_raw if git_dir_raw.is_absolute() else (repo_root / git_dir_raw).resolve()

    branch_res = git_cmd(["symbolic-ref", "--short", "-q", "HEAD"], cwd=repo_root)
    current_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else None
    detached_head = current_branch is None

    head_sha_res = git_cmd(["rev-parse", "--verify", "HEAD"], cwd=repo_root)
    head_sha = head_sha_res.stdout.strip() if head_sha_res.returncode == 0 else None

    upstream_res = git_cmd(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], cwd=repo_root)
    upstream_tracking = upstream_res.stdout.strip() if upstream_res.returncode == 0 else None

    remotes = parse_remotes(repo_root)
    head_remote = head_remote_override
    if not head_remote:
        if upstream_tracking and "/" in upstream_tracking:
            candidate = upstream_tracking.split("/", 1)[0]
            if candidate in remotes:
                head_remote = candidate
        if not head_remote:
            if "origin" in remotes:
                head_remote = "origin"
            elif remotes:
                head_remote = next(iter(remotes.keys()))

    base_remote = "upstream" if "upstream" in remotes else head_remote

    gh_info: dict[str, Any]
    if no_gh:
        gh_info = {
            "available": shutil.which("gh") is not None,
            "authenticated": None,
            "repo_meta": None,
            "base_repo_meta": None,
            "existing_open_prs": [],
            "notes": ["GitHub CLI queries skipped (--no-gh)"],
        }
    else:
        gh_info = query_gh_state(
            cwd=repo_root,
            remotes=remotes,
            head_remote=head_remote,
            base_repo_override=base_repo_override,
            base_branch_override=base_branch_override,
            current_branch=current_branch,
        )

    head_gh = remotes.get(head_remote or "", {}).get("github") if head_remote else None
    base_gh = remotes.get(base_remote or "", {}).get("github") if base_remote else None

    base_meta = gh_info.get("base_repo_meta") or gh_info.get("repo_meta") or {}
    repo_meta = gh_info.get("repo_meta") or {}

    base_repo_full = base_repo_override
    if not base_repo_full:
        if base_meta.get("nameWithOwner"):
            base_repo_full = base_meta["nameWithOwner"]
        elif base_gh:
            base_repo_full = base_gh["full_name"]

    # If gh identified a fork parent matching another configured remote, align base_remote
    if base_repo_full:
        for r_name, r_data in remotes.items():
            gh_r = r_data.get("github")
            if gh_r and gh_r["full_name"].lower() == base_repo_full.lower():
                base_remote = r_name
                base_gh = gh_r
                break

    base_branch = (
        base_branch_override
        or (base_meta.get("defaultBranchRef") or {}).get("name")
        or resolve_local_base_branch(repo_root, base_remote)
    )
    base_ref = resolve_base_ref(repo_root, base_remote, base_branch)

    status_res = git_cmd(["status", "--porcelain=v1", "-z"], cwd=repo_root)
    working_tree = parse_porcelain_z(status_res.stdout)
    in_progress_ops = detect_in_progress_ops(git_dir)

    staged_diff_res = git_cmd(["diff", "--cached", "-U0", "--no-color"], cwd=repo_root)
    hygiene_warnings = scan_hygiene(repo_root, working_tree, staged_diff_res.stdout)

    ahead_count = 0
    behind_count = 0
    commits_ahead: list[dict[str, str]] = []
    committed_files: list[dict[str, str]] = []

    if base_ref and head_sha:
        counts = git_cmd(["rev-list", "--left-right", "--count", f"{base_ref}...HEAD"], cwd=repo_root)
        if counts.returncode == 0 and counts.stdout.strip():
            parts = counts.stdout.strip().split()
            if len(parts) == 2:
                behind_count = int(parts[0])
                ahead_count = int(parts[1])

        log_res = git_cmd(
            ["log", f"--max-count={max_commits}", "--format=%H\t%s", f"{base_ref}..HEAD"],
            cwd=repo_root,
        )
        if log_res.returncode == 0:
            for line in log_res.stdout.splitlines():
                if "\t" in line:
                    sha, subject = line.split("\t", 1)
                    commits_ahead.append({"sha": sha, "subject": subject})

        diff_files_res = git_cmd(["diff", "--name-status", f"{base_ref}...HEAD"], cwd=repo_root)
        if diff_files_res.returncode == 0:
            for line in diff_files_res.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    entry = {"status": parts[0], "path": parts[-1]}
                    if len(parts) >= 3:
                        entry["orig_path"] = parts[1]
                    committed_files.append(entry)

    allowed_merge_methods: list[str] = []
    if base_meta:
        if base_meta.get("mergeCommitAllowed"):
            allowed_merge_methods.append("merge")
        if base_meta.get("squashMergeAllowed"):
            allowed_merge_methods.append("squash")
        if base_meta.get("rebaseMergeAllowed"):
            allowed_merge_methods.append("rebase")

    discovered = discover_repo_files(repo_root)
    is_fork = bool(repo_meta.get("isFork")) or (
        bool(base_repo_full and head_gh and base_repo_full.lower() != head_gh["full_name"].lower())
    )
    on_base_branch = bool(current_branch and base_branch and current_branch == base_branch)

    return {
        "repo_root": str(repo_root),
        "branch": {
            "current": current_branch,
            "detached_head": detached_head,
            "head_sha": head_sha,
            "upstream_tracking": upstream_tracking,
            "on_base_branch": on_base_branch,
        },
        "base": {
            "remote": base_remote,
            "repo": base_repo_full,
            "branch": base_branch,
            "ref": base_ref,
        },
        "head": {
            "remote": head_remote,
            "repo": head_gh["full_name"] if head_gh else None,
            "owner": head_gh["owner"] if head_gh else None,
            "branch": current_branch,
            "is_fork": is_fork,
        },
        "remotes": remotes,
        "working_tree": working_tree,
        "in_progress_ops": in_progress_ops,
        "divergence": {
            "ahead_count": ahead_count,
            "behind_count": behind_count,
            "commits_ahead": commits_ahead,
            "commits_truncated": ahead_count > len(commits_ahead),
            "committed_files": committed_files,
        },
        "repo_files": discovered,
        "github": {
            "cli_available": gh_info["available"],
            "authenticated": gh_info["authenticated"],
            "allowed_merge_methods": allowed_merge_methods,
            "default_merge_method": base_meta.get("viewerDefaultMergeMethod") if base_meta else None,
            "delete_branch_on_merge": base_meta.get("deleteBranchOnMerge") if base_meta else None,
            "existing_open_prs": gh_info["existing_open_prs"],
            "notes": gh_info["notes"],
        },
        "hygiene_warnings": hygiene_warnings,
    }


def format_human(data: dict[str, Any]) -> str:
    b = data["branch"]
    base = data["base"]
    head = data["head"]
    wt = data["working_tree"]
    div = data["divergence"]
    gh = data["github"]

    lines = [
        f"Repo: {data['repo_root']}",
        f"Branch: {b['current'] or '(DETACHED HEAD)'} @ {(b['head_sha'] or 'none')[:12]}",
        f"Base: {base['repo'] or '(unknown)'} : {base['branch'] or '(unknown)'} (ref: {base['ref'] or 'none'})",
        f"Head: {head['repo'] or '(unknown)'} : {head['branch'] or '(detached)'} (remote: {head['remote'] or 'none'}, fork: {head['is_fork']})",
        f"Commits vs base: +{div['ahead_count']} ahead / -{div['behind_count']} behind",
        (
            f"Working tree: {len(wt['staged'])} staged, {len(wt['unstaged'])} unstaged, "
            f"{len(wt['untracked'])} untracked, {len(wt['unmerged'])} unmerged"
        ),
    ]
    if b["on_base_branch"]:
        lines.append("Notice: currently on base branch; create a feature branch before committing.")
    if data["in_progress_ops"]:
        lines.append(f"BLOCKER: in-progress git operation(s): {', '.join(data['in_progress_ops'])}")
    if gh["existing_open_prs"]:
        lines.append("Existing open PR(s) for this base/head:")
        for pr in gh["existing_open_prs"]:
            lines.append(f"  - #{pr['number']} ({'draft' if pr['isDraft'] else 'open'}): {pr['url']}")
    if data["repo_files"]["pr_templates"]:
        lines.append(f"PR template(s): {', '.join(data['repo_files']['pr_templates'])}")
    if data["repo_files"]["guideline_files"]:
        lines.append(f"Guidelines: {', '.join(data['repo_files']['guideline_files'])}")
    if data["hygiene_warnings"]:
        lines.append("Hygiene warnings:")
        for w in data["hygiene_warnings"]:
            lines.append(f"  [{w['severity'].upper()}] {w['message']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Read-only Git and GitHub preflight inspector for ship-pr.")
    p.add_argument("--repo-path", default=".", help="Path inside the Git repository (default: current directory)")
    p.add_argument("--base-repo", default=None, help="Override base GitHub repository (owner/repo)")
    p.add_argument("--base-branch", default=None, help="Override base branch name")
    p.add_argument("--head-remote", default=None, help="Override head push remote name")
    p.add_argument("--no-gh", action="store_true", help="Skip GitHub CLI network queries")
    p.add_argument("--max-commits", type=int, default=50, help="Max commits to list in base..HEAD (default: 50)")
    p.add_argument("--json", action="store_true", help="Output structured JSON")
    return p


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        data = collect_preflight(
            repo_path=Path(args.repo_path).resolve(),
            base_repo_override=args.base_repo,
            base_branch_override=args.base_branch,
            head_remote_override=args.head_remote,
            no_gh=args.no_gh,
            max_commits=max(1, args.max_commits),
        )
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(format_human(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
