#!/usr/bin/env python3
"""Read-only GitHub PR status and CI check inspector for the ship-pr skill.

Inspects a pull request's head SHA, draft/merge readiness, normalized check
runs / commit statuses, and matching GitHub Actions workflow runs (handling
reruns and synthetic merge commits).

Exit codes:
  0: Checks passed (or no_checks when --allow-empty-checks is set)
  1: One or more checks failed or were cancelled
  2: Checks are still pending (or --watch timed out while pending)
  3: CLI, API, or input error
  4: No checks reported (without --allow-empty-checks)
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PR_VIEW_FIELDS = (
    "number,url,title,state,isDraft,baseRefName,baseRefOid,headRefName,headRefOid,"
    "headRepository,headRepositoryOwner,isCrossRepository,mergeable,mergeStateStatus,"
    "reviewDecision,autoMergeRequest,potentialMergeCommit,statusCheckRollup"
)

PASS_CONCLUSIONS = {"SUCCESS", "NEUTRAL"}
SKIP_CONCLUSIONS = {"SKIPPED"}
CANCEL_CONCLUSIONS = {"CANCELLED"}
FAIL_CONCLUSIONS = {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE"}
PENDING_STATUSES = {"QUEUED", "IN_PROGRESS", "WAITING", "PENDING", "REQUESTED", "EXPECTED"}


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def run_cmd(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def classify_rollup_item(item: dict[str, Any]) -> dict[str, Any]:
    typename = item.get("__typename") or ""
    if typename == "StatusContext" or ("context" in item and "state" in item and "conclusion" not in item):
        name = str(item.get("context") or "status")
        raw_state = str(item.get("state") or "").upper()
        if raw_state == "SUCCESS":
            bucket = "passed"
        elif raw_state in ("PENDING", "EXPECTED", ""):
            bucket = "pending"
        else:
            bucket = "failed"
        return {
            "kind": "StatusContext",
            "workflow": "",
            "name": name,
            "bucket": bucket,
            "status": raw_state,
            "conclusion": raw_state,
            "url": item.get("targetUrl") or "",
            "timestamp": str(item.get("createdAt") or ""),
            "description": item.get("description") or "",
        }

    # Default: CheckRun
    name = str(item.get("name") or "check")
    workflow = str(item.get("workflowName") or "")
    status = str(item.get("status") or "").upper()
    conclusion = str(item.get("conclusion") or "").upper()

    if status and status != "COMPLETED":
        bucket = "pending"
    elif conclusion in PASS_CONCLUSIONS:
        bucket = "passed"
    elif conclusion in SKIP_CONCLUSIONS:
        bucket = "skipped"
    elif conclusion in CANCEL_CONCLUSIONS:
        bucket = "cancelled"
    elif conclusion in FAIL_CONCLUSIONS:
        bucket = "failed"
    elif not conclusion:
        bucket = "pending"
    else:
        bucket = "failed"

    timestamp = str(item.get("completedAt") or item.get("startedAt") or "")
    return {
        "kind": "CheckRun",
        "workflow": workflow,
        "name": name,
        "bucket": bucket,
        "status": status,
        "conclusion": conclusion,
        "url": item.get("detailsUrl") or "",
        "timestamp": timestamp,
        "description": "",
    }


def deduplicate_checks(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the newest check entry per (kind, workflow, name) when reruns appear."""
    latest: dict[tuple[str, str, str], tuple[str, int, dict[str, Any]]] = {}
    for idx, chk in enumerate(checks):
        key = (chk["kind"], chk["workflow"], chk["name"])
        ts = chk.get("timestamp") or ""
        prev = latest.get(key)
        if prev is None or (ts, idx) >= (prev[0], prev[1]):
            latest[key] = (ts, idx, chk)
    return [entry[2] for _, entry in sorted(latest.items(), key=lambda kv: kv[1][1])]


def normalize_workflow_runs(
    workflow_runs: list[dict[str, Any]],
    head_sha: str,
    potential_merge_sha: str | None,
) -> dict[str, Any]:
    """Select latest attempt per workflow for runs matching current PR head or synthetic merge SHA."""
    valid_shas = {s for s in (head_sha, potential_merge_sha) if s}
    latest_by_wf: dict[tuple[str, str], dict[str, Any]] = {}
    stale_runs = 0

    for run in workflow_runs:
        run_sha = str(run.get("head_sha") or "")
        if valid_shas and run_sha and run_sha not in valid_shas:
            stale_runs += 1
            continue
        wf_key = (str(run.get("workflow_id") or run.get("name") or run.get("id")), str(run.get("event") or ""))
        attempt = int(run.get("run_attempt") or 1)
        run_id = int(run.get("id") or 0)
        prev = latest_by_wf.get(wf_key)
        if prev is None or (attempt, run_id) > (int(prev.get("run_attempt") or 1), int(prev.get("id") or 0)):
            latest_by_wf[wf_key] = run

    normalized: list[dict[str, Any]] = []
    for run in latest_by_wf.values():
        status = str(run.get("status") or "").upper()
        conclusion = str(run.get("conclusion") or "").upper()
        if status and status != "COMPLETED":
            bucket = "pending"
        elif conclusion in PASS_CONCLUSIONS:
            bucket = "passed"
        elif conclusion in SKIP_CONCLUSIONS:
            bucket = "skipped"
        elif conclusion in CANCEL_CONCLUSIONS:
            bucket = "cancelled"
        elif conclusion in FAIL_CONCLUSIONS:
            bucket = "failed"
        elif not conclusion:
            bucket = "pending"
        else:
            bucket = "failed"

        normalized.append(
            {
                "id": run.get("id"),
                "name": run.get("name"),
                "event": run.get("event"),
                "head_sha": run.get("head_sha"),
                "run_attempt": int(run.get("run_attempt") or 1),
                "status": status,
                "conclusion": conclusion,
                "bucket": bucket,
                "url": run.get("html_url") or "",
            }
        )

    normalized.sort(key=lambda r: (str(r.get("name") or ""), int(r.get("id") or 0)))
    return {
        "matching_runs": normalized,
        "stale_runs_ignored": stale_runs,
    }


def evaluate_pr_snapshot(
    pr_data: dict[str, Any],
    workflow_runs: list[dict[str, Any]] | None = None,
    expected_head_sha: str | None = None,
) -> dict[str, Any]:
    head_sha = str(pr_data.get("headRefOid") or "")
    potential_merge = pr_data.get("potentialMergeCommit") or {}
    potential_merge_sha = potential_merge.get("oid") if isinstance(potential_merge, dict) else None

    rollup = pr_data.get("statusCheckRollup") or []
    raw_checks = [classify_rollup_item(item) for item in rollup if isinstance(item, dict)]
    checks = deduplicate_checks(raw_checks)

    wf_info = normalize_workflow_runs(workflow_runs or [], head_sha, potential_merge_sha)
    matching_runs = wf_info["matching_runs"]

    counts = {"passed": 0, "skipped": 0, "pending": 0, "failed": 0, "cancelled": 0}
    for chk in checks:
        counts[chk["bucket"]] += 1

    # Determine overall state across checks (and matching workflow runs if rollup is still empty)
    if len(checks) == 0:
        wf_pending = sum(1 for r in matching_runs if r["bucket"] == "pending")
        wf_bad = sum(1 for r in matching_runs if r["bucket"] in ("failed", "cancelled"))
        wf_ok = sum(1 for r in matching_runs if r["bucket"] in ("passed", "skipped"))
        if wf_pending > 0:
            overall = "failing_in_progress" if wf_bad > 0 else "pending"
        elif wf_bad > 0:
            overall = "failed"
        elif wf_ok > 0:
            overall = "passed"
        else:
            overall = "no_checks"
    else:
        bad = counts["failed"] + counts["cancelled"]
        if counts["pending"] > 0:
            overall = "failing_in_progress" if bad > 0 else "pending"
        elif bad > 0:
            overall = "failed"
        else:
            overall = "passed"

    head_owner = (pr_data.get("headRepositoryOwner") or {}).get("login")
    head_repo_name = (pr_data.get("headRepository") or {}).get("name")
    head_repo_full = f"{head_owner}/{head_repo_name}" if head_owner and head_repo_name else None

    head_sha_matches = None
    if expected_head_sha:
        head_sha_matches = head_sha.lower().startswith(expected_head_sha.lower()) or expected_head_sha.lower().startswith(
            head_sha.lower()
        )

    return {
        "pr": {
            "number": pr_data.get("number"),
            "url": pr_data.get("url"),
            "title": pr_data.get("title"),
            "state": pr_data.get("state"),
            "isDraft": pr_data.get("isDraft"),
            "baseRefName": pr_data.get("baseRefName"),
            "baseRefOid": pr_data.get("baseRefOid"),
            "headRefName": pr_data.get("headRefName"),
            "headRefOid": head_sha,
            "headRepository": head_repo_full,
            "isCrossRepository": pr_data.get("isCrossRepository"),
            "potentialMergeCommitOid": potential_merge_sha,
            "mergeable": pr_data.get("mergeable"),
            "mergeStateStatus": pr_data.get("mergeStateStatus"),
            "reviewDecision": pr_data.get("reviewDecision"),
            "autoMergeEnabled": pr_data.get("autoMergeRequest") is not None,
            "head_sha_matches": head_sha_matches,
        },
        "checks_summary": {
            "state": overall,
            "total": len(checks),
            **counts,
        },
        "checks": checks,
        "workflow_runs": matching_runs,
        "stale_runs_ignored": wf_info["stale_runs_ignored"],
    }


def extract_repo_from_pr_url(url: str) -> str | None:
    m = re.match(r"^https?://[^/]+/([^/]+/[^/]+)/pull/\d+", url or "")
    return m.group(1) if m else None


def fetch_live_snapshot(pr_ref: str | None, repo: str | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cmd = ["gh", "pr", "view"]
    if pr_ref:
        cmd.append(pr_ref)
    if repo:
        cmd.extend(["--repo", repo])
    cmd.extend(["--json", PR_VIEW_FIELDS])

    res = run_cmd(cmd, timeout=30)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "gh pr view failed").strip()
        raise RuntimeError(err)
    pr_data = json.loads(res.stdout)

    workflow_runs: list[dict[str, Any]] = []
    target_repo = repo or extract_repo_from_pr_url(str(pr_data.get("url") or ""))
    head_sha = str(pr_data.get("headRefOid") or "")
    if target_repo and head_sha:
        api_res = run_cmd(
            ["gh", "api", f"repos/{target_repo}/actions/runs?head_sha={head_sha}&per_page=50"],
            timeout=30,
        )
        if api_res.returncode == 0 and api_res.stdout.strip():
            try:
                payload = json.loads(api_res.stdout)
                if isinstance(payload, dict) and isinstance(payload.get("workflow_runs"), list):
                    workflow_runs = payload["workflow_runs"]
            except json.JSONDecodeError:
                pass
    return pr_data, workflow_runs


def exit_code_for_state(state: str, allow_empty_checks: bool, fail_fast: bool) -> int:
    if state == "passed":
        return 0
    if state == "no_checks":
        return 0 if allow_empty_checks else 4
    if state == "failed":
        return 1
    if state == "failing_in_progress":
        return 1 if fail_fast else 2
    if state == "pending":
        return 2
    return 3


def format_human(report: dict[str, Any]) -> str:
    pr = report["pr"]
    s = report["checks_summary"]
    lines = [
        f"PR #{pr['number']} ({pr['state']}{', DRAFT' if pr['isDraft'] else ''}): {pr['url']}",
        f"Base <- Head: {pr['baseRefName']} <- {pr['headRepository'] or ''}:{pr['headRefName']} @ {(pr['headRefOid'] or '')[:12]}",
        f"Mergeability: {pr['mergeable']} | MergeState: {pr['mergeStateStatus']} | Review: {pr['reviewDecision'] or 'NONE'}",
        (
            f"Checks [{s['state'].upper()}]: total={s['total']} "
            f"(passed={s['passed']}, skipped={s['skipped']}, pending={s['pending']}, "
            f"failed={s['failed']}, cancelled={s['cancelled']})"
        ),
    ]
    if pr.get("head_sha_matches") is False:
        lines.append("WARNING: live PR headRefOid does NOT match --expected-head-sha!")
    for chk in report["checks"]:
        prefix = f"{chk['workflow']} / " if chk["workflow"] else ""
        lines.append(f"  - [{chk['bucket'].upper()}] {prefix}{chk['name']} ({chk['conclusion'] or chk['status']})")
    if report["workflow_runs"]:
        lines.append("Matching workflow runs (latest attempt per workflow):")
        for run in report["workflow_runs"]:
            lines.append(
                f"  - [{run['bucket'].upper()}] {run['name']} (event={run['event']}, attempt={run['run_attempt']}, id={run['id']})"
            )
    if report["stale_runs_ignored"]:
        lines.append(f"Ignored {report['stale_runs_ignored']} stale workflow run(s) from older commits.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Inspect GitHub PR status and CI checks for ship-pr.")
    p.add_argument("pr", nargs="?", default=None, help="PR number, URL, or branch (default: current branch)")
    p.add_argument("--repo", default=None, help="Target GitHub repository (owner/repo)")
    p.add_argument("--expected-head-sha", default=None, help="Verify live PR headRefOid matches this commit SHA")
    p.add_argument("--watch", action="store_true", help="Poll until checks reach a terminal state or timeout")
    p.add_argument("--interval", type=int, default=30, help="Polling interval in seconds when --watch is set (default: 30)")
    p.add_argument("--timeout", type=int, default=900, help="Max watch duration in seconds (default: 900)")
    p.add_argument("--fail-fast", action="store_true", help="Return failure immediately if any check fails while others run")
    p.add_argument("--allow-empty-checks", action="store_true", help="Treat no_checks as exit code 0 instead of 4")
    p.add_argument("--input-json", default=None, help="Offline JSON file for deterministic evaluation/testing")
    p.add_argument("--json", action="store_true", help="Output structured JSON")
    return p


def load_offline_input(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "pr" in payload and isinstance(payload["pr"], dict):
        return payload["pr"], list(payload.get("workflow_runs") or [])
    if isinstance(payload, dict):
        return payload, []
    raise ValueError("Input JSON must be an object")


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    interval = max(1, args.interval)
    timeout = max(1, args.timeout)
    deadline = time.monotonic() + timeout

    try:
        while True:
            if args.input_json:
                pr_data, wf_runs = load_offline_input(Path(args.input_json))
            else:
                pr_data, wf_runs = fetch_live_snapshot(args.pr, args.repo)

            report = evaluate_pr_snapshot(
                pr_data=pr_data,
                workflow_runs=wf_runs,
                expected_head_sha=args.expected_head_sha,
            )
            state = report["checks_summary"]["state"]
            code = exit_code_for_state(state, args.allow_empty_checks, args.fail_fast)

            should_wait = (
                args.watch
                and not args.input_json
                and state in ("pending", "failing_in_progress")
                and not (args.fail_fast and state == "failing_in_progress")
            )
            if not should_wait or time.monotonic() >= deadline:
                if args.json:
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                else:
                    print(format_human(report))
                return code

            remaining = deadline - time.monotonic()
            time.sleep(min(interval, max(1.0, remaining)))
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
