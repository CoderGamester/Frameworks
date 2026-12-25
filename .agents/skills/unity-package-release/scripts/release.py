#!/usr/bin/env python3
"""Release driver for the GameLovers UPM packages.

Derive each phase from Git and GitHub. Release PRs require a maintainer merge.

    release.py workspace                    compare local edits, pins and cached upstreams
    release.py status <pkg> [--json]        derive the facts and resolve the phase
    release.py prepare <pkg> <version> [YYYY-MM-DD] [--body-file FILE]
    release.py notes-status <pkg>           compare open PR body with pending notes
    release.py sync-pr-body <pkg>           update and verify an existing PR body
    release.py preflight <pkg>              gates G0-G16, no mutation
    release.py pack <pkg> [--tier N]        produce and verify the tarball
    release.py verify-tarball <tgz> <id> <version> [--tier N] [--head-sha SHA]
    release.py open-pr <pkg>                open the release PR
    release.py tag <pkg>                    tag the merge commit (post-merge only)
    release.py publish <pkg>                draft -> verify digest -> publish
    release.py complete <pkg> [--wait-for-merge APPROVED_SHA] [--tier N]
    release.py bump-host <pkg>...           propose the verified pins in one host PR
    release.py audit [<pkg>...] [--limit N] read-only attestation/identity audit

`<pkg>` is a folder name under Packages/, with or without the `com.gamelovers.`
prefix (`services` and `com.gamelovers.services` both work).

Every `gh` invocation runs with GH_TOKEN for the CoderGamester account, and the
identity assertion re-runs in that same environment immediately before each
write -- the machine's active gh account is a different one, and a single
forgotten token silently misattributes a release.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

if __name__ == "__main__" and sys.argv[1:2] == ["workspace"]:
    sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import changelog  # noqa: E402

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

GH_ACCOUNT = "CoderGamester"
HOST_REPO = "CoderGamester/Frameworks"
GIT_NAME = "CoderGamester"
GIT_EMAIL = "game.gamester@gmail.com"

# G26 requires public package attestations to use the configured Unity organization.
UNITY_ORG_ID = "129325"
FORBIDDEN_ORG_SUBSTRINGS = ("supercell",)

WORK_BRANCH = "develop"
RELEASE_BRANCH = "master"

# Cache, not scratch: the pack dir must survive across sessions so the post-merge
# phase can resume without repacking from a different working tree.
CACHE = pathlib.Path.home() / "Library/Caches/GameLovers/upm-release"
PACK_ROOT = CACHE / "pack"
RUN_ROOT = CACHE / "run"
PACKER_PROJECT = pathlib.Path.home() / "Library/Caches/GameLovers/UpmPacker"

UNITY_HUB = pathlib.Path("/Applications/Unity/Hub/Editor")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


class Fail(Exception):
    """A gate refused. The message is the user-facing explanation."""


# A git-lfs pointer is a tiny text stub. A checkout done without `git lfs pull`
# leaves these on disk and the packer copies them verbatim, so a consumer gets a
# 129-byte "audio file". Shared by G28 (tarball) and preflight-pr (working tree)
# so the two can never drift apart.
LFS_POINTER_MAGIC = b"version https://git-lfs"
LFS_POINTER_MAX_BYTES = 200


def is_lfs_pointer(head: bytes) -> bool:
    return head.startswith(LFS_POINTER_MAGIC)


def lfs_pointers_in_tree(root: pathlib.Path) -> list[str]:
    """Unresolved lfs stubs under `root`, as paths relative to it."""
    found = []
    for path in root.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        try:
            if path.stat().st_size > LFS_POINTER_MAX_BYTES:
                continue
            with path.open("rb") as fh:
                if is_lfs_pointer(fh.read(len(LFS_POINTER_MAGIC))):
                    found.append(str(path.relative_to(root)))
        except OSError:
            continue
    return sorted(found)


# --------------------------------------------------------------------------- #
# Process helpers
# --------------------------------------------------------------------------- #


def run(
    args: list[str],
    cwd: str | pathlib.Path | None = None,
    check: bool = True,
    env: dict | None = None,
) -> str:
    proc = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        env=env,
    )
    if check and proc.returncode != 0:
        raise Fail(
            f"command failed ({proc.returncode}): {' '.join(args)}\n"
            f"  stdout: {proc.stdout.strip()}\n  stderr: {proc.stderr.strip()}"
        )
    return proc.stdout.strip()


_TOKEN: str | None = None


def gh_env() -> dict:
    """Environment carrying the CoderGamester token for every gh call."""
    global _TOKEN
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GH_TOKEN"):
        return dict(os.environ)
    if _TOKEN is None:
        proc = subprocess.run(
            ["gh", "auth", "token", "--user", GH_ACCOUNT],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise Fail(
                f"G0: no gh token for '{GH_ACCOUNT}'. Run `gh auth login` for that "
                f"account (the active account is a different one)."
            )
        _TOKEN = proc.stdout.strip()
    env = dict(os.environ)
    env["GH_TOKEN"] = _TOKEN
    env.pop("GITHUB_TOKEN", None)
    return env


def gh(args: list[str], check: bool = True) -> str:
    return run(["gh", *args], check=check, env=gh_env())


def assert_identity() -> None:
    """G0. Re-run immediately before every write, in the same env as the write."""
    proc = subprocess.run(
        ["gh", "api", "user", "-q", ".login"],
        capture_output=True,
        text=True,
        env=gh_env(),
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "no diagnostic"
        raise Fail(
            "G0: GitHub identity probe failed before token ownership could be checked. "
            "If this ran in a restricted sandbox, retry with network permission before "
            f"reauthenticating. gh reported: {detail}"
        )
    login = proc.stdout.strip()
    if login != GH_ACCOUNT:
        raise Fail(
            f"G0: releases must be authored by '{GH_ACCOUNT}' but the token resolves "
            f"to '{login or '<none>'}'. Refusing to write."
        )


def git(pkg_path: pathlib.Path, *args: str, check: bool = True) -> str:
    return run(["git", "-C", str(pkg_path), *args], check=check)


def git_bytes(pkg_path: pathlib.Path, *args: str) -> bytes:
    """Run git without universal-newline conversion when byte identity matters."""
    command = ["git", "-C", str(pkg_path), *args]
    proc = subprocess.run(command, capture_output=True)
    if proc.returncode != 0:
        raise Fail(
            f"command failed ({proc.returncode}): {' '.join(command)}\n"
            f"  stderr: {proc.stderr.decode(errors='replace').strip()}"
        )
    return proc.stdout


def notes_match(actual: str, expected: str) -> bool:
    """Compare notes exactly after GitHub's newline transport normalization."""
    def canonical(value: str) -> str:
        return value.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")

    return canonical(actual) == canonical(expected)


def replace_manifest_version_bytes(raw: bytes, version: str) -> bytes:
    """Replace exactly the top-level-looking version field without reformatting JSON."""
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    text = raw[len(bom):].decode("utf-8")
    pattern = re.compile(r'(^\s*"version"\s*:\s*")([^"]+)(")', re.MULTILINE)
    replaced, count = pattern.subn(lambda match: f"{match.group(1)}{version}{match.group(3)}", text)
    if count != 1:
        raise Fail(f"package.json must contain exactly one version field; found {count}")
    return bom + replaced.encode("utf-8")


def status_delta(before: str, after: str) -> tuple[list[str], list[str]]:
    """Exact porcelain lines removed from and added to a working-tree snapshot."""
    before_lines = set(before.splitlines())
    after_lines = set(after.splitlines())
    return sorted(before_lines - after_lines), sorted(after_lines - before_lines)


def assert_exact_paths(actual: list[str], expected: list[str], label: str) -> None:
    got = sorted(actual)
    want = sorted(expected)
    if got != want:
        raise Fail(f"{label}: path set is {got}, expected exactly {want}")


def porcelain_path(line: str) -> str:
    # run() strips the whole stdout string, so the first porcelain line can lose
    # its leading status-space (` M file` -> `M file`) while later lines retain it.
    if len(line) > 2 and line[2] == " ":
        path = line[3:]
    elif len(line) > 1 and line[1] == " ":
        path = line[2:]
    else:
        path = line
    return path.rsplit(" -> ", 1)[-1].strip('"')


def assert_pack_side_effects(
    pkg: "Package",
    before_pkg: str,
    after_pkg: str,
    before_host: str,
    after_host: str,
    isolated: bool,
) -> None:
    """G25 with attributable diagnostics and isolated-worktree concurrency tolerance."""
    pkg_removed, pkg_added = status_delta(before_pkg, after_pkg)
    host_removed, host_added = status_delta(before_host, after_host)

    if isolated:
        prefix = "Packages/com.gamelovers."
        target = f"Packages/{pkg.folder}"
        unrelated = [
            line for line in [*host_removed, *host_added]
            if porcelain_path(line).startswith(prefix)
            and not (
                porcelain_path(line) == target
                or porcelain_path(line).startswith(f"{target}/")
            )
        ]
        if unrelated:
            warn(
                "G25 observed concurrent changes in other package paths; ignored for "
                f"isolated --ref packing: {unrelated}"
            )
            host_removed = [line for line in host_removed if line not in unrelated]
            host_added = [line for line in host_added if line not in unrelated]

    if pkg_removed or pkg_added or host_removed or host_added:
        def lines(label: str, values: list[str]) -> str:
            return f"  {label}:\n" + ("\n".join(f"    {value}" for value in values) if values else "    <none>")

        raise Fail(
            "G25: packing changed a working tree. Exact status delta:\n"
            + "\n".join((
                lines("package before-only", pkg_removed),
                lines("package after-only", pkg_added),
                lines("host before-only", host_removed),
                lines("host after-only", host_added),
            ))
        )


# --------------------------------------------------------------------------- #
# Package resolution
# --------------------------------------------------------------------------- #


def host_root() -> pathlib.Path:
    if override := os.environ.get("FRAMEWORKS_ROOT"):
        return pathlib.Path(override).resolve()
    # scripts/ -> unity-package-release/ -> skills/ -> .claude/ -> repo root
    return pathlib.Path(__file__).resolve().parents[4]


class Package:
    def __init__(self, name: str):
        root = host_root()
        folder = name if name.startswith("com.gamelovers.") else f"com.gamelovers.{name}"
        if folder.removeprefix("com.gamelovers.") not in ALL_PACKAGES:
            raise Fail(f"Unknown package: {name}")
        path = root / "Packages" / folder
        if not (path / "package.json").is_file():
            raise Fail(f"no package.json at {path} -- '{name}' is not a package folder")

        self.host = root
        self.folder = folder
        self.path = path
        manifest = json.loads((path / "package.json").read_text(encoding="utf-8-sig"))
        self.id: str = manifest["name"]
        self.version: str = manifest["version"]
        self.source_path = path
        self._repo: str | None = None

    @property
    def changelog(self) -> pathlib.Path:
        return self.path / "CHANGELOG.md"

    @property
    def origin_slug(self) -> str:
        url = git(self.path, "remote", "get-url", "origin")
        return re.sub(r"\.git$", "", re.sub(r".*github\.com[/:]", "", url))

    @property
    def repo(self) -> str:
        """Canonical owner/name. Resolves past GitHub's rename redirect.

        `.gitmodules` is stale for two packages (services -> Unity-Services,
        uiservice -> Unity-UiService), and Unity's packer bakes origin's URL into
        the artifact, so this must never be derived from the folder name.
        """
        if self._repo is None:
            self._repo = gh(["api", f"repos/{self.origin_slug}", "-q", ".full_name"])
        return self._repo

    # Directory the packer reads. Normally the submodule itself; `pack --ref`
    # repoints it at a detached worktree so a post-merge repack can reproduce the
    # exact commit that was merged, even after develop has moved on.
    source_path: pathlib.Path

    @property
    def pack_dir(self) -> pathlib.Path:
        return PACK_ROOT / self.id / self.version

    @property
    def tarball(self) -> pathlib.Path:
        return self.pack_dir / f"{self.id}-{self.version}.tgz"

    def remote_tags(self) -> list[str]:
        # --refs is essential: every tag is annotated, so without it each appears
        # twice (X.Y.Z and the peeled X.Y.Z^{}).
        out = git(self.path, "ls-remote", "--tags", "--refs", "origin")
        return [
            line.split("refs/tags/", 1)[1]
            for line in out.splitlines()
            if "refs/tags/" in line
        ]


# --------------------------------------------------------------------------- #
# Fact gathering and phase resolution
# --------------------------------------------------------------------------- #


def fetch(pkg: Package) -> None:
    git(pkg.path, "fetch", "origin", "--tags", "--quiet")


def remote_version(pkg: Package, ref: str) -> str | None:
    raw = git(pkg.path, "show", f"{ref}:package.json", check=False)
    if not raw:
        return None
    try:
        return json.loads(raw).get("version")
    except json.JSONDecodeError:
        return None


def tag_matches_release(path: pathlib.Path, tag_sha: str, merge: str, source: str) -> bool:
    tagged_commit = git(path, "rev-parse", "--verify", "--end-of-options",
                        f"{tag_sha}^{{commit}}", check=False)
    if tagged_commit != merge:
        return False
    trees = git(path, "rev-parse", f"{merge}^{{tree}}", f"{source}^{{tree}}", check=False).splitlines()
    return len(trees) == 2 and trees[0] == trees[1]


def facts(pkg: Package) -> dict:
    check_origin(pkg.path, pkg.repo)
    fetch(pkg)
    if os.environ.get("RELEASE_APPROVED_HEAD"):
        expected = os.environ["RELEASE_APPROVED_HEAD"]
        if git(pkg.path, "rev-parse", f"origin/{RELEASE_BRANCH}^2") != expected:
            raise Fail("Release source has changed since approval")
    tags = pkg.remote_tags()
    master_version = remote_version(pkg, f"origin/{RELEASE_BRANCH}")

    tag_line = git(pkg.path, "ls-remote", "--tags", "--refs", "origin", f"refs/tags/{pkg.version}")
    tag_sha = tag_line.split()[0] if tag_line else None

    prs = json.loads(
        gh(
            [
                "pr", "list", "--repo", pkg.repo, "--state", "all",
                "--head", WORK_BRANCH, "--base", RELEASE_BRANCH, "--limit", "30",
                "--json", "number,state,mergedAt,mergeCommit,headRefOid,isCrossRepository,url,title,body",
            ]
        )
        or "[]"
    )

    rel_raw = gh(
        ["release", "view", pkg.version, "--repo", pkg.repo,
         "--json", "isDraft,tagName,name,body,assets,publishedAt"],
        check=False,
    )
    release = json.loads(rel_raw) if rel_raw.startswith("{") else None

    develop_tip = git(pkg.path, "rev-parse", f"origin/{WORK_BRANCH}")
    master_tip = git(pkg.path, "rev-parse", f"origin/{RELEASE_BRANCH}")
    master_parents = git(pkg.path, "rev-list", "--parents", "-n1", master_tip).split()
    release_source = (
        master_parents[2]
        if master_version == pkg.version and len(master_parents) == 3
        else None
    )
    pointer = host_pointer(pkg.host, pkg.folder)

    open_pr = next((p for p in prs if p["state"] == "OPEN"), None)
    merged_prs = [p for p in prs if p.get("mergedAt")]
    expected_notes = changelog.section_for(
        pkg.changelog, pkg.version, require_newest=True
    )["body"]

    return {
        "package": pkg.folder,
        "id": pkg.id,
        "version": pkg.version,
        "repo": pkg.repo,
        "origin_slug": pkg.origin_slug,
        "master_version": master_version,
        "tag_sha": tag_sha,
        "tags": tags,
        "open_pr": open_pr,
        "pr_notes_current": (
            notes_match(open_pr.get("body") or "", expected_notes) if open_pr else None
        ),
        "merged_prs": merged_prs,
        "closed_unmerged": [p for p in prs if p["state"] == "CLOSED" and not p.get("mergedAt")],
        "release": release,
        "dirty": git(pkg.path, "status", "--porcelain"),
        "branch": git(pkg.path, "rev-parse", "--abbrev-ref", "HEAD"),
        "local_develop": git(pkg.path, "rev-parse", WORK_BRANCH, check=False),
        "develop_tip": develop_tip,
        "release_source": release_source,
        "pointer": pointer,
        "pointer_current": bool(
            release_source and tag_sha
            and tag_matches_release(pkg.path, tag_sha, master_tip, release_source)
            and host_pin_current(pkg.path, release_source, pointer)
        ),
        "tarball_present": pkg.tarball.is_file(),
    }


def release_is_good(pkg: Package, f: dict) -> tuple[bool, str]:
    """Is the published release complete and correct? (G35 shape, digest excluded)"""
    rel = f["release"]
    if not rel:
        return False, "no release"
    if rel.get("isDraft"):
        return False, "release is a draft"
    assets = rel.get("assets") or []
    want = f"{pkg.id}-{pkg.version}.tgz"
    names = [a["name"] for a in assets]
    if names != [want]:
        return False, f"assets are {names}, expected exactly ['{want}']"
    if assets[0].get("state") != "uploaded":
        return False, f"asset state is {assets[0].get('state')!r}"
    return True, "ok"


def resolve_phase(pkg: Package, f: dict) -> tuple[str, str]:
    """First match wins, top to bottom. See SKILL.md for the full table."""
    good, why = release_is_good(pkg, f)

    if good and f["pointer_current"]:
        return "P7_DONE", f"release {pkg.version} published and host pointer current"
    if good:
        return "P6_HOST_BUMP", "release verified; host submodule pointer is stale"
    if f["release"] and f["release"].get("isDraft"):
        return "P4b_PUBLISH_DRAFT", "draft release exists -- verify assets then publish"
    if f["release"]:
        return "P5_FIX_ASSET", f"release exists but {why}"
    if f["tag_sha"]:
        return "P4_RELEASE", f"tag {pkg.version} exists at {f['tag_sha'][:9]}, no release yet"
    if f["master_version"] == pkg.version:
        return "P3_TAG", f"{RELEASE_BRANCH} already carries {pkg.version}; tag the merge commit"
    if f["open_pr"]:
        return "P2_AWAIT_MERGE", f"PR #{f['open_pr']['number']} open: {f['open_pr']['url']}"
    if f["closed_unmerged"]:
        nums = ", ".join(f"#{p['number']}" for p in f["closed_unmerged"])
        return "P2x_PR_CLOSED", f"PR {nums} closed without merging -- needs a human decision"

    master_v = f["master_version"]
    if master_v and changelog.semver(master_v) and changelog.semver(pkg.version):
        if changelog.semver(pkg.version) <= changelog.semver(master_v):
            return "P0_NOT_READY", (
                f"package.json is {pkg.version} but {RELEASE_BRANCH} already has {master_v}; "
                f"bump the version and add a CHANGELOG section first"
            )
    return "P1_PACK_PR", f"ready to pack and open a release PR for {pkg.version}"


# --------------------------------------------------------------------------- #
# Locking (macOS has no flock(1); mkdir is atomic)
# --------------------------------------------------------------------------- #


class Lock:
    def __init__(self, name: str):
        self.dir = RUN_ROOT / "locks" / name
        self.held = False

    def __enter__(self):
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.dir.mkdir()
        except FileExistsError:
            pid_file = self.dir / "pid"
            owner = pid_file.read_text().strip() if pid_file.is_file() else "?"
            if owner.isdigit() and _alive(int(owner)):
                raise Fail(
                    f"another release run (pid {owner}) holds the lock for "
                    f"{self.dir.name}. Wait for it, or remove {self.dir} if stale."
                )
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir.mkdir()
        (self.dir / "pid").write_text(str(os.getpid()))
        self.held = True
        return self

    def __exit__(self, *exc):
        if self.held:
            shutil.rmtree(self.dir, ignore_errors=True)
        return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, ValueError):
        return False
    except PermissionError:
        return True
    return True


# Progress goes to stderr so stdout carries only real output (JSON, URLs, tables).
# That keeps `verify-tarball` and `status --json` machine-parseable for the
# orchestrator even when a gate emits a warning.
def ok(msg: str) -> None:
    print(f"  ok   {msg}", file=sys.stderr)


def note(msg: str) -> None:
    print(f"  ..   {msg}", file=sys.stderr)


def warn(msg: str) -> None:
    print(f"  WARN {msg}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# Preflight gates G0-G16
# --------------------------------------------------------------------------- #


def preflight(pkg: Package, f: dict, run_tests: bool = False) -> None:
    v = pkg.version

    assert_identity()
    ok(f"G0  gh identity is {GH_ACCOUNT}")

    if pkg.repo != pkg.origin_slug:
        raise Fail(
            f"G1: origin points at '{pkg.origin_slug}' but GitHub's canonical name is "
            f"'{pkg.repo}'. Fix the submodule remote and .gitmodules before releasing -- "
            f"Unity bakes origin's URL into the tarball's package.json."
        )
    ok(f"G1  origin is canonical: {pkg.repo}")

    if f["branch"] != WORK_BRANCH:
        raise Fail(f"G2: expected branch '{WORK_BRANCH}', on '{f['branch']}'.")
    ok(f"G2  on {WORK_BRANCH}")

    if f["dirty"]:
        n = len(f["dirty"].splitlines())
        raise Fail(
            f"G3: {n} uncommitted change(s) in {pkg.folder}. The tarball is built from "
            f"the working tree; commit or stash first.\n{f['dirty']}"
        )
    ok("G3  working tree clean")

    if f["local_develop"] != f["develop_tip"]:
        raise Fail(
            f"G4: local {WORK_BRANCH} {f['local_develop'][:9]} != "
            f"origin/{WORK_BRANCH} {f['develop_tip'][:9]}. Push or pull first."
        )
    ok(f"G4  {WORK_BRANCH} in sync with origin")

    unique = git(
        pkg.path, "rev-list", "--count", "--no-merges",
        f"origin/{WORK_BRANCH}..origin/{RELEASE_BRANCH}",
    )
    if unique != "0":
        raise Fail(
            f"G5: {RELEASE_BRANCH} has {unique} non-merge commit(s) absent from "
            f"{WORK_BRANCH}; merging would produce a tree that differs from what was packed."
        )
    ok(f"G5  {RELEASE_BRANCH} has no unique content")

    ahead = git(pkg.path, "rev-list", "--count", f"origin/{RELEASE_BRANCH}..origin/{WORK_BRANCH}")
    if ahead == "0":
        raise Fail(f"G6: {WORK_BRANCH} has nothing to release.")
    ok(f"G6  {WORK_BRANCH} is {ahead} commit(s) ahead")

    if not SEMVER_RE.match(v):
        raise Fail(
            f"G7: version '{v}' is not bare X.Y.Z. Every one of the 127 historical tags "
            f"is bare SemVer -- no v-prefix, no prerelease suffix."
        )
    ok(f"G7  version {v} is bare SemVer")

    try:
        section = changelog.validate_pending(
            pkg.changelog,
            v,
            baseline_bytes=git_bytes(
                pkg.path, "show", f"origin/{RELEASE_BRANCH}:CHANGELOG.md"
            ),
        )
    except changelog.ChangelogError as exc:
        raise Fail(f"G8-G10: {exc}") from exc
    ok(f"G8  package.json {v} == CHANGELOG heading at line {section['line']}")
    ok("G9  pending CHANGELOG is canonical; published history is byte-identical")
    ok(f"G10 CHANGELOG date {section['date']} is valid in UTC")

    master_v = f["master_version"]
    if master_v and changelog.semver(master_v) and changelog.semver(v) <= changelog.semver(master_v):
        raise Fail(f"G11: version {v} is not greater than {RELEASE_BRANCH}'s {master_v}.")
    ok(f"G11 {v} advances past {RELEASE_BRANCH}'s {master_v}")

    if f["tag_sha"]:
        raise Fail(
            f"G12: tag {v} already exists on origin ({f['tag_sha'][:9]}). Bump the "
            f"version, or resume the post-merge phase with `status`."
        )
    ok(f"G12 tag {v} is free on origin")

    if f["release"]:
        raise Fail(f"G13: release {v} already exists.")
    ok(f"G13 release {v} does not exist")

    if f["open_pr"]:
        raise Fail(
            f"G14: PR #{f['open_pr']['number']} is already open "
            f"{WORK_BRANCH}->{RELEASE_BRANCH}: {f['open_pr']['url']}"
        )
    ok("G14 no competing open PR")

    changed = git(
        pkg.path, "diff", "--name-only",
        f"origin/{RELEASE_BRANCH}", f"origin/{WORK_BRANCH}",
    ).splitlines()
    missing = [n for n in ("package.json", "CHANGELOG.md") if n not in changed]
    if missing:
        raise Fail(
            f"G15: the {WORK_BRANCH}..{RELEASE_BRANCH} diff does not touch {missing} -- "
            f"this does not look like a release commit."
        )
    ok("G15 diff touches package.json and CHANGELOG.md")

    if run_tests:
        note("G16 EditMode tests: not run automatically (opt-in, see SKILL.md)")


# --------------------------------------------------------------------------- #
# Packing: tier 1 upm CLI (attested) / tier 2 Unity editor / tier 3 npm
# --------------------------------------------------------------------------- #


def unity_editor() -> pathlib.Path | None:
    version_file = host_root() / "ProjectSettings/ProjectVersion.txt"
    wanted = None
    if version_file.is_file():
        m = re.search(r"m_EditorVersion:\s*(\S+)", version_file.read_text())
        wanted = m.group(1) if m else None

    candidates = []
    if wanted and (UNITY_HUB / wanted).is_dir():
        candidates.append(wanted)
    if UNITY_HUB.is_dir():
        candidates += sorted((d.name for d in UNITY_HUB.iterdir() if d.is_dir()), reverse=True)

    for name in candidates:
        exe = UNITY_HUB / name / "Unity.app/Contents/MacOS/Unity"
        if exe.is_file():
            return exe
    return None


def upm_cli() -> pathlib.Path | None:
    """Locate a `upm` CLI for tier-1 attested packing.

    Prefer the STANDALONE distribution (`~/.upm/bin/upm`, or anything on PATH):
    it ships independently of the editor, tracks a newer version (9.31.1 vs the
    6000.5.5f1 editor's 9.26.1), needs no license, and is a short-lived process
    with no project lock -- which is what makes parallel packing safe. Fall back
    to the copy bundled inside the editor.
    """
    standalone = pathlib.Path.home() / ".upm/bin/upm"
    if standalone.is_file():
        return standalone
    if found := shutil.which("upm"):
        return pathlib.Path(found)

    editor = unity_editor()
    if not editor:
        return None
    cli = editor.parent.parent / "Helpers/PackageManager/Server/UnityPackageManager"
    return cli if cli.is_file() else None


def have_service_account() -> bool:
    return bool(
        os.environ.get("UPM_SERVICE_ACCOUNT_KEY_ID")
        and os.environ.get("UPM_SERVICE_ACCOUNT_KEY_SECRET")
    )


def pack(pkg: Package, tier: int | None = None, out: pathlib.Path | None = None) -> tuple[pathlib.Path, int]:
    """Produce the tarball. Returns (path, tier_used)."""
    out = out or pkg.pack_dir
    # G20 depends on this: a stale sibling tarball from a previous version is the
    # root cause of the published 2.0.2/2.0.1 mismatch.
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    order = [tier] if tier else [1, 2, 3]
    errors = []

    for t in order:
        try:
            if t == 1:
                return _pack_upm(pkg, out), 1
            if t == 2:
                return _pack_unity(pkg, out), 2
            if t == 3:
                return _pack_npm(pkg, out), 3
        except Fail as exc:
            errors.append(f"tier {t}: {exc}")
            if tier:  # explicit tier -> do not silently fall back
                raise
            warn(f"tier {t} unavailable -- {exc}")
            for stale in out.glob("*.tgz"):
                stale.unlink()

    raise Fail("all pack tiers failed:\n  " + "\n  ".join(errors))


def _pack_upm(pkg: Package, out: pathlib.Path) -> pathlib.Path:
    cli = upm_cli()
    if not cli:
        raise Fail("UnityPackageManager CLI not found")
    if not have_service_account():
        raise Fail(
            "UPM_SERVICE_ACCOUNT_KEY_ID / _SECRET not set (needed to attest as "
            f"org {UNITY_ORG_ID})"
        )
    note(f"tier 1: upm pack --organization-id {UNITY_ORG_ID} ({cli})")
    # Do NOT let run() raise on a non-zero exit: this CLI puts the useful diagnosis
    # on stdout, and the exit code is inconsistent between builds (the editor-bundled
    # 9.26.1 exits 0 on bad credentials; the standalone 9.31.1 exits 1). Inspect the
    # output either way, so the failure is actionable rather than a bare rc.
    proc = subprocess.run(
        [str(cli), "pack", str(pkg.source_path),
         "--destination", str(out), "--organization-id", UNITY_ORG_ID],
        capture_output=True, text=True,
    )
    output = f"{proc.stdout}\n{proc.stderr}".strip()
    lowered = output.lower()
    for marker in (
        "invalid service account",
        "credentials are missing",
        "credentials provided",
        "does not have permission to sign",
        "failed to pack",
    ):
        if marker in lowered:
            hint = ""
            if "permission to sign" in lowered:
                hint = (
                    f"\n  The credentials authenticate but the service account lacks a "
                    f"package-signing role in org {UNITY_ORG_ID}. Grant it in Unity Cloud "
                    f"-> Tropa Elite -> Service Accounts -> the account -> add an org role "
                    f"with package management rights."
                )
            raise Fail(f"upm pack refused: {output.strip()}{hint}")
    return _sole_tarball(out)


def _pack_unity(pkg: Package, out: pathlib.Path) -> pathlib.Path:
    editor = unity_editor()
    if not editor:
        raise Fail("no Unity editor found under the Hub")
    ensure_packer_project(editor)

    log = out / "unity-pack.log"
    result = out / "pack-result.txt"
    note(f"tier 2: Unity batchmode Client.Pack ({editor.parent.parent.parent.parent.name})")

    proc = subprocess.run(
        [
            str(editor),
            "-batchmode", "-nographics", "-silent-crashes",
            "-disable-assembly-updater",
            "-projectPath", str(PACKER_PROJECT),
            "-logFile", str(log),
            "-executeMethod", "UpmPack.Run",
            "-packageFolder", str(pkg.source_path),
            "-outDir", str(out),
            "-resultFile", str(result),
            "-timeoutSeconds", "300",
        ],
        capture_output=True,
        text=True,
        timeout=900,
    )

    # Verify by artifact, never by exit code alone.
    first = result.read_text().splitlines()[0].strip() if result.is_file() else "<no result file>"
    if proc.returncode != 0 or first != "OK":
        hint = ""
        if log.is_file():
            text = log.read_text(errors="replace")
            if "Licens" in text:
                hint = " (log mentions licensing -- editor may be offline or unlicensed)"
            elif "could not be found" in text:
                hint = " (executeMethod not found -- packer project failed to compile)"
        raise Fail(f"Unity pack failed rc={proc.returncode} result={first!r}{hint}; log at {log}")

    return _sole_tarball(out)


def _pack_npm(pkg: Package, out: pathlib.Path) -> pathlib.Path:
    note("tier 3: npm pack (DEGRADED -- no attestation, no repository block)")
    run(["npm", "pack", "--pack-destination", str(out)], cwd=pkg.source_path)
    return _sole_tarball(out)


def _sole_tarball(out: pathlib.Path) -> pathlib.Path:
    found = sorted(out.glob("*.tgz"))
    if len(found) != 1:
        raise Fail(f"expected exactly one .tgz in {out}, found {[p.name for p in found]}")
    return found[0]


def ensure_packer_project(editor: pathlib.Path) -> None:
    """Cached Unity project outside any git repo.

    Deliberately not inside the host repo: it has no Assets/Editor today, and a
    Unity run there would generate .meta files the repo rules say must only ever
    be committed after the editor makes them. Keeping Library/ cached also cuts
    boot from ~40-70s to ~10-20s.
    """
    assets = PACKER_PROJECT / "Assets/Editor"
    settings = PACKER_PROJECT / "ProjectSettings"
    packages = PACKER_PROJECT / "Packages"
    for d in (assets, settings, packages):
        d.mkdir(parents=True, exist_ok=True)

    src = pathlib.Path(__file__).resolve().parent / "UpmPack.cs"
    dst = assets / "UpmPack.cs"
    if not dst.is_file() or dst.read_text() != src.read_text():
        shutil.copyfile(src, dst)

    # Explicitly empty: an empty {} invites Unity to populate registry defaults
    # and hit the network.
    manifest = packages / "manifest.json"
    if not manifest.is_file():
        manifest.write_text('{\n  "dependencies": {}\n}\n')

    version_file = settings / "ProjectVersion.txt"
    editor_version = editor.parent.parent.parent.parent.name
    if not version_file.is_file() or editor_version not in version_file.read_text():
        version_file.write_text(f"m_EditorVersion: {editor_version}\n")


# --------------------------------------------------------------------------- #
# Tarball verification G20-G27
# --------------------------------------------------------------------------- #


def read_attestation(tgz: pathlib.Path) -> dict | None:
    """Extract and verify the PKCS#7 attestation payload, if present.

    The outer signature is Unity's own DigiCert cert; the org identity we care
    about lives in the signed JSON payload.
    """
    with tarfile.open(tgz, "r:gz") as tf:
        try:
            member = tf.extractfile("package/.attestation.p7m")
            blob = member.read() if member else None
        except KeyError:
            return None
    if not blob:
        return None

    proc = subprocess.run(
        ["openssl", "smime", "-verify", "-inform", "DER", "-noverify"],
        input=blob,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise Fail(f"G26: attestation present but PKCS#7 verification failed: "
                   f"{proc.stderr.decode(errors='replace').strip()}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise Fail(f"G26: attestation payload is not JSON: {exc}")


def verify_tarball(
    tgz: pathlib.Path,
    want_id: str,
    want_version: str,
    tier: int | None = None,
    head_sha: str | None = None,
) -> dict:
    problems: list[str] = []
    want_name = f"{want_id}-{want_version}.tgz"

    # G20 -- exactly one tarball in the pack dir. This is the gate that makes the
    # published 2.0.2/2.0.1 asset mismatch impossible to reproduce.
    siblings = sorted(p.name for p in tgz.parent.glob("*.tgz"))
    if siblings != [want_name]:
        problems.append(
            f"G20 OUTDIR: expected exactly ['{want_name}'] in {tgz.parent}, found "
            f"{siblings}. A stale tarball from a previous version can be uploaded by "
            f"mistake -- the pack dir MUST be emptied before packing."
        )

    if tgz.name != want_name:
        problems.append(f"G21 FILENAME: expected '{want_name}', got '{tgz.name}'")

    with tarfile.open(tgz, "r:gz") as tf:
        names = tf.getnames()
        members = tf.getmembers()
        try:
            fh = tf.extractfile("package/package.json")
            manifest = json.loads(fh.read()) if fh else None
        except KeyError:
            manifest = None
            problems.append("G22 STRUCTURE: tarball has no 'package/package.json' member")

    if manifest is not None:
        if manifest.get("name") != want_id:
            problems.append(
                f"G22 ID: package/package.json name is {manifest.get('name')!r}, "
                f"expected {want_id!r}"
            )
        if manifest.get("version") != want_version:
            problems.append(
                f"G22 VERSION: package/package.json version is "
                f"{manifest.get('version')!r}, expected {want_version!r} -- "
                f"THIS TARBALL IS FROM A DIFFERENT RELEASE. Do not upload it."
            )

    stray = [n for n in names if n != "package" and not n.startswith("package/")]
    if stray:
        problems.append(f"G22c PREFIX: {len(stray)} member(s) outside 'package/': {stray[:5]}")

    # G23 -- provenance. Unity injects repository{url,type,revision}; npm does not.
    revision = ((manifest or {}).get("repository") or {}).get("revision")
    if head_sha:
        if revision is None:
            warn(
                "G23 no repository.revision in the packed manifest -- packed by the npm "
                "fallback, not Unity. This is a DEGRADED-FIDELITY artifact."
            )
        elif revision != head_sha:
            problems.append(
                f"G23 PROVENANCE: tarball was built from commit {revision[:9]} but "
                f"HEAD is {head_sha[:9]}"
            )

    # G27 -- tar hygiene. The published uiservice 1.2.1 embeds owner name
    # 'miguel.cartier' in every entry: an identity leak independent of the
    # attestation.
    owners = {m.uname for m in members if m.uname}
    leaked = {o for o in owners if any(b in o.lower() for b in FORBIDDEN_ORG_SUBSTRINGS)}
    personal = {o for o in owners if o not in ("", "root", "0")}
    if leaked:
        problems.append(f"G27 TAR OWNER: entries carry a forbidden owner name {sorted(leaked)}")
    elif personal:
        warn(f"G27 tar entries carry a personal owner name {sorted(personal)} (not normalised)")

    # G28 -- no unresolved git-lfs pointers. A checkout done without `git lfs pull`
    # leaves ~130-byte pointer stubs on disk, and the packer copies them verbatim:
    # consumers then get a 129-byte "audio file". Caught in the wild -- uiservice
    # 1.3.0 packed 5 pointers (2 sample .wav, 3 doc images) where the published
    # 1.2.1 had shipped real content, so it was a silent REGRESSION, not a
    # long-standing gap. Fix with `git lfs fetch origin <branch> && git lfs checkout`.
    with tarfile.open(tgz, "r:gz") as tf:
        pointers = []
        for member in tf.getmembers():
            if not member.isfile() or member.size > LFS_POINTER_MAX_BYTES:
                continue
            fh = tf.extractfile(member)
            if fh and is_lfs_pointer(fh.read(len(LFS_POINTER_MAGIC))):
                pointers.append(member.name.removeprefix("package/"))
    if pointers:
        problems.append(
            f"G28 LFS POINTERS: {len(pointers)} file(s) are unresolved git-lfs stubs "
            f"rather than real content: {pointers[:5]}. Run `git lfs fetch origin "
            f"<branch> && git lfs checkout` in the package, then repack."
        )

    # G26 -- attestation identity.
    attestation = read_attestation(tgz)
    if attestation:
        org_id = str(attestation.get("ownerOrgId", ""))
        org_name = str(attestation.get("ownerOrgName", ""))
        if any(b in org_name.lower() for b in FORBIDDEN_ORG_SUBSTRINGS):
            problems.append(
                f"G26 ORG LEAK: attestation ownerOrgName is {org_name!r}. This is the "
                f"exact defect found in the published statechart 0.9.4 and must never "
                f"recur -- a work-identity org inside a public OSS artifact."
            )
        elif org_id != UNITY_ORG_ID:
            problems.append(
                f"G26 ORG: attestation ownerOrgId is {org_id!r}, expected {UNITY_ORG_ID!r}"
            )
        if attestation.get("packageName") != want_id:
            problems.append(f"G26 attestation packageName is {attestation.get('packageName')!r}")
        if attestation.get("packageVersion") != want_version:
            problems.append(
                f"G26 attestation packageVersion is {attestation.get('packageVersion')!r}, "
                f"expected {want_version!r}"
            )
    elif tier == 1:
        problems.append("G26: tier 1 was requested but the tarball has no attestation")

    if problems:
        raise Fail("tarball verification FAILED:\n  " + "\n  ".join(problems))

    digest = hashlib.sha256(tgz.read_bytes()).hexdigest()
    return {
        "tarball": str(tgz),
        "sha256": digest,
        "files": len(names),
        "revision": revision,
        "attestation": attestation,
        "tar_owners": sorted(owners),
    }


def diff_previous(pkg: Package, tgz: pathlib.Path, prev: str | None) -> None:
    """G24 -- file-list diff against the previous release. Refuse on removals."""
    if not prev:
        note("G24 no previous release to diff against")
        return

    workdir = tgz.parent / "prev"
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    gh(
        ["release", "download", prev, "--repo", pkg.repo, "--pattern", "*.tgz",
         "--dir", str(workdir)],
        check=False,
    )

    old = sorted(workdir.glob("*.tgz"))
    if not old:
        note(f"G24 previous release {prev} has no tarball asset to diff")
        return

    def listing(path: pathlib.Path) -> set[str]:
        with tarfile.open(path, "r:gz") as tf:
            names = {n.removeprefix("package/") for n in tf.getnames()}
        # The attestation is a packer artifact whose presence is governed by the
        # pack tier, not by package content -- G26 asserts it separately. Leaving
        # it in would make every tier-2/3 pack fail against a tier-1 predecessor.
        return names - {".attestation.p7m"}

    before, after = listing(old[0]), listing(tgz)
    removed = sorted(before - after)
    added = sorted(after - before)

    if removed:
        detail = "\n".join(f"    - {r}" for r in removed[:20])
        if os.environ.get("RELEASE_ALLOW_REMOVALS"):
            warn(f"G24 {len(removed)} file(s) removed vs {prev} (allowed by env):\n{detail}")
        else:
            raise Fail(
                f"G24: {len(removed)} file(s) present in {prev} are MISSING from "
                f"{pkg.version}:\n{detail}\n"
                f"  Refusing. If intentional, re-run with RELEASE_ALLOW_REMOVALS=1."
            )
    if added:
        note(f"G24 {len(added)} new file(s) vs {prev} (e.g. {added[:3]})")
    elif not removed:
        ok(f"G24 file list identical to {prev}")


# --------------------------------------------------------------------------- #
# Post-merge gates G30-G33
# --------------------------------------------------------------------------- #


def find_merge_commit(pkg: Package, f: dict) -> str:
    """The merge commit to tag, with G30/G31/G32 enforced."""
    master = git(pkg.path, "rev-parse", f"origin/{RELEASE_BRANCH}")

    if f["master_version"] != pkg.version:
        raise Fail(
            f"G32: {RELEASE_BRANCH}'s package.json says {f['master_version']}, "
            f"expected {pkg.version}."
        )

    parents = git(pkg.path, "rev-list", "--parents", "-n1", master).split()
    if len(parents) != 3:
        raise Fail(
            f"G30: {master[:9]} has {len(parents) - 1} parent(s) -- the PR was squash- or "
            f"rebase-merged, not merge-committed. Every one of the 127 historical tags "
            f"sits on a 2-parent merge commit. Resolve this manually."
        )
    ok(f"G30 {master[:9]} is a 2-parent merge commit")

    develop_parent = parents[2]
    master_tree = git(pkg.path, "rev-parse", f"{master}^{{tree}}")
    parent_tree = git(pkg.path, "rev-parse", f"{develop_parent}^{{tree}}")
    if master_tree != parent_tree:
        raise Fail(
            f"G31: {RELEASE_BRANCH}'s tree {master_tree[:9]} != the merged commit's tree "
            f"{parent_tree[:9]}. The merge altered content; the tarball no longer matches."
        )
    ok(f"G31 merge preserved the tree exactly ({master_tree[:9]})")

    # G32b -- link the artifact to the tag. The packed repository.revision is the
    # develop-side commit, which is always the merge commit's SECOND parent
    # (verified: uiservice 1.2.1's revision 8efd299 is the develop parent of 18df2a3).
    if pkg.tarball.is_file():
        with tarfile.open(pkg.tarball, "r:gz") as tf:
            fh = tf.extractfile("package/package.json")
            packed = json.loads(fh.read()) if fh else {}
        revision = (packed.get("repository") or {}).get("revision")
        if revision and revision != develop_parent:
            raise Fail(
                f"G32b PROVENANCE CHAIN: the tarball was packed from {revision[:9]} but "
                f"the merge commit's develop-side parent is {develop_parent[:9]}. The "
                f"artifact does not correspond to what was merged -- repack."
            )
        if revision:
            ok(f"G32b tarball revision {revision[:9]} == merged develop parent")

    ok(f"G32 {RELEASE_BRANCH} carries {pkg.version}")
    return master


def create_tag(pkg: Package, merge_sha: str) -> None:
    """Annotated, empty message, CoderGamester -- matching all 127 historical tags."""
    assert_identity()
    env = dict(os.environ)
    env["GIT_COMMITTER_NAME"] = env["GIT_AUTHOR_NAME"] = GIT_NAME
    env["GIT_COMMITTER_EMAIL"] = env["GIT_AUTHOR_EMAIL"] = GIT_EMAIL

    proc = subprocess.run(
        ["git", "-C", str(pkg.path), "tag", "-a", pkg.version, "-m", "", merge_sha],
        capture_output=True, text=True, env=env,
    )
    if proc.returncode != 0:
        # Some git builds reject an empty -m; the message is cosmetic, not functional.
        warn("empty tag message rejected; falling back to 'Release <version>'")
        run(
            ["git", "-C", str(pkg.path), "tag", "-a", pkg.version,
             "-m", f"Release {pkg.version}", merge_sha],
            env=env,
        )

    run(["git", "-C", str(pkg.path), "push", "origin", f"refs/tags/{pkg.version}"])

    # G33 -- confirm the tag landed on the intended commit with the right tagger.
    body = git(pkg.path, "cat-file", "-p", pkg.version)
    if f"object {merge_sha}" not in body:
        raise Fail(f"G33: tag {pkg.version} does not point at {merge_sha[:9]}:\n{body}")
    if GIT_EMAIL not in body:
        raise Fail(f"G33: tag {pkg.version} tagger is not {GIT_EMAIL}:\n{body}")

    remote = git(pkg.path, "ls-remote", "--tags", "--refs", "origin", f"refs/tags/{pkg.version}")
    if not remote:
        raise Fail(f"G33: tag {pkg.version} is not on origin after push.")
    ok(f"G33 tag {pkg.version} -> {merge_sha[:9]}, tagger {GIT_EMAIL}, pushed")


def publish_release(pkg: Package, f: dict) -> str:
    """Draft -> verify digest -> publish. Never publish unverified."""
    if not pkg.tarball.is_file():
        raise Fail(
            f"no verified tarball at {pkg.tarball}. Run `pack {pkg.folder}` first "
            f"(the pack dir is cached, so this survives across sessions)."
        )

    head = git(pkg.path, "rev-parse", f"origin/{WORK_BRANCH}")
    info = verify_tarball(pkg.tarball, pkg.id, pkg.version, head_sha=None)
    digest = info["sha256"]

    prev = changelog.prev_tag(pkg.remote_tags(), pkg.version)
    section = changelog.section_for(pkg.changelog, pkg.version, require_newest=False)
    body = changelog.release_body(section, pkg.repo, pkg.version, prev)

    if prev and prev not in pkg.remote_tags():
        raise Fail(f"G36: compare base '{prev}' is not an existing tag on origin.")

    notes = pkg.pack_dir / "release-notes.md"
    notes.write_text(body)  # --notes-file, never --notes "$(...)"

    existing = f["release"]
    if not existing:
        assert_identity()
        latest = "true" if changelog.prev_tag(pkg.remote_tags(), "999.999.999") == pkg.version else "false"
        gh([
            "release", "create", pkg.version,
            "--repo", pkg.repo,
            "--title", f"Release {pkg.version}",
            "--notes-file", str(notes),
            "--target", RELEASE_BRANCH,
            "--verify-tag",      # G34: without this, gh invents a tag at branch head
            "--draft",
            f"--latest={latest}",
            str(pkg.tarball),
        ])
        ok(f"G34 draft release created from existing tag {pkg.version}")

    # G35 -- content-addressed. The only gate that catches "right name, wrong bytes",
    # which is exactly the published 2.0.2 defect.
    rel = json.loads(gh([
        "release", "view", pkg.version, "--repo", pkg.repo,
        "--json", "isDraft,tagName,name,assets",
    ]))
    _assert_asset(pkg, rel, digest)
    ok(f"G35 asset digest matches sha256:{digest[:16]}...")

    assert_identity()
    gh(["release", "edit", pkg.version, "--repo", pkg.repo, "--draft=false"])

    # G37 -- re-read AFTER publishing; publish is what can mutate state.
    final = json.loads(gh([
        "release", "view", pkg.version, "--repo", pkg.repo,
        "--json", "isDraft,tagName,name,assets,url",
    ]))
    if final.get("isDraft"):
        raise Fail("G37: release is still a draft after publishing.")
    if final.get("tagName") != pkg.version:
        raise Fail(f"G37: tagName is {final.get('tagName')!r}, expected {pkg.version!r}")
    if final.get("name") != f"Release {pkg.version}":
        raise Fail(f"G37: title is {final.get('name')!r}, expected 'Release {pkg.version}'")
    _assert_asset(pkg, final, digest)
    ok(f"G37 published and re-verified: {final.get('url')}")
    return final.get("url", "")


def _assert_asset(pkg: Package, rel: dict, digest: str) -> None:
    want = f"{pkg.id}-{pkg.version}.tgz"
    assets = rel.get("assets") or []
    names = [a["name"] for a in assets]
    if names != [want]:
        raise Fail(
            f"G35: release {pkg.version} has assets {names}, expected exactly ['{want}']. "
            f"(This is the exact defect in Unity-Services 2.0.2, which carries "
            f"com.gamelovers.services-2.0.1.tgz.)"
        )
    asset = assets[0]
    if asset.get("state") != "uploaded":
        raise Fail(f"G35: asset state is {asset.get('state')!r}, expected 'uploaded'")
    got = (asset.get("digest") or "").removeprefix("sha256:")
    if got and got != digest:
        raise Fail(
            f"G35 DIGEST MISMATCH: the uploaded asset is sha256:{got[:16]}... but the "
            f"local tarball is sha256:{digest[:16]}... The wrong file was uploaded."
        )
    if not got:
        warn("G35 GitHub reported no digest for the asset; falling back to name+state only")


# --------------------------------------------------------------------------- #
# PR creation and host bump
# --------------------------------------------------------------------------- #


def open_pr(pkg: Package, f: dict) -> str:
    """Generate the release PR title and body from the pending changelog entry."""
    assert_identity()
    try:
        section = changelog.validate_pending(
            pkg.changelog,
            pkg.version,
            baseline_bytes=git_bytes(
                pkg.path, "show", f"origin/{RELEASE_BRANCH}:CHANGELOG.md"
            ),
        )
    except changelog.ChangelogError as exc:
        raise Fail(f"refusing to open a PR with invalid release notes: {exc}") from exc

    notes = pkg.pack_dir / "pr-body.md"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text(f"{section['body']}\n")

    url = gh([
        "pr", "create",
        "--repo", pkg.repo,
        "--base", RELEASE_BRANCH,
        "--head", WORK_BRANCH,
        "--title", f"Release {pkg.version}",
        "--body-file", str(notes),
        "--assignee", GH_ACCOUNT,
    ])
    url = url.strip().splitlines()[-1] if url else ""

    # Assignee, not reviewer: GitHub refuses to request a review from the PR's own
    # author, and `gh pr edit --add-reviewer <author>` exits 0 while silently doing
    # nothing. Verify rather than trust the exit code.
    number = url.rstrip("/").rsplit("/", 1)[-1]
    assignees = gh([
        "pr", "view", number, "--repo", pkg.repo,
        "--json", "assignees", "-q", "[.assignees[].login]|join(\",\")",
    ], check=False)
    if GH_ACCOUNT not in assignees:
        warn(
            f"could not assign {GH_ACCOUNT} to PR #{number} (got {assignees or '<none>'}); "
            f"assign it manually so the release is not lost track of"
        )
    else:
        ok(f"PR #{number} assigned to {GH_ACCOUNT}")
    return url


def sync_pr_body(pkg: Package, f: dict) -> str:
    """Replace an existing release PR body and prove it matches the changelog."""
    pr = f["open_pr"]
    if not pr:
        raise Fail(f"no open {WORK_BRANCH}->{RELEASE_BRANCH} PR exists for {pkg.repo}")
    if f["dirty"]:
        raise Fail(
            "refusing to sync notes from an uncommitted package working tree; "
            "commit and push the CHANGELOG first"
        )
    local_head = git(pkg.path, "rev-parse", "HEAD")
    if local_head != f["develop_tip"] or pr.get("headRefOid") != f["develop_tip"]:
        raise Fail(
            f"release notes must describe the pushed PR head: local={local_head[:9]}, "
            f"origin/{WORK_BRANCH}={f['develop_tip'][:9]}, "
            f"PR={str(pr.get('headRefOid') or '<none>')[:9]}"
        )

    try:
        section = changelog.validate_pending(
            pkg.changelog,
            pkg.version,
            baseline_bytes=git_bytes(
                pkg.path, "show", f"origin/{RELEASE_BRANCH}:CHANGELOG.md"
            ),
        )
    except changelog.ChangelogError as exc:
        raise Fail(f"refusing to sync invalid release notes: {exc}") from exc
    notes = pkg.pack_dir / "pr-body.md"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text(f"{section['body']}\n", encoding="utf-8")

    assert_identity()
    gh([
        "pr", "edit", str(pr["number"]), "--repo", pkg.repo,
        "--body-file", str(notes),
    ])
    reread = json.loads(
        gh([
            "pr", "view", str(pr["number"]), "--repo", pkg.repo,
            "--json", "body,headRefOid,url",
        ])
    )
    if reread.get("headRefOid") != f["develop_tip"]:
        raise Fail(
            f"PR #{pr['number']} moved while its body was being updated; "
            "re-run status before continuing"
        )
    if not notes_match(reread.get("body") or "", section["body"]):
        raise Fail(
            f"PR #{pr['number']} body still differs from the [{pkg.version}] changelog "
            "after GitHub reported success"
        )
    ok(
        f"PR #{pr['number']} body exactly matches [{pkg.version}] at "
        f"origin/{WORK_BRANCH} {f['develop_tip'][:9]}"
    )
    return reread.get("url") or pr["url"]


def check_origin(root, repo):
    if not repo.startswith(GH_ACCOUNT + "/"):
        raise Fail(f"Unexpected repository owner: {repo}")
    for flags in ([], ["--push"]):
        url = git(root, "remote", "get-url", *flags, "--all", "origin")
        if not re.fullmatch(r"(?:https://(?:CoderGamester@)?github\.com/|git@github\.com:)"
                            + re.escape(repo) + r"(?:\.git)?", url, re.I):
            raise Fail(f"Expected a single origin for {repo}")


def fetch_develop(root):
    ref = f"refs/remotes/origin/{WORK_BRANCH}"
    git(root, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
        "origin", f"refs/heads/{WORK_BRANCH}:{ref}")
    return git(root, "rev-parse", ref)


def host_pointer(root, folder):
    check_origin(root, HOST_REPO)
    entry = git(root, "ls-tree", fetch_develop(root), "--", f"Packages/{folder}").split()
    if entry[:2] != ["160000", "commit"]:
        raise Fail(f"Missing host gitlink for {folder}")
    return entry[2]


def host_pin_current(path: pathlib.Path, release_source: str | None, pointer: str | None) -> bool:
    """Accept the packaged source or a descendant with only workflow file changes."""
    if not release_source or not pointer:
        return False
    if pointer == release_source:
        return True
    if git(path, "cat-file", "-t", pointer, check=False) != "commit":
        return False
    if git(path, "merge-base", release_source, pointer, check=False) != release_source:
        return False

    try:
        changed = git_bytes(path, "diff", "--raw", "-z", "--no-renames", "--no-ext-diff",
                            "--ignore-submodules=none", release_source, pointer, "--")
    except Fail:
        return False

    fields = changed.split(b"\0")
    if len(fields) < 3 or len(fields) % 2 == 0 or fields[-1]:
        return False
    file_modes = {b"000000", b"100644", b"100755"}
    for header, name in zip(fields[::2], fields[1::2]):
        metadata = header[1:].split()
        if (not name.startswith(b".github/workflows/") or len(metadata) != 5
                or metadata[0] not in file_modes or metadata[1] not in file_modes
                or metadata[-1] not in (b"A", b"D", b"M")):
            return False
    return True


def propose_change(root, repo, base, branch, title, changes):
    """Build one bounded commit without checking out a branch or touching the shared index."""
    check_origin(root, repo)
    if not branch.startswith("release/") or not changes or fetch_develop(root) != base:
        raise Fail("Invalid topic or stale proposal base")
    ref = f"refs/heads/{branch}"
    git(root, "check-ref-format", ref)
    with tempfile.TemporaryDirectory() as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(pathlib.Path(scratch) / "index"),
                   GIT_AUTHOR_NAME=GIT_NAME, GIT_COMMITTER_NAME=GIT_NAME,
                   GIT_AUTHOR_EMAIL=GIT_EMAIL, GIT_COMMITTER_EMAIL=GIT_EMAIL)

        def private_git(*args):
            return run(["git", *args], cwd=root, env=env)

        private_git("read-tree", base)
        for path, (mode, sha) in changes.items():
            private_git("update-index", "--add", "--cacheinfo", f"{mode},{sha},{path}")
        tree = private_git("write-tree")
        assert_exact_paths(git(root, "diff", "--name-only", base, tree).splitlines(),
                           list(changes), "proposal")

        def lookup():
            return json.loads(gh(["pr", "list", "--repo", repo, "--head", branch,
                                  "--state", "all", "--json",
                                  "state,headRefOid,baseRefName,headRepositoryOwner,isCrossRepository,url"]))

        prs = lookup()
        remote = git(root, "ls-remote", "--heads", "origin", ref)
        if remote:
            head = remote.split()[0]
            git(root, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "origin", ref)
            if git(root, "show", "-s", "--format=%P %T", head) != f"{base} {tree}":
                raise Fail(f"{branch} has different contents or base; review the existing proposal")
        elif prs:
            raise Fail(f"Existing PR for {branch} has no matching branch")
        else:
            head = private_git("commit-tree", tree, "-p", base, "-m", title)
            assert_identity()
            git(root, "push", "--no-recurse-submodules", "origin", f"{head}:{ref}")

    if fetch_develop(root) != base or git(root, "ls-remote", "--heads", "origin", ref).split() != [head, ref]:
        raise Fail("Proposal head or base moved; revalidate before continuing")
    if not prs:
        assert_identity()
        gh(["pr", "create", "--repo", repo, "--head", branch, "--base", WORK_BRANCH,
            "--title", title, "--body", f"{title}\n\nValidated base: {base}"])
        prs = lookup()
    if len(prs) != 1:
        raise Fail(f"Expected exactly one PR for {branch}")
    pr = prs[0]
    if (pr["state"] != "OPEN" or pr["headRefOid"] != head or pr["baseRefName"] != WORK_BRANCH
            or pr["isCrossRepository"] or pr["headRepositoryOwner"]["login"] != GH_ACCOUNT):
        raise Fail(f"PR is closed or no longer matches the proposal: {pr['url']}")
    return pr["url"]


def bump_host(names: list[str]) -> None:
    root = host_root()
    bumped = []
    with Lock("__host__"):
        check_origin(root, HOST_REPO)
        base = fetch_develop(root)
        if git(root, "status", "--porcelain", "--", ".architecture-log.md"):
            raise Fail(".architecture-log.md has pre-existing changes")
        for name in sorted(set(names)):
            pkg = Package(name)
            f = facts(pkg)
            good, why = release_is_good(pkg, f)
            if not good:
                warn(f"skipping {pkg.folder}: {why}")
                continue
            if f["pointer_current"]:
                note(f"{pkg.folder} pointer already current")
                continue
            if f["dirty"] or not f["release_source"]:
                raise Fail(f"{pkg.folder} is dirty or lacks an attributable release source")
            merge = find_merge_commit(pkg, f)
            tag = f"refs/tags/{pkg.version}"
            if (not f["tag_sha"] or git(pkg.path, "rev-parse", tag) != f["tag_sha"]
                    or git(pkg.path, "rev-parse", f"{tag}^{{commit}}") != merge):
                raise Fail(f"{pkg.folder} tag does not match the release merge")
            bumped.append((pkg, f))

        if not bumped:
            print("nothing to bump")
            return

        changes = {f"Packages/{p.folder}": ("160000", f["release_source"]) for p, f in bumped}
        with tempfile.TemporaryDirectory() as scratch:
            log = pathlib.Path(scratch) / ".architecture-log.md"
            log.write_bytes(git_bytes(root, "show", f"{base}:{log.name}"))
            _append_arch_log(log.parent, bumped)
            changes[log.name] = ("100644", git(root, "hash-object", "-w", str(log)))
        parts = [f"{p.folder.removeprefix('com.gamelovers.')} {p.version}" for p, _ in bumped]
        title = "chore: pin " + ", ".join(parts)
        branch = "release/pin-" + "-".join(parts).replace(" ", "-")
        url = propose_change(root, HOST_REPO, base, branch, title, changes)
        print(f"Host pin pending merge: {url}")


def _append_arch_log(root: pathlib.Path, bumped: list[tuple[Package, dict]]) -> None:
    log = root / ".architecture-log.md"
    if not log.is_file():
        warn(".architecture-log.md not found; skipping log entry")
        return

    today = max(f["release"]["publishedAt"][:10] for _, f in bumped)
    titles = ", ".join(
        f"{p.folder.removeprefix('com.gamelovers.')} {p.version}" for p, _ in bumped
    )
    lines = [f"## {today} — Released {titles}", "", "### Structural Changes"]
    for pkg, f in bumped:
        url = (f["release"] or {}).get("url") or f"https://github.com/{pkg.repo}/releases/tag/{pkg.version}"
        lines.append(
            f"- `Packages/{pkg.folder}`: host submodule pointer bumped to the "
            f"develop-side source commit packaged for `{pkg.version}`. Tag `{pkg.version}` "
            f"remains on the merge commit in `{RELEASE_BRANCH}` of `{pkg.repo}`; "
            f"GitHub Release carries the verified "
            f"`{pkg.id}-{pkg.version}.tgz` asset attached. {url}"
        )
    lines += ["", "---", ""]
    entry = "\n".join(lines)

    text = log.read_text(encoding="utf-8-sig")
    header = "# Architecture Log"
    if text.startswith(header):
        rest = text[len(header) :].lstrip("\n")
        log.write_text(f"{header}\n\n{entry}\n{rest}")
    else:
        log.write_text(f"{entry}\n{text}")
    ok(f".architecture-log.md entry added for {titles}")


# --------------------------------------------------------------------------- #
# Audit -- read-only
# --------------------------------------------------------------------------- #


ALL_PACKAGES = [
    "services", "statechart", "uiservice",
    "spreadsheetimporter", "mobileservices", "gamedata",
]


def audit(names: list[str], limit: int | None) -> int:
    rows = []
    flagged = 0

    for name in names:
        pkg = Package(name)
        releases = json.loads(
            gh(["release", "list", "--repo", pkg.repo, "--limit", str(limit or 200),
                "--json", "tagName"]) or "[]"
        )
        for rel in releases:
            tag = rel["tagName"]
            row = {"package": pkg.folder, "repo": pkg.repo, "tag": tag,
                   "asset": None, "org_id": None, "org_name": None,
                   "tar_owner": None, "status": ""}
            workdir = CACHE / "audit" / pkg.folder / tag
            tgz = release_asset(workdir, lambda: gh(
                ["release", "download", tag, "--repo", pkg.repo,
                 "--pattern", "*.tgz", "--dir", str(workdir)], check=False))
            if tgz is None:
                row["status"] = "no asset"
                rows.append(row)
                continue

            row["asset"] = tgz.name
            if tgz.name != f"{pkg.id}-{tag}.tgz":
                # Distinguish a real defect from benign history. Several packages
                # were renamed (nativeui -> mobileservices, dataextensions ->
                # gamedata), so a differing *id* with a matching version is
                # expected. A differing *version* is the 2.0.2-class defect.
                stem = tgz.name.removesuffix(".tgz")
                asset_version = stem.rsplit("-", 1)[-1] if "-" in stem else ""
                if asset_version != tag:
                    row["status"] = f"VERSION MISMATCH (asset is {asset_version or '?'})"
                    flagged += 1
                else:
                    row["status"] = "renamed id (benign)"

            try:
                with tarfile.open(tgz, "r:gz") as tf:
                    owners = {m.uname for m in tf.getmembers() if m.uname}
                row["tar_owner"] = ",".join(sorted(o for o in owners if o not in ("", "root")))
                att = read_attestation(tgz)
                if att:
                    row["org_id"] = str(att.get("ownerOrgId", ""))
                    row["org_name"] = str(att.get("ownerOrgName", ""))
                    if any(b in row["org_name"].lower() for b in FORBIDDEN_ORG_SUBSTRINGS):
                        row["status"] = (row["status"] + " ORG LEAK").strip()
                        flagged += 1
                    elif row["org_id"] != UNITY_ORG_ID:
                        row["status"] = (row["status"] + " wrong org").strip()
                        flagged += 1
            except Exception as exc:  # noqa: BLE001 - audit must never abort mid-sweep
                row["status"] = f"read error: {exc}"

            rows.append(row)

    print(f"\n{'package':22} {'tag':8} {'org id':15} {'org name':34} {'tar owner':16} status")
    print("-" * 118)
    for r in rows:
        print(
            f"{r['package'].removeprefix('com.gamelovers.'):22} {r['tag']:8} "
            f"{(r['org_id'] or '-'):15} {(r['org_name'] or '-'):34} "
            f"{(r['tar_owner'] or '-'):16} {r['status']}"
        )

    print(f"\n{len(rows)} release(s) audited, {flagged} flagged")
    out = CACHE / "audit-report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=2))
    print(f"report: {out}")
    return 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def cmd_prepare(args) -> int:
    """Prepare only package.json and CHANGELOG.md for a release."""
    pkg = Package(args.package)
    version = args.version
    if not SEMVER_RE.match(version):
        raise Fail(f"version {version!r} is not bare X.Y.Z")

    with Lock(pkg.folder):
        fetch(pkg)
        branch = git(pkg.path, "rev-parse", "--abbrev-ref", "HEAD")
        if branch != WORK_BRANCH:
            raise Fail(f"prepare requires attached branch {WORK_BRANCH!r}; on {branch!r}")
        dirty = git(pkg.path, "status", "--porcelain")
        if dirty:
            raise Fail(
                "prepare requires a clean package working tree so its bounded two-file "
                f"mutation is attributable:\n{dirty}"
            )

        base_version = remote_version(pkg, f"origin/{RELEASE_BRANCH}")
        if base_version and changelog.semver(base_version):
            if changelog.semver(version) <= changelog.semver(base_version):
                raise Fail(
                    f"version {version} must advance past origin/{RELEASE_BRANCH} "
                    f"version {base_version}"
                )
        if version in pkg.remote_tags():
            raise Fail(f"tag {version} already exists on origin")

        manifest_path = pkg.path / "package.json"
        original_manifest = manifest_path.read_bytes()
        original_changelog = pkg.changelog.read_bytes()
        current_sections = [
            section for section in changelog.sections(pkg.changelog)
            if section["version"] == version
        ]
        has_unreleased = bool(
            changelog.RAW_UNRELEASED.search(original_changelog.decode("utf-8-sig"))
        )

        release_date = args.date
        if release_date is None:
            release_date = current_sections[0]["date"] if current_sections else changelog.utc_today().isoformat()

        if args.body_file:
            try:
                body = pathlib.Path(args.body_file).read_text(encoding="utf-8-sig")
            except OSError as exc:
                raise Fail(f"cannot read release body file {args.body_file}: {exc}") from exc
        elif current_sections and has_unreleased:
            raise Fail(
                f"CHANGELOG contains both Unreleased and [{version}]. Provide --body-file "
                "to make the intended merged release body explicit."
            )
        elif len(current_sections) == 1:
            body = current_sections[0]["body"]
        elif len(current_sections) > 1:
            raise Fail(f"CHANGELOG contains duplicate [{version}] sections")
        else:
            try:
                body = changelog.unreleased_body(pkg.changelog)
            except changelog.ChangelogError as exc:
                raise Fail(f"cannot derive release notes: {exc}") from exc

        try:
            manifest_path.write_bytes(replace_manifest_version_bytes(original_manifest, version))
            changelog.rewrite_pending(pkg.changelog, version, release_date, body)
            parsed = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if parsed.get("version") != version:
                raise Fail("package.json version verification failed after write")
            changelog.validate_pending(
                pkg.changelog,
                version,
                expected_date=release_date,
                baseline_bytes=git_bytes(
                    pkg.path, "show", f"origin/{RELEASE_BRANCH}:CHANGELOG.md"
                ),
            )
        except changelog.ChangelogError as exc:
            manifest_path.write_bytes(original_manifest)
            pkg.changelog.write_bytes(original_changelog)
            raise Fail(f"prepared CHANGELOG did not validate; both files restored: {exc}") from exc
        except Exception:
            manifest_path.write_bytes(original_manifest)
            pkg.changelog.write_bytes(original_changelog)
            raise

        changed_paths = sorted(
            porcelain_path(line)
            for line in git(pkg.path, "status", "--porcelain").splitlines()
        )
        unexpected = sorted(set(changed_paths) - {"CHANGELOG.md", "package.json"})
        if unexpected:
            manifest_path.write_bytes(original_manifest)
            pkg.changelog.write_bytes(original_changelog)
            raise Fail(
                "prepare produced an unexpected path set; restored both files. "
                f"Observed: {changed_paths}"
            )
        print(f"prepared {pkg.folder} {version} ({release_date})")
        print(f"changed: {', '.join(changed_paths) if changed_paths else '(none; already prepared)'}")
    return 0


def local_git_lines(root, *args):
    # Status normally refreshes the index. Partial clones can also fetch missing objects.
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    return run(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=env).splitlines()


def workspace_row(name, path, *, pin=None, staged="-", exclude=()):
    if not (path / ".git").exists():
        return (name, "missing", "?", staged, "unknown", "unknown", "?", "?")
    lines = local_git_lines(path, "status", "--porcelain=v2", "--branch", "--ahead-behind",
                            "--untracked-files=all", "--", *exclude)
    headers = {}
    edits = 0
    for line in lines:
        if line.startswith("# "):
            key, _, value = line[2:].partition(" ")
            headers[key] = value
        else:
            edits += 1
    ahead, behind = headers.get("branch.ab", "? ?").split()
    comparison = "-" if staged == "-" else "unknown"
    if pin and headers.get("branch.oid") != "(initial)":
        comparison = "same" if headers["branch.oid"] == pin else "different"
    return (name, headers["branch.head"], str(edits), staged, comparison,
            headers.get("branch.upstream", "unknown"), ahead.lstrip("+"), behind.lstrip("-"))


def cmd_workspace(args) -> int:
    root = host_root()
    packages = {name: f"Packages/com.gamelovers.{name}" for name in ALL_PACKAGES}
    paths = packages.values()
    pins = {}
    for entry in local_git_lines(root, "ls-tree", "HEAD", "--", *paths):
        mode, _, oid, path = entry.split(maxsplit=3)
        if mode == "160000":
            pins[path] = oid
    staged = local_git_lines(root, "diff", "--cached", "--name-only", "--no-renames",
                             "--ignore-submodules=dirty", "HEAD", "--", *paths)
    rows = [("Repository", "Branch", "Edits", "Staged-pin", "Checkout-vs-HEAD-pin",
             "Cached-upstream", "Ahead", "Behind")]
    rows.append(workspace_row("Frameworks", root, exclude=[f":(exclude,literal){p}" for p in paths]))
    for name, path in packages.items():
        rows.append(workspace_row(name, root / path, pin=pins.get(path),
                                  staged="yes" if path in staged else "no"))
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())
    return 0


def cmd_status(args) -> int:
    pkg = Package(args.package)
    f = facts(pkg)
    phase, why = resolve_phase(pkg, f)

    if args.json:
        print(json.dumps({**f, "phase": phase, "reason": why}, indent=2))
        return 0

    print(f"package   {pkg.folder}  ({pkg.id})")
    print(f"repo      {pkg.repo}" + ("" if pkg.repo == pkg.origin_slug else f"   [origin says {pkg.origin_slug} -- STALE]"))
    print(f"version   {pkg.version}   {RELEASE_BRANCH}={f['master_version']}   latest tag={changelog.prev_tag(f['tags'], '999.999.999') or '-'}")
    print(f"branch    {f['branch']}   dirty={len(f['dirty'].splitlines())} file(s)")
    print(f"tag       {f['tag_sha'][:9] if f['tag_sha'] else '(none)'}")
    print(f"release   {'draft' if (f['release'] or {}).get('isDraft') else ('published' if f['release'] else '(none)')}")
    if f["release"]:
        print(f"assets    {[a['name'] for a in (f['release'].get('assets') or [])]}")
    print(f"open PR   {f['open_pr']['url'] if f['open_pr'] else '(none)'}")
    if f["open_pr"]:
        print(f"PR notes  {'current' if f['pr_notes_current'] else 'STALE'}")
    print(f"tarball   {'present' if f['tarball_present'] else 'absent'}  {pkg.tarball}")
    print(f"host ptr  {'current' if f['pointer_current'] else 'STALE'}")
    print(f"\nPHASE     {phase}\n          {why}")
    return 0


def cmd_notes_status(args) -> int:
    pkg = Package(args.package)
    f = facts(pkg)
    if not f["open_pr"]:
        print(f"NO_OPEN_PR {pkg.repo} {WORK_BRANCH}->{RELEASE_BRANCH}")
        return 0
    state = "CURRENT" if f["pr_notes_current"] else "STALE"
    print(
        f"{state} PR #{f['open_pr']['number']} body vs "
        f"CHANGELOG [{pkg.version}] at origin/{WORK_BRANCH} {f['develop_tip'][:9]}"
    )
    return 0 if f["pr_notes_current"] else 1


def cmd_sync_pr_body(args) -> int:
    pkg = Package(args.package)
    with Lock(pkg.folder):
        url = sync_pr_body(pkg, facts(pkg))
    print(f"\nPR notes synchronized and verified: {url}")
    return 0


def cmd_preflight(args) -> int:
    pkg = Package(args.package)
    preflight(pkg, facts(pkg), run_tests=args.tests)
    print("\npreflight PASSED")
    return 0


def preflight_pr_revisions(path: pathlib.Path, base_ref: str, event_file: str | None) -> tuple[str, str, dict | None]:
    """Bind the gate to the two commits in the GitHub pull request event."""
    if pathlib.Path(git(path, "rev-parse", "--show-toplevel")).resolve() != path:
        raise Fail(f"preflight-pr requires the package checkout root: {path}")
    base = git(path, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
    head = git(path, "rev-parse", "--verify", "HEAD^{commit}")
    pr = None
    if event_file:
        try:
            event = json.loads(pathlib.Path(event_file).read_text(encoding="utf-8"))
            pr = event["pull_request"]
            event_base = pr["base"]["sha"]
            event_head = pr["head"]["sha"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Fail(f"G17: could not read pull-request revisions from {event_file}: {exc}") from exc
        if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (event_base, event_head)):
            raise Fail("G17: pull-request base and head must be full commit SHAs")
        if base != event_base or head != event_head:
            raise Fail(
                f"G17: checkout has base {base} and head {head}. "
                f"The event requires base {event_base} and head {event_head}."
            )

    for name in ("package.json", "CHANGELOG.md"):
        expected = git(path, "rev-parse", "--verify", f"{head}:{name}")
        actual = git(path, "hash-object", f"--path={name}", "--", name)
        if expected != actual:
            raise Fail(f"G15: working-tree {name} differs from pull-request head {head}")
    return base, head, pr


def cmd_preflight_pr(args) -> int:
    """Package-local gates only, for a CI check on a develop->master PR.

    Runs against a standalone checkout with no host repo, no submodules, no
    GitHub token and no network: everything here is decidable from the package
    directory plus the base ref. That keeps it usable as a required status check
    on a fork or a bare clone. The remote-state gates (G0-G6, G12-G14) belong to
    the local `preflight`, which runs before packing.
    """
    path = pathlib.Path(args.path).resolve()
    base, head, pr = preflight_pr_revisions(path, args.base, args.event)
    manifest_file = path / "package.json"
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
        base_manifest = json.loads(git_bytes(path, "show", f"{base}:package.json").decode("utf-8-sig"))
        pkg_id, version = manifest["name"], manifest["version"]
        base_version = base_manifest["version"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Fail(f"G7: could not read the package versions at head {head} and base {base}: {exc}") from exc
    changelog_file = path / "CHANGELOG.md"
    print(f"preflight-pr: {pkg_id} {version}  (base {base}, head {head})")

    for revision, candidate in (("head", version), ("base", base_version)):
        if not isinstance(candidate, str) or not SEMVER_RE.fullmatch(candidate):
            raise Fail(f"G7: {revision} version {candidate!r} is not bare X.Y.Z")
    ok(f"G7  head {version} and base {base_version} are bare SemVer")

    if not changelog_file.is_file():
        raise Fail(f"G8: no CHANGELOG.md at {path}")

    # G8/G9/D1-D7: exists, unique, first, semver-max, non-empty, clean boundary.
    section = changelog.section_for(changelog_file, version, require_newest=True)
    ok(f"G8  package.json {version} == CHANGELOG heading at line {section['line']}")
    ok("G9  CHANGELOG section is the newest and the highest")

    try:
        changelog.validate_release_date(section["date"])
    except changelog.ChangelogError as exc:
        raise Fail(f"G10: {exc}") from exc
    ok(f"G10 CHANGELOG date {section['date']} is valid in UTC")

    # G28 -- the same check the tarball gets, but against the checkout, so CI fails
    # the PR instead of the packer failing later. In CI this is only meaningful when
    # the workflow checks out with `lfs: true`; it then doubles as proof that the
    # objects are actually FETCHABLE from the remote, which is the failure mode that
    # bit uiservice (published 1.2.1 had real content, the working tree had stubs).
    pointers = lfs_pointers_in_tree(path)
    if pointers:
        raise Fail(
            f"G28: {len(pointers)} unresolved git-lfs pointer(s) in the checkout: "
            f"{pointers[:5]}. These would be packed verbatim, shipping ~130-byte stubs "
            f"instead of real content. In CI, check out with `lfs: true`; locally run "
            f"`git lfs fetch origin <branch> && git lfs checkout`."
        )
    ok("G28 no unresolved git-lfs pointers")

    changed = {
        os.fsdecode(name)
        for name in git_bytes(path, "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}", "--").split(b"\0")
        if name
    }
    note(f"PR diff contains {len(changed)} changed paths")

    # Not every develop->master PR is a release. A CI- or docs-only PR leaves the
    # version untouched, and holding it to the release gates would fail it for the
    # wrong reason. Verify the invariants that still apply instead, so this stays
    # usable as a required status check on ANY PR into master.
    if version == base_version:
        note(f"not a release PR: version stays at {version}")
        if "CHANGELOG.md" in changed:
            raise Fail(
                f"G15: this PR edits CHANGELOG.md but does not bump the version "
                f"(still {version}). Either bump it, or drop the CHANGELOG edit -- a "
                f"published section must not change after the fact."
            )
        ok("G15 CHANGELOG.md untouched, consistent with an unchanged version")
        print(f"\npreflight-pr PASSED for {pkg_id} {version} (non-release PR)")
        return 0

    if changelog.semver(version) <= changelog.semver(base_version):
        raise Fail(f"G11: version {version} must advance past base version {base_version}")
    ok(f"G11 {version} advances past base version {base_version}")

    missing = [n for n in ("package.json", "CHANGELOG.md") if n not in changed]
    if missing:
        raise Fail(
            f"G15: this PR bumps the version but does not touch {missing}. A release "
            f"PR must bump the version and add a CHANGELOG section."
        )
    ok("G15 diff touches package.json and CHANGELOG.md")

    if pr is None:
        raise Fail("G17: a version-changing pull request requires --event to verify the PR revisions")
    print(f"\npreflight-pr PASSED for {pkg_id} {version}")
    return 0


def pack_from_ref(pkg: Package, ref: str) -> str:
    """Point the packer at a detached worktree of `ref`. Returns its resolved sha.

    Needed after a merge when develop has already moved on: the artifact must
    reproduce the commit that was actually merged (G32b), not the branch tip. A
    worktree leaves the real working tree untouched, so G25 still holds.
    """
    resolved = git(pkg.path, "rev-parse", f"{ref}^{{commit}}")
    wt = CACHE / "worktrees" / pkg.folder

    git(pkg.path, "worktree", "prune")
    if wt.exists():
        git(pkg.path, "worktree", "remove", "--force", str(wt), check=False)
        shutil.rmtree(wt, ignore_errors=True)
    wt.parent.mkdir(parents=True, exist_ok=True)
    git(pkg.path, "worktree", "add", "--detach", str(wt), resolved)

    # A worktree checkout does not always smudge LFS content; G28 would then fail
    # on pointer stubs that are merely un-materialised rather than missing.
    git(wt, "lfs", "checkout", check=False)

    pkg.source_path = wt
    note(f"packing from detached worktree at {resolved[:9]}")
    return resolved


def cmd_pack(args) -> int:
    pkg = Package(args.package)
    with Lock(pkg.folder):
        f = facts(pkg)

        if args.ref:
            head = pack_from_ref(pkg, args.ref)
            before_pkg = f["dirty"]
            before_host = run(["git", "-C", str(pkg.host), "status", "--porcelain"])
            try:
                tgz, tier = pack(pkg, args.tier)
                ok(f"packed via tier {tier}: {tgz.name}")
                info = verify_tarball(tgz, pkg.id, pkg.version, tier=tier, head_sha=head)
                ok(f"G20-G28 passed: {info['files']} files, sha256:{info['sha256'][:16]}...")
                if info["attestation"]:
                    att = info["attestation"]
                    ok(f"G26 attested as org {att.get('ownerOrgId')} ({att.get('ownerOrgName')})")
                diff_previous(pkg, tgz, changelog.prev_tag(f["tags"], pkg.version))
            finally:
                git(pkg.path, "worktree", "remove", "--force", str(pkg.source_path), check=False)
                shutil.rmtree(pkg.source_path, ignore_errors=True)
                git(pkg.path, "worktree", "prune")
            after_pkg = git(pkg.path, "status", "--porcelain")
            after_host = run(["git", "-C", str(pkg.host), "status", "--porcelain"])
            assert_pack_side_effects(
                pkg, before_pkg, after_pkg, before_host, after_host, isolated=True
            )
            ok("G25 no working-tree side effects")
            print(f"\ntarball: {tgz}")
            return 0

        # The tarball is built from the WORKING TREE, not from a git ref, so a dirty
        # or untracked file ships to consumers and is unreproducible from git. This
        # is not merely preflight's G3: packing must enforce it independently, because
        # `pack` is reachable without `preflight`. Caught in the wild -- 7 untracked
        # WIP files under uiservice Samples~/UrpRendering/ were packed into a tarball.
        if f["dirty"]:
            raise Fail(
                f"G3: {len(f['dirty'].splitlines())} uncommitted/untracked path(s) in "
                f"{pkg.folder}. The tarball is built from the working tree, so this "
                f"content would ship to consumers without existing in git.\n"
                f"{f['dirty']}\n"
                f"  Commit it, stash it, or remove it -- there is deliberately no override."
            )

        # Local HEAD is what gets packed; assert it matches what is pushed, so the
        # artifact corresponds to a commit others can actually fetch.
        local_head = git(pkg.path, "rev-parse", "HEAD")
        if local_head != f["develop_tip"]:
            raise Fail(
                f"G4: HEAD {local_head[:9]} != origin/{WORK_BRANCH} "
                f"{f['develop_tip'][:9]}. Push or pull before packing, or the tarball's "
                f"repository.revision will point at a commit that is not on the remote."
            )

        head = local_head
        before_pkg, before_host = f["dirty"], run(["git", "-C", str(pkg.host), "status", "--porcelain"])

        tgz, tier = pack(pkg, args.tier)
        ok(f"packed via tier {tier}: {tgz.name}")

        info = verify_tarball(tgz, pkg.id, pkg.version, tier=tier, head_sha=head)
        ok(f"G20-G27 passed: {info['files']} files, sha256:{info['sha256'][:16]}...")
        if info["attestation"]:
            att = info["attestation"]
            ok(f"G26 attested as org {att.get('ownerOrgId')} ({att.get('ownerOrgName')})")

        diff_previous(pkg, tgz, changelog.prev_tag(f["tags"], pkg.version))

        # G25 -- packing must not touch either working tree.
        after_pkg = git(pkg.path, "status", "--porcelain")
        after_host = run(["git", "-C", str(pkg.host), "status", "--porcelain"])
        assert_pack_side_effects(
            pkg, before_pkg, after_pkg, before_host, after_host, isolated=False
        )
        ok("G25 no working-tree side effects")
        print(f"\ntarball: {tgz}")
    return 0


def cmd_verify_tarball(args) -> int:
    info = verify_tarball(
        pathlib.Path(args.tarball), args.id, args.version,
        tier=args.tier, head_sha=args.head_sha,
    )
    print(json.dumps(info, indent=2))
    return 0


def cmd_open_pr(args) -> int:
    pkg = Package(args.package)
    with Lock(pkg.folder):
        f = facts(pkg)
        preflight(pkg, f)
        if not pkg.tarball.is_file():
            raise Fail(f"no verified tarball at {pkg.tarball}. Run `pack {pkg.folder}` first.")
        url = open_pr(pkg, f)
        print(f"\nPR opened: {url}")
        print("Maintainer merge commit required. For authorized completion:")
        print(f"release.py complete {pkg.folder} --wait-for-merge {f['develop_tip']}")
    return 0


def cmd_tag(args) -> int:
    pkg = Package(args.package)
    with Lock(pkg.folder):
        f = facts(pkg)
        phase, why = resolve_phase(pkg, f)
        if phase != "P3_TAG":
            raise Fail(f"refusing to tag: phase is {phase} ({why})")
        merge_sha = find_merge_commit(pkg, f)
        create_tag(pkg, merge_sha)
        print(f"\ntagged {pkg.version} -> {merge_sha[:9]}")
    return 0


def cmd_publish(args) -> int:
    pkg = Package(args.package)
    with Lock(pkg.folder):
        f = facts(pkg)
        phase, why = resolve_phase(pkg, f)
        if phase not in ("P4_RELEASE", "P4b_PUBLISH_DRAFT"):
            raise Fail(f"refusing to publish: phase is {phase} ({why})")
        url = publish_release(pkg, f)
        print(f"\nreleased: {url}")
    return 0


def run_driver(arguments: list[str], env: dict | None = None) -> None:
    proc = subprocess.run(
        [sys.executable, str(pathlib.Path(__file__).resolve()), *arguments],
        env=env,
    )
    if proc.returncode != 0:
        raise Fail(f"release subcommand failed ({proc.returncode}): {' '.join(arguments)}")


def completion_action(phase: str, tarball_present: bool) -> str:
    if phase in ("P3_TAG", "P4_RELEASE", "P4b_PUBLISH_DRAFT") and not tarball_present:
        return "pack"
    return {
        "P3_TAG": "tag",
        "P4_RELEASE": "publish",
        "P4b_PUBLISH_DRAFT": "publish",
        "P6_HOST_BUMP": "bump-host",
        "P7_DONE": "done",
    }.get(phase, "halt")


def wait_for_merge(pkg, expected):
    """Wait for the approved release head, never merge it or follow a replacement."""
    if not re.fullmatch("[0-9a-f]{40}", expected):
        raise Fail("Expected a full approved develop commit SHA")
    deadline = time.monotonic() + 3600
    number = None
    while True:
        f = facts(pkg)
        phase, why = resolve_phase(pkg, f)
        if f["release_source"] == expected:
            merge = find_merge_commit(pkg, f)
            if any(not pr["isCrossRepository"] and pr["headRefOid"] == expected
                   and (number is None or pr["number"] == number)
                   and (pr.get("mergeCommit") or {}).get("oid") == merge for pr in f["merged_prs"]):
                return
            raise Fail("No matching merged release PR")
        pr = f["open_pr"]
        if (phase != "P2_AWAIT_MERGE" or not pr or pr["isCrossRepository"]
                or pr["headRefOid"] != expected or f["develop_tip"] != expected
                or (number and number != pr["number"])):
            raise Fail(f"Release PR no longer matches approved head: {why}")
        if time.monotonic() >= deadline:
            raise Fail(f"Still waiting for {pr['url']}; resume with the same approved SHA")
        if not number:
            number = pr["number"]
            note(f"Waiting for maintainer merge: {pr['url']}")
        time.sleep(60)


def cmd_complete(args) -> int:
    """Resume the safe post-merge sequence until the release is complete."""
    pkg = Package(args.package)
    env = dict(os.environ)
    if args.allow_removals:
        env["RELEASE_ALLOW_REMOVALS"] = "1"

    expected = getattr(args, "wait_for_merge", None)
    if expected:
        wait_for_merge(pkg, expected)
        env["RELEASE_APPROVED_HEAD"] = expected
    while True:
        f = facts(pkg)
        if expected and f["release_source"] != expected:
            raise Fail("Release source changed during completion")
        phase, why = resolve_phase(pkg, f)
        action = completion_action(phase, f["tarball_present"])
        note(f"{phase}: {why}")
        if action == "halt":
            raise Fail(
                f"complete is post-merge only; current phase is {phase} ({why}). "
                "Use prepare/open-pr and wait for the merge first."
            )
        if action == "done":
            print(f"release complete: {pkg.id} {pkg.version}")
            return 0
        if action == "pack":
            find_merge_commit(pkg, f)
            parents = git(
                pkg.path, "rev-list", "--parents", "-n1", f"origin/{RELEASE_BRANCH}"
            ).split()
            command = ["pack", pkg.folder, "--ref", parents[2]]
            if args.tier:
                command += ["--tier", str(args.tier)]
            run_driver(command, env=env)
        elif action == "tag":
            run_driver(["tag", pkg.folder], env=env)
        elif action == "publish":
            find_merge_commit(pkg, f)
            run_driver(["publish", pkg.folder], env=env)
        elif action == "bump-host":
            run_driver(["bump-host", pkg.folder], env=env)
            if resolve_phase(pkg, facts(pkg))[0] != "P7_DONE":
                note("Host pin pending. Resume complete after the host PR lands.")
                return 2


def release_asset(workdir: pathlib.Path, download) -> pathlib.Path | None:
    """Fetch once, then read locally. A published asset for a tag is immutable, so re-downloading
    it on every sweep is a network round trip for bytes already on disk. Delete the directory to
    force a refetch."""
    workdir.mkdir(parents=True, exist_ok=True)
    found = sorted(workdir.glob("*.tgz"))
    if not found:
        download()
        found = sorted(workdir.glob("*.tgz"))
    return found[0] if found else None


TOOLING_REF_LINE = re.compile(
    r"^\s*- uses: &checks CoderGamester/Frameworks/\.github/actions/package-check@([0-9a-f]{40})\s*$",
    re.MULTILINE,
)


def proven_tooling_refs(runs: dict, workflow_at, jobs_at) -> set[str]:
    """Collect pins only from runs whose preflight job actually passed."""
    refs: set[str] = set()
    for entry in runs.get("workflow_runs", []):
        run_id = entry.get("id")
        attempt = entry.get("run_attempt")
        head = entry.get("head_sha")
        if entry.get("conclusion") != "success" or not run_id or not attempt or not head:
            continue
        match = TOOLING_REF_LINE.search(workflow_at(head) or "")
        if not match or match[1] in refs:
            continue
        jobs = jobs_at(run_id, attempt).get("jobs", [])
        if any(job.get("name") == "preflight" and job.get("conclusion") == "success" for job in jobs):
            refs.add(match[1])
    return refs


def preflight_job_results(repository: str, run_id: int, attempt: int) -> dict:
    """Get jobs for the exact run attempt that supplied the workflow head."""
    raw = gh(["api", f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs"], check=False)
    try:
        result = json.loads(raw)
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


def assert_fan_out_proven(targets: list[str], tooling_ref: str, proven: set[str]) -> None:
    """G18. A workflow installed into six repositories before one has run it is six untested copies."""
    if len(targets) > 1 and tooling_ref not in proven:
        raise Fail(
            f"G18: installing release-preflight into {len(targets)} packages requires one green "
            f"`release-preflight` run pinned to tooling ref {tooling_ref[:12]} in a package "
            "repository. Install into one package, verify its workflow PR, then "
            "fan out. A single-package install is always allowed and is the deliberate override."
        )


def cmd_install_preflight(args) -> int:
    """Copy the release-preflight workflow into a package repo and commit it.

    Each package intentionally tracks the workflow while listing `.github/` in
    `.gitignore`, which Unity's packer uses to exclude CI files from the tarball.
    """
    template = pathlib.Path(__file__).resolve().parent.parent / "workflows/release-preflight.yml"
    tooling_paths = [
        ".github/actions/package-check",
        "Tools",
        ".agents/skills/unity-package-release/scripts/release.py",
        ".agents/skills/unity-package-release/scripts/changelog.py",
        ".agents/skills/unity-package-release/workflows/release-preflight.yml",
    ]
    tooling_dirty = run([
        "git", "-C", str(host_root()), "status", "--porcelain", "--", *tooling_paths,
    ])
    if tooling_dirty:
        raise Fail(
            "install-preflight requires committed host tooling so package workflows can "
            f"pin an immutable implementation:\n{tooling_dirty}"
        )
    tooling_ref = run(["git", "-C", str(host_root()), "rev-parse", "HEAD"])
    template_body = template.read_text()
    if template_body.count("__FRAMEWORKS_TOOLING_REF__") != 1:
        raise Fail("release-preflight template must contain exactly one tooling-ref placeholder")
    body = template_body.replace("__FRAMEWORKS_TOOLING_REF__", tooling_ref)

    targets = list(args.packages or ALL_PACKAGES)
    if len(targets) > 1:
        proven: set[str] = set()
        for probe_name in ALL_PACKAGES:
            probe = Package(probe_name)
            raw = gh(["api", f"repos/{probe.repo}/actions/workflows/release-preflight.yml/runs"
                             "?status=success&per_page=10"], check=False)
            try:
                runs = json.loads(raw) if raw else {}
            except ValueError:
                runs = {}
            proven |= proven_tooling_refs(
                runs,
                lambda sha, owner=probe: git(
                    owner.path, "show", f"{sha}:.github/workflows/release-preflight.yml", check=False
                ),
                lambda run_id, attempt, owner=probe: preflight_job_results(owner.repo, run_id, attempt),
            )
        assert_fan_out_proven(targets, tooling_ref, proven)
        ok(f"G18 tooling ref {tooling_ref[:12]} has a green release-preflight run")

    for name in targets:
        pkg = Package(name)
        dest = pkg.path / ".github/workflows/release-preflight.yml"

        path = ".github/workflows/release-preflight.yml"
        check_origin(pkg.path, pkg.repo)
        base = fetch_develop(pkg.path)
        revision = "HEAD" if args.no_push else base
        if git(pkg.path, "ls-tree", "--name-only", revision, "--", ".github/workflows/package-guardrails.yml"):
            raise Fail(f"{pkg.folder}: merge the combined workflow PR first to avoid duplicate Package guardrails jobs")
        committed = git(pkg.path, "show", f"{revision}:{path}", check=False)
        dirty = git(pkg.path, "status", "--porcelain")
        if committed.rstrip("\n") == body.rstrip("\n") and not (args.no_push and dirty):
            note(f"{pkg.folder}: already up to date")
            continue
        if dirty:
            raise Fail(f"{pkg.folder} is dirty; refusing to install preflight")

        title = "Update package checks"
        if args.no_push:
            if git(pkg.path, "rev-parse", "HEAD") != base or dest.is_symlink():
                raise Fail(f"{pkg.folder}: expected a clean checkout of origin/{WORK_BRANCH}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(body)
            git(pkg.path, "add", "-f", "--", path)
            env = dict(os.environ, GIT_AUTHOR_NAME=GIT_NAME, GIT_COMMITTER_NAME=GIT_NAME,
                       GIT_AUTHOR_EMAIL=GIT_EMAIL, GIT_COMMITTER_EMAIL=GIT_EMAIL)
            run(["git", "commit", "-m", title, "--", path], cwd=pkg.path, env=env)
            ok(f"{pkg.folder}: installed locally")
            continue

        with tempfile.TemporaryDirectory() as scratch:
            workflow = pathlib.Path(scratch) / dest.name
            workflow.write_text(body)
            blob = git(pkg.path, "hash-object", "-w", str(workflow))
        url = propose_change(pkg.path, pkg.repo, base, f"release/preflight-{tooling_ref[:12]}",
                             title, {path: ("100644", blob)})
        print(f"{pkg.folder}: {url}")
    return 0


def cmd_reattest(args) -> int:
    """Rebuild a PUBLISHED release's tarball so it is attested to the right org.

    This REPLACES a published asset. It is not a byte-identical repair: tar mtimes
    and the tar owner name come from the packing machine, so anyone who pinned the
    old sha256 will see a different digest. Faithfulness is maximised by packing
    from the same commit the original was packed from -- the tag's develop-side
    parent -- and the result is diffed against the published artifact before
    anything is replaced.
    """
    pkg = Package(args.package)
    tag = args.tag

    if tag not in pkg.remote_tags():
        raise Fail(f"tag {tag} does not exist on {pkg.repo}")

    parts = git(pkg.path, "rev-list", "--parents", "-n1", tag).split()
    source_ref = parts[2] if len(parts) == 3 else parts[0]

    work = CACHE / "reattest" / pkg.folder / tag
    shutil.rmtree(work, ignore_errors=True)
    (work / "old").mkdir(parents=True)

    gh(["release", "download", tag, "--repo", pkg.repo, "--pattern", "*.tgz",
        "--dir", str(work / "old")], check=False)
    old = sorted((work / "old").glob("*.tgz"))
    if not old:
        raise Fail(f"release {tag} has no .tgz asset to replace")
    old_tgz = old[0]
    old_att = read_attestation(old_tgz)
    with tarfile.open(old_tgz, "r:gz") as tf:
        old_names = {n.removeprefix("package/") for n in tf.getnames()} - {".attestation.p7m"}
        fh = tf.extractfile("package/package.json")
        old_rev = ((json.loads(fh.read()).get("repository") or {}).get("revision")) if fh else None

    print(f"  published : {old_tgz.name}  org={(old_att or {}).get('ownerOrgName', '-')}  rev={(old_rev or '-')[:9]}")

    resolved = pack_from_ref(pkg, source_ref)
    try:
        manifest = json.loads((pkg.source_path / "package.json").read_text(encoding="utf-8-sig"))
        if manifest.get("version") != tag:
            raise Fail(
                f"the commit for {tag} declares version {manifest.get('version')!r}; "
                f"refusing to re-attest a mismatched source."
            )
        tgz, tier = pack(pkg, 1, out=work / "new")
        info = verify_tarball(tgz, pkg.id, tag, tier=1, head_sha=resolved)
        att = info["attestation"] or {}
        ok(f"repacked {tgz.name}: org={att.get('ownerOrgName')} ({att.get('ownerOrgId')})")

        with tarfile.open(tgz, "r:gz") as tf:
            new_names = {n.removeprefix("package/") for n in tf.getnames()} - {".attestation.p7m"}

        # Faithfulness report -- the operator sees exactly what changes.
        if old_rev and info["revision"] != old_rev:
            warn(f"revision differs: published {old_rev[:9]} -> new {(info['revision'] or '-')[:9]}")
        else:
            ok(f"revision preserved: {(info['revision'] or '-')[:9]}")
        removed, added = sorted(old_names - new_names), sorted(new_names - old_names)
        if removed:
            raise Fail(f"repack LOSES {len(removed)} file(s) vs the published asset: {removed[:8]}")
        if added:
            warn(f"repack adds {len(added)} file(s) vs the published asset: {added[:8]}")
        else:
            ok(f"file list identical to the published asset ({len(new_names)} entries)")

        if not args.yes:
            note("dry run -- pass --yes to replace the published asset")
            return 0

        assert_identity()
        gh(["release", "delete-asset", tag, old_tgz.name, "--repo", pkg.repo, "--yes"])
        gh(["release", "upload", tag, str(tgz), "--repo", pkg.repo])

        rel = json.loads(gh(["release", "view", tag, "--repo", pkg.repo, "--json", "assets"]))
        names = [a["name"] for a in rel.get("assets") or []]
        want = f"{pkg.id}-{tag}.tgz"
        if names != [want]:
            raise Fail(f"after replacement the release has assets {names}, expected ['{want}']")
        got = (rel["assets"][0].get("digest") or "").removeprefix("sha256:")
        if got and got != info["sha256"]:
            raise Fail(f"digest mismatch after upload: {got[:16]} != {info['sha256'][:16]}")
        ok(f"replaced: {want} sha256:{info['sha256'][:16]}...")
        return 0
    finally:
        git(pkg.path, "worktree", "remove", "--force", str(pkg.source_path), check=False)
        shutil.rmtree(pkg.source_path, ignore_errors=True)
        git(pkg.path, "worktree", "prune")


def cmd_bump_host(args) -> int:
    bump_host(args.packages or ALL_PACKAGES)
    return 0


def cmd_audit(args) -> int:
    return audit(args.packages or ALL_PACKAGES, args.limit)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="release.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("workspace", help="Show local checkouts without fetching").set_defaults(fn=cmd_workspace)
    p = sub.add_parser("prepare")
    p.add_argument("package")
    p.add_argument("version")
    p.add_argument("date", nargs="?", metavar="YYYY-MM-DD",
                   help="Defaults to the existing candidate date or today in UTC")
    p.add_argument("--body-file")
    p.set_defaults(fn=cmd_prepare)
    p = sub.add_parser("status"); p.add_argument("package"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("notes-status"); p.add_argument("package"); p.set_defaults(fn=cmd_notes_status)
    p = sub.add_parser("sync-pr-body"); p.add_argument("package"); p.set_defaults(fn=cmd_sync_pr_body)
    p = sub.add_parser("preflight"); p.add_argument("package"); p.add_argument("--tests", action="store_true"); p.set_defaults(fn=cmd_preflight)
    p = sub.add_parser("preflight-pr")
    p.add_argument("--path", default=".", help="package directory (standalone checkout)")
    p.add_argument("--base", default="origin/master", help="base ref of the PR")
    p.add_argument("--event", help="GitHub pull_request event JSON (required for release PRs)")
    p.set_defaults(fn=cmd_preflight_pr)
    p = sub.add_parser("pack")
    p.add_argument("package")
    p.add_argument("--tier", type=int, choices=[1, 2, 3])
    p.add_argument("--ref", help="pack a specific commit via a detached worktree "
                                 "(post-merge repack when develop has moved on)")
    p.set_defaults(fn=cmd_pack)
    p = sub.add_parser("verify-tarball")
    p.add_argument("tarball"); p.add_argument("id"); p.add_argument("version")
    p.add_argument("--tier", type=int, choices=[1, 2, 3]); p.add_argument("--head-sha")
    p.set_defaults(fn=cmd_verify_tarball)
    p = sub.add_parser("open-pr"); p.add_argument("package"); p.set_defaults(fn=cmd_open_pr)
    p = sub.add_parser("tag"); p.add_argument("package"); p.set_defaults(fn=cmd_tag)
    p = sub.add_parser("publish"); p.add_argument("package"); p.set_defaults(fn=cmd_publish)
    p = sub.add_parser("complete")
    p.add_argument("package")
    p.add_argument("--tier", type=int, choices=[1, 2, 3])
    p.add_argument("--allow-removals", action="store_true")
    p.add_argument("--wait-for-merge", metavar="APPROVED_SHA", help="Wait up to one hour for this exact release head")
    p.set_defaults(fn=cmd_complete)
    p = sub.add_parser("install-preflight")
    p.add_argument("packages", nargs="*")
    p.add_argument("--no-push", action="store_true")
    p.set_defaults(fn=cmd_install_preflight)
    p = sub.add_parser("reattest")
    p.add_argument("package")
    p.add_argument("tag")
    p.add_argument("--yes", action="store_true", help="actually replace the published asset")
    p.set_defaults(fn=cmd_reattest)
    p = sub.add_parser("bump-host"); p.add_argument("packages", nargs="*"); p.set_defaults(fn=cmd_bump_host)
    p = sub.add_parser("audit"); p.add_argument("packages", nargs="*"); p.add_argument("--limit", type=int); p.set_defaults(fn=cmd_audit)

    args = parser.parse_args(argv[1:])
    try:
        return args.fn(args)
    except Fail as exc:
        print(f"\nFATAL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
