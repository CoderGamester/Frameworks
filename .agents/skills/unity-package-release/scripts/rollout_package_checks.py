#!/usr/bin/env python3
"""Propose full-SHA updates to the installed package-check workflows."""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlencode

import release


RELEASE_SKILL = ".agents/skills/unity-package-release"
TEMPLATE_PATH = f"{RELEASE_SKILL}/workflows/release-preflight.yml"
WORKFLOW_PATH = ".github/workflows/release-preflight.yml"
TOOLING_PATHS = (
    ".github/actions/package-check/action.yml",
    "Tools/check-package-pr.sh",
    "Tools/check-unused-assignments.py",
    "Tools/package_readme.py",
    "Tools/rcr-anchor-check.py",
    "Tools/style-audit.py",
    "Tools/verify-changed-text.py",
    "Tools/verify-mobile-permissions.py",
    "Tools/verify-package-boundaries.py",
    "Tools/UnusedAssignments/Program.cs",
    "Tools/UnusedAssignments/UnusedAssignments.csproj",
    "Tools/UnusedAssignments/global.json",
    f"{RELEASE_SKILL}/scripts/changelog.py",
    f"{RELEASE_SKILL}/scripts/release.py",
    f"{RELEASE_SKILL}/scripts/test_release_dates.py",
)
PACKAGES = {
    "gamedata": "CoderGamester/Unity-GameData",
    "mobileservices": "CoderGamester/Unity-MobileServices",
    "services": "CoderGamester/Unity-Services",
    "spreadsheetimporter": "CoderGamester/Unity-Spreadsheet-Importer",
    "statechart": "CoderGamester/Statechart-HFSM",
    "uiservice": "CoderGamester/Unity-UiService",
}
PILOT = "gamedata"
PILOT_JOBS = ("preflight", "Package guardrails")
PLACEHOLDER = b"__FRAMEWORKS_TOOLING_REF__"
PIN_LINE = re.compile(release.TOOLING_REF_LINE.pattern.encode("ascii"), re.MULTILINE)
SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class PinUpdate:
    package: str
    base: str
    before: bytes
    after: bytes


def resolve_commit(root: Path, revision: str) -> str:
    return release.git(root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")


def tooling_changed(root: Path, before: str, after: str) -> bool:
    old = resolve_commit(root, before)
    new = resolve_commit(root, after)
    return bool(release.git(root, "diff", "--name-only", "--no-renames", old, new, "--", *TOOLING_PATHS))


def latest_tooling_commit(root: Path, revision: str = "HEAD") -> str:
    commit = resolve_commit(root, revision)
    latest = release.git(root, "log", "-1", "--first-parent", "--format=%H", commit, "--", *TOOLING_PATHS)
    return require_sha(latest, f"latest package-check input change at {revision}")


def require_sha(value, context: str) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise release.Fail(f"Expected a full commit SHA for {context}")
    return value


def pinned_workflow(workflow: bytes, template: bytes, tooling_ref: str) -> tuple[str, bytes]:
    require_sha(tooling_ref, "package-check tooling")
    matches = list(PIN_LINE.finditer(workflow))
    if (template.count(PLACEHOLDER) != 1 or len(matches) != 1
            or template.replace(PLACEHOLDER, matches[0][1]) != workflow):
        raise release.Fail("Installed release-preflight.yml differs from the shared template beyond its full SHA")
    return matches[0][1].decode("ascii"), template.replace(PLACEHOLDER, tooling_ref.encode("ascii"))


def github_json(endpoint: str):
    try:
        return json.loads(release.gh(["api", endpoint]))
    except ValueError as exc:
        raise release.Fail(f"Invalid GitHub response for {endpoint}") from exc


def develop_tip(repo: str) -> str:
    response = github_json(f"repos/{repo}/git/ref/heads/{release.WORK_BRANCH}")
    return require_sha(response["object"]["sha"], f"{repo} {release.WORK_BRANCH}")


def workflow_at(repo: str, revision: str) -> bytes:
    require_sha(revision, repo)
    entry = github_json(f"repos/{repo}/contents/{WORKFLOW_PATH}?ref={revision}")
    if entry["type"] != "file" or entry["encoding"] != "base64":
        raise release.Fail(f"Expected a regular workflow file at {repo}@{revision}")
    try:
        return base64.b64decode(entry["content"].replace("\n", ""), validate=True)
    except ValueError as exc:
        raise release.Fail(f"Invalid workflow contents at {repo}@{revision}") from exc


def existing_proposal(repo: str, branch: str, expected: bytes) -> dict | None:
    query = urlencode({"state": "all", "head": f"{release.GH_ACCOUNT}:{branch}", "per_page": 100})
    prs = github_json(f"repos/{repo}/pulls?{query}")
    if prs == []:
        return None
    if not isinstance(prs, list) or len(prs) != 1:
        raise release.Fail(f"Expected a single proposal for {repo}:{branch}")
    pr = prs[0]
    head, base = pr["head"], pr["base"]
    revision = require_sha(head["sha"], f"{repo}:{branch} PR head")
    number = pr["number"]
    if (head["ref"] != branch or (head.get("repo") or {}).get("full_name") != repo
            or base["ref"] != release.WORK_BRANCH or (base.get("repo") or {}).get("full_name") != repo
            or (pr["state"] != "open" and not (pr["state"] == "closed" and pr.get("merged_at")))
            or type(number) is not int or number < 1):
        raise release.Fail(f"Existing PR for {repo}:{branch} is not a same-repository open or merged proposal to {release.WORK_BRANCH}")
    files = github_json(f"repos/{repo}/pulls/{number}/files?per_page=2")
    if (not isinstance(files, list) or len(files) != 1 or files[0].get("filename") != WORKFLOW_PATH
            or files[0].get("status") != "modified" or workflow_at(repo, revision) != expected):
        raise release.Fail(f"PR {repo}#{number} does not match the exact workflow update for {branch}")
    return pr


def latest_pilot_run(runs: dict, head: str) -> dict | None:
    matching = [run for run in runs.get("workflow_runs", [])
                if run.get("head_sha") == head and run.get("event") == "pull_request"]
    if not matching or any(type(run.get(field)) is not int or run[field] < 1
                           for run in matching for field in ("id", "run_number", "run_attempt")):
        return None
    return max(matching, key=lambda run: (run["run_number"], run["run_attempt"]))


def pilot_checks_passed(runs: dict, head: str, jobs_at) -> bool:
    run = latest_pilot_run(runs, head)
    if not run or run.get("status") != "completed" or run.get("conclusion") != "success":
        return False
    jobs = jobs_at(run["id"], run["run_attempt"]).get("jobs", [])
    for name in PILOT_JOBS:
        matching = [job for job in jobs if job.get("name") == name]
        if len(matching) != 1 or matching[0].get("conclusion") != "success":
            return False
    return True


def wait_for_pilot(branch: str, expected: bytes, wait_seconds: int) -> None:
    repo = PACKAGES[PILOT]
    pr = existing_proposal(repo, branch, expected)
    if pr is None:
        raise release.Fail(f"GameData has no matching pilot for {branch}")
    head = pr["head"]["sha"]
    query = urlencode({"branch": branch, "event": "pull_request", "head_sha": head, "per_page": 100})
    deadline = time.monotonic() + wait_seconds
    while True:
        runs = github_json(f"repos/{repo}/actions/workflows/release-preflight.yml/runs?{query}")
        runs["workflow_runs"] = [run for run in runs["workflow_runs"]
                                 if run.get("head_branch") == branch and run.get("path") == WORKFLOW_PATH
                                 and (run.get("head_repository") or {}).get("full_name") == repo]
        run = latest_pilot_run(runs, head)
        if run and run.get("status") == "completed":
            linked_prs = run.get("pull_requests") or []
            linked = any(link.get("number") == pr["number"] and link.get("base", {}).get("ref") == release.WORK_BRANCH
                         for link in linked_prs)
            if not linked and (linked_prs or pr["state"] != "closed"):
                raise release.Fail(f"Latest run {run['id']} is not associated with GameData PR #{pr['number']}")
            if not pilot_checks_passed(runs, head, lambda run_id, attempt: release.preflight_job_results(repo, run_id, attempt)):
                raise release.Fail(f"GameData #{pr['number']} has no passing pair of jobs at {head} on its latest attempt")
            current = existing_proposal(repo, branch, expected)
            if current is None or current["head"]["sha"] != head or current["number"] != pr["number"]:
                raise release.Fail("GameData pilot head changed during verification")
            print(f"GameData #{pr['number']} passed both jobs at {head} (run {run['id']}, attempt {run['run_attempt']})")
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise release.Fail(f"GameData #{pr['number']} checks are pending at {head}; rerun to continue")
        time.sleep(min(15, remaining))


def publish_update(root: Path, update: PinUpdate, branch: str, tooling_ref: str) -> None:
    repo = PACKAGES[update.package]
    if latest_tooling_commit(root, release.fetch_develop(root)) != tooling_ref:
        raise release.Fail("Frameworks develop has a newer package-check input change; rerun from develop")
    path = root / "Packages" / f"com.gamelovers.{update.package}"
    if Path(release.git(path, "rev-parse", "--show-toplevel")).resolve() != path.resolve():
        raise release.Fail(f"Initialize the recorded submodule for {repo} before applying an update")
    release.check_origin(path, repo)
    if release.fetch_develop(path) != update.base:
        raise release.Fail(f"{repo} develop changed during planning; rerun to revalidate its workflow")
    entry = release.git(path, "ls-tree", update.base, "--", WORKFLOW_PATH).split()
    if (entry[:2] != ["100644", "blob"]
            or release.git_bytes(path, "show", f"{update.base}:{WORKFLOW_PATH}") != update.before):
        raise release.Fail(f"{repo} develop does not contain the exact regular workflow being updated")
    with tempfile.TemporaryDirectory() as scratch:
        workflow = Path(scratch) / "release-preflight.yml"
        workflow.write_bytes(update.after)
        blob = release.git(path, "hash-object", "-w", str(workflow))
    url = release.propose_change(path, repo, update.base, branch, "Update package checks",
                                 {WORKFLOW_PATH: ("100644", blob)})
    print(f"{repo}: {url}")


def reuse_or_publish(root: Path, update: PinUpdate, branch: str, tooling_ref: str) -> None:
    repo = PACKAGES[update.package]
    pr = existing_proposal(repo, branch, update.after)
    if pr is None:
        publish_update(root, update, branch, tooling_ref)
    elif pr["state"] == "open":
        print(f"{repo}: reusing PR #{pr['number']}")
    else:
        raise release.Fail(f"{repo}: PR #{pr['number']} already merged, but develop still needs a pin update")


def rollout(root: Path, *, apply: bool, pilot_only: bool, wait_seconds: int) -> None:
    tooling_ref = latest_tooling_commit(root)
    template = release.git_bytes(root, "show", f"HEAD:{TEMPLATE_PATH}")
    updates = {}
    for package, repo in PACKAGES.items():
        base = develop_tip(repo)
        before = workflow_at(repo, base)
        try:
            installed, after = pinned_workflow(before, template, tooling_ref)
        except release.Fail as exc:
            raise release.Fail(f"{repo}: {exc}") from exc
        update = PinUpdate(package, base, before, after)
        if package == PILOT:
            pilot = update
            pilot_pin = installed
        if not tooling_changed(root, installed, tooling_ref):
            continue
        if release.git(root, "merge-base", installed, tooling_ref) != installed:
            raise release.Fail(f"{repo}: tooling pin {installed} is not an ancestor of {tooling_ref}")
        updates[package] = update

    if not updates:
        print(f"Package checks are up to date at {tooling_ref}")
        return
    branch = f"release/preflight-{tooling_ref[:12]}"
    if PILOT not in updates:
        proposal = existing_proposal(PACKAGES[PILOT], branch, pilot.after)
        if proposal is not None:
            print(f"GameData: reusing PR #{proposal['number']} for {branch}")
        else:
            missing_pilot = f"GameData has no matching pilot for {branch}."
            if pilot.before == pilot.after:
                raise release.Fail(f"{missing_pilot} Its workflow already pins {tooling_ref}.")
            if release.git(root, "merge-base", pilot_pin, tooling_ref) != pilot_pin:
                raise release.Fail(f"{missing_pilot} GameData pin {pilot_pin} is not an ancestor of {tooling_ref}.")
            updates = {PILOT: pilot, **updates}
    print(f"Package-check candidate {tooling_ref}: {', '.join(updates)}")
    if not apply:
        print("Read-only plan. Follower proposals require both checks on the GameData pilot.")
        return
    release.check_origin(root, release.HOST_REPO)
    if PILOT in updates:
        reuse_or_publish(root, updates[PILOT], branch, tooling_ref)
    if pilot_only:
        print("GameData pilot only. Follower proposals are disabled for this run.")
        return
    wait_for_pilot(branch, pilot.after, wait_seconds)
    for package, update in updates.items():
        if package != PILOT:
            reuse_or_publish(root, update, branch, tooling_ref)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Propose updates instead of printing the read-only plan")
    parser.add_argument("--pilot-only", action="store_true", help="Propose only the GameData pilot")
    parser.add_argument("--wait-seconds", type=int, default=600, help="Maximum time to wait for both pilot checks")
    args = parser.parse_args(argv)
    if args.pilot_only and not args.apply:
        parser.error("--pilot-only requires --apply")
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")
    root = release.host_root()
    try:
        rollout(root, apply=args.apply, pilot_only=args.pilot_only, wait_seconds=args.wait_seconds)
    except (release.Fail, KeyError, TypeError) as exc:
        print(f"FATAL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
