#!/usr/bin/env python3
"""Refuse a package commit that leaves more than one pending CHANGELOG section.

`AGENTS.md` says to follow the package's existing unpublished section, and the release skill says to
merge `Unreleased` into it rather than cutting another version. Both were in force when a session cut
0.7.4 above an unreleased 0.7.3 anyway, and the user had to catch it. The release-time gates cannot:
`preflight-pr` accepts a two-pending shape as long as `package.json` matches the top heading, and by
then the commit has already landed. This runs before git does.

    python3 Tools/check-package-version.py --check Packages/com.gamelovers.services   # judge a package
    python3 Tools/check-package-version.py --self-test                                # fixtures
    python3 Tools/check-package-version.py gate-commit                                # PreToolUse hook

Ships in shadow mode: it reports and denies nothing until `FRAMEWORKS_HOOK_PREDICATES=enforce`.
A `package-version-gate.disabled` marker beside the roster state stops it mid-session.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile
from typing import NamedTuple

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent /
                       ".agents/skills/unity-package-release/scripts"))
import changelog  # noqa: E402

MODE_DEFAULT = "shadow"
MODES = ("enforce", "shadow", "off")
DISABLED_MARKER = "package-version-gate.disabled"
PACKAGE_FILES = ("CHANGELOG.md", "package.json")
LONG_VALUE_OPTIONS = {
    "--message", "--file", "--reuse-message", "--reedit-message", "--template",
    "--author", "--date", "--cleanup", "--squash", "--trailer",
}
LONG_FLAGS = {
    "--quiet", "--verbose", "--signoff", "--no-signoff", "--edit", "--no-edit",
    "--verify", "--no-verify", "--amend", "--allow-empty", "--allow-empty-message",
    "--gpg-sign", "--no-gpg-sign", "--status", "--no-status", "--reset-author",
    "--no-post-rewrite",
}


class Commit(NamedTuple):
    directory: str
    selection: str
    paths: tuple[str, ...]


def command_segments(command: str) -> list[list[str]]:
    """Read literal shell arguments for a direct command, optionally preceded by cd &&."""
    segments = []
    chunk = []
    quote = None
    escaped = False
    command = command.strip()
    index = 0
    while index < len(command):
        char = command[index]
        if escaped:
            escaped = False
        elif quote == "'":
            if char == "'":
                quote = None
        elif char == "\\":
            following = command[index + 1:index + 2]
            if following == "\n" or (quote == '"' and following in ("$", "`")):
                return []
            escaped = True
        elif quote == '"':
            if char == '"':
                quote = None
            elif char in "$`":
                return []
        elif char in "'\"":
            quote = char
        elif command.startswith("&&", index):
            segments.append("".join(chunk))
            chunk.clear()
            index += 2
            continue
        elif char in "$`;&|\n<>(){}*?[]~#":
            return []
        chunk.append(char)
        index += 1
    if escaped or quote or len(segments) > 1:
        return []
    segments.append("".join(chunk))
    try:
        return [shlex.split(segment) for segment in segments]
    except ValueError:
        return []


def commit_paths(tokens: list[str]) -> tuple[str, tuple[str, ...]] | None:
    """Parse only options whose effect on the candidate tree is known."""
    paths = []
    selection = "index"
    only = False
    allows_no_paths = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            paths.extend(tokens[index:])
            break
        if token in ("-a", "--all"):
            selection = "all"
        elif token in ("-o", "--only"):
            only = True
        elif token in ("--amend", "--allow-empty"):
            allows_no_paths = True
        elif token.startswith("--"):
            name, equals, _ = token.partition("=")
            if name in LONG_VALUE_OPTIONS:
                if not equals:
                    if index == len(tokens):
                        return None
                    index += 1
            elif name not in LONG_FLAGS or (equals and name != "--gpg-sign"):
                return None
        elif token.startswith("-") and token != "-":
            for offset, option in enumerate(token[1:], 2):
                if option in "mFCct":
                    if offset == len(token):
                        if index == len(tokens):
                            return None
                        index += 1
                    break
                if option == "S":
                    break
                if option == "a":
                    selection = "all"
                elif option == "o":
                    only = True
                elif option not in "qvsen":
                    return None
        else:
            paths.append(token)
    if selection == "all" and (paths or only):
        return None
    if paths:
        return "paths", tuple(paths)
    if only:
        # --only without a pathspec can amend or make an empty commit from HEAD.
        return ("head", ()) if allows_no_paths else None
    return selection, ()


def commit_invocation(command: str, cwd: str) -> Commit | None:
    segments = command_segments(command)
    if not segments:
        return None
    directory = cwd
    if len(segments) == 2:
        cd = segments.pop(0)
        if len(cd) != 2 or cd[0] != "cd" or cd[1].startswith("-") or not cd[1]:
            return None
        if os.environ.get("CDPATH") and not os.path.isabs(cd[1]):
            return None
        directory = os.path.join(directory, cd[1])

    tokens = segments[0]
    if not tokens or tokens[0] != "git":
        return None
    index = 1
    while index < len(tokens):
        if tokens[index] == "-C" and index + 1 < len(tokens):
            directory = os.path.join(directory, tokens[index + 1])
            index += 2
        elif tokens[index] == "--no-pager":
            index += 1
        else:
            break
    if index == len(tokens) or tokens[index] != "commit":
        return None
    options = commit_paths(tokens[index + 1:])
    if options is None:
        return None
    return Commit(directory, *options)


def commit_directories(command: str, cwd: str) -> list[str]:
    invocation = commit_invocation(command, cwd)
    return [invocation.directory] if invocation else []


def package_root(directory: str) -> pathlib.Path | None:
    """The package repository this directory sits in, or None when it is not one."""
    top = run_git(["-C", directory, "rev-parse", "--show-toplevel"])
    if not top:
        return None
    path = pathlib.Path(top)
    if path.parent.name != "Packages":
        return None
    return path


def run_git(args: list[str]) -> str:
    try:
        done = subprocess.run(["git", *args], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def pending_names(changelog_path: pathlib.Path, highest: tuple | None) -> list[str]:
    """Unreleased, plus every versioned heading above the highest published tag."""
    names: list[str] = []
    text = changelog_path.read_text(encoding="utf-8", errors="replace")
    if changelog.UNRELEASED.search(text):
        names.append("Unreleased")
    for section in changelog.sections(changelog_path):
        parsed = changelog.semver(section["version"])
        # With no tags at all, "published" is undecidable, so only the version check applies.
        if parsed and highest and parsed > highest:
            names.append(section["version"])
    return names


def evaluate(package: pathlib.Path, changelog_path: pathlib.Path, package_json: pathlib.Path,
             where: str) -> list[str]:
    problems: list[str] = []
    tags = [parsed for tag in run_git(["-C", str(package), "tag", "--list"]).splitlines()
            if (parsed := changelog.semver(tag.strip()))]
    highest = max(tags) if tags else None
    pending = pending_names(changelog_path, highest)
    if len(pending) > 1:
        versioned = [name for name in pending if name != "Unreleased"]
        target = min(versioned, key=lambda v: changelog.semver(v)) if versioned else pending[-1]
        extras = ", ".join(name for name in pending if name != target)
        problems.append(
            f"{package.name} ({where}): CHANGELOG.md has {len(pending)} pending sections "
            f"({', '.join(pending)}). Fold {extras} into ## [{target}], the existing unpublished "
            "section, before committing. AGENTS.md Releases and unity-package-release Step 0 both "
            "say to merge rather than cut another version."
        )
    try:
        declared = json.loads(package_json.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return problems
    heads = changelog.sections(changelog_path)
    if heads and declared and declared != heads[0]["version"]:
        problems.append(
            f"{package.name} ({where}): package.json is {declared} but the top CHANGELOG heading is "
            f"## [{heads[0]['version']}]; they must agree. `release.py prepare` is the sanctioned bump."
        )
    return problems


def problems_for(package: pathlib.Path) -> list[str]:
    """Judge the working tree and the index: a pathspec commit takes one, a bare commit the other."""
    found = evaluate(package, package / "CHANGELOG.md", package / "package.json", "working tree")
    with tempfile.TemporaryDirectory() as scratch:
        staged = pathlib.Path(scratch)
        wrote = True
        for name in ("CHANGELOG.md", "package.json"):
            blob = run_git(["-C", str(package), "show", f":{name}"])
            if not blob:
                wrote = False
                break
            (staged / name).write_text(blob + "\n", encoding="utf-8")
        if wrote:
            for problem in evaluate(package, staged / "CHANGELOG.md", staged / "package.json", "index"):
                if problem.replace("(index)", "(working tree)") not in found:
                    found.append(problem)
    return found


def candidate_git(directory: str | pathlib.Path, *args: str) -> bytes | None:
    """Only invoke Git read operations and keep its success separate from empty output."""
    try:
        done = subprocess.run(
            ["git", "-C", str(directory), *args], capture_output=True, timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def candidate_worktree(package: pathlib.Path, path: str) -> bytes | None:
    attributes = candidate_git(package, "check-attr", "-z", "filter", "working-tree-encoding", "ident", "--", path)
    if attributes is None or any(value not in (b"unspecified", b"unset")
                                 for value in attributes.split(b"\0")[2::3]):
        return None
    file = package / path
    if file.is_symlink() or not file.is_file():
        return None
    try:
        return file.read_bytes()
    except OSError:
        return None


def index_objects(package: pathlib.Path) -> dict[str, str] | None:
    records = candidate_git(package, "ls-files", "--stage", "-z", "--", *PACKAGE_FILES)
    if records is None:
        return None
    entries = {}
    for record in records.split(b"\0"):
        if not record:
            continue
        attributes, name = record.split(b"\t", 1)
        mode, object_id, stage = attributes.split()
        if stage != b"0" or mode not in (b"100644", b"100755"):
            return None
        entries[os.fsdecode(name)] = object_id.decode("ascii")
    return entries


def selected_paths(invocation: Commit, tree: str) -> set[bytes] | None:
    names = candidate_git(
        invocation.directory, "ls-files", f"--with-tree={tree}", "--cached", "--full-name",
        "--error-unmatch", "-v", "-z", "--", *invocation.paths,
    )
    if names is None:
        return None
    policy_paths = {os.fsencode(path) for path in PACKAGE_FILES}
    selected = set()
    for entry in names.split(b"\0"):
        if not entry:
            continue
        status, name = entry.split(b" ", 1)
        if name in policy_paths:
            if status.upper() == b"S":
                return None
            selected.add(name)
    return selected


def commit_problems(package: pathlib.Path, invocation: Commit) -> list[str]:
    """Judge one commit snapshot using the tree Git would use for unselected files."""
    objects = None
    tree = None
    selected: set[bytes] = set()
    if invocation.selection in ("index", "all"):
        objects = index_objects(package)
        if objects is None:
            return []
        if invocation.selection == "all":
            names = candidate_git(package, "diff-files", "--name-only", "--no-renames", "-z", "--", *PACKAGE_FILES)
            if names is None:
                return []
            selected = set(names.split(b"\0"))
    else:
        head = candidate_git(package, "rev-parse", "--verify", "HEAD^{tree}")
        if head is None:
            return []
        tree = head.decode("ascii").strip()
        if invocation.selection == "paths":
            names = selected_paths(invocation, tree)
            if names is None:
                return []
            selected = names

    snapshots = {}
    for name in PACKAGE_FILES:
        if os.fsencode(name) in selected:
            contents = candidate_worktree(package, name)
        elif tree is not None:
            contents = candidate_git(package, "show", f"{tree}:{name}")
        elif objects is not None and name in objects:
            contents = candidate_git(package, "cat-file", "blob", objects[name])
        else:
            return []
        if contents is None:
            return []
        snapshots[name] = contents

    with tempfile.TemporaryDirectory() as scratch:
        candidate = pathlib.Path(scratch)
        for name, contents in snapshots.items():
            (candidate / name).write_bytes(contents)
        location = {"index": "index", "all": "commit -a", "paths": "pathspec commit", "head": "HEAD"}[invocation.selection]
        return evaluate(package, candidate / "CHANGELOG.md", candidate / "package.json", location)


def mode(state_dir: pathlib.Path) -> str:
    if (state_dir / DISABLED_MARKER).exists():
        return "off"
    requested = (os.environ.get("FRAMEWORKS_HOOK_PREDICATES") or "").strip().lower()
    return requested if requested in MODES else MODE_DEFAULT


def state_directory() -> pathlib.Path:
    base = os.environ.get("TMPDIR") or tempfile.gettempdir()
    user = re.sub(r"[^A-Za-z0-9._-]", "_", os.environ.get("USER") or "agent")
    return pathlib.Path(base) / f"agent-roster-{user}"


def deny_output(payload: dict, text: str) -> dict:
    if payload.get("cursor_version"):
        return {"permission": "deny", "agent_message": text,
                "user_message": "Fold the pending CHANGELOG section before committing."}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": text}}


def gate_commit(payload: dict) -> dict | None:
    if mode(state_directory()) != "enforce":
        return None
    tool_input = payload.get("tool_input")
    command = str((tool_input or {}).get("command") or payload.get("command") or "")
    cwd = str(payload.get("cwd") or pathlib.Path.cwd())
    invocation = commit_invocation(command, cwd)
    if invocation is None:
        return None
    package = package_root(invocation.directory)
    if package is None:
        return None
    problems = commit_problems(package, invocation)
    if not problems:
        return None
    marker = state_directory() / DISABLED_MARKER
    text = "\n\n".join(problems + [f"False deny? `touch {marker}` stops this gate; report it so it is fixed."])
    return deny_output(payload, text)


def self_test() -> int:
    import shutil
    failures: list[str] = []

    def package(scratch: pathlib.Path, name: str, entries: list[str], version: str,
                tags: list[str], unreleased: bool) -> pathlib.Path:
        root = scratch / "Packages" / name
        root.mkdir(parents=True)
        subprocess.run(["git", "-C", str(root), "init", "-q", "."], check=True)
        for key, value in (("user.email", "t@example.com"), ("user.name", "t")):
            subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
        body = "# Changelog\n\n"
        if unreleased:
            body += "## [Unreleased]\n\n**Changed**:\n- pending\n\n"
        for entry in entries:
            body += f"## [{entry}] - 2026-01-01\n\n**Changed**:\n- shipped\n\n"
        (root / "CHANGELOG.md").write_text(body, encoding="utf-8")
        (root / "package.json").write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "init"], check=True)
        for tag in tags:
            subprocess.run(["git", "-C", str(root), "tag", tag], check=True)
        return root

    def expect(label: str, root: pathlib.Path, should_fail: bool, needle: str = "") -> None:
        found = problems_for(root)
        if bool(found) != should_fail:
            failures.append(f"{label}: expected {'a problem' if should_fail else 'none'}, got {found}")
        elif needle and not any(needle in problem for problem in found):
            failures.append(f"{label}: expected {needle!r} in {found}")

    with tempfile.TemporaryDirectory() as scratch_name:
        scratch = pathlib.Path(scratch_name)
        # F1 the shape every package is in today.
        expect("F1 Unreleased above a tagged top", package(scratch, "f1", ["0.7.3"], "0.7.3", ["0.7.3"], True), False)
        # F2 the shape the incident produced: a second version cut above an unreleased one.
        expect("F2 two versions above the tag", package(scratch, "f2", ["0.7.4", "0.7.3"], "0.7.4", ["0.7.2"], False),
               True, "Fold 0.7.4 into ## [0.7.3]")
        # F3 Unreleased plus an unreleased version.
        expect("F3 Unreleased above an unreleased version",
               package(scratch, "f3", ["0.7.4", "0.7.3"], "0.7.4", ["0.7.3"], True), True, "Fold Unreleased")
        # F4 a legitimate release cut: one pending version, package.json agreeing.
        expect("F4 a release being cut", package(scratch, "f4", ["0.7.4", "0.7.3"], "0.7.4", ["0.7.3"], False), False)
        # F5 the version and the heading disagreeing.
        expect("F5 package.json disagrees", package(scratch, "f5", ["0.7.3"], "0.7.4", ["0.7.3"], False),
               True, "they must agree")
        # F6 no tags at all: publication is undecidable, so only the version check applies.
        expect("F6 no tags", package(scratch, "f6", ["0.1.0"], "0.1.0", [], False), False)

        # F7 the index and the working tree disagreeing: a bare commit records the index.
        split = package(scratch, "f7", ["0.7.3"], "0.7.3", ["0.7.3"], True)
        text = (split / "CHANGELOG.md").read_text(encoding="utf-8")
        (split / "CHANGELOG.md").write_text(text.replace("## [Unreleased]", "## [0.7.5] - 2026-02-02"), encoding="utf-8")
        subprocess.run(["git", "-C", str(split), "add", "CHANGELOG.md"], check=True)
        (split / "CHANGELOG.md").write_text(text, encoding="utf-8")
        found = problems_for(split)
        if not any("(index)" in problem for problem in found):
            failures.append(f"F7 index/tree split: the staged shape was not judged, got {found}")

        # F8 command parsing.
        cases = [
            ("git -C Packages/x commit -m m", "/repo", ["/repo/Packages/x"]),
            ("cd Packages/x && git commit -m m", "/repo", ["/repo/Packages/x"]),
            ("rg \"git commit\" .", "/repo", []),
            ("git commit --dry-run", "/repo", []),
            ("git commit -m m", "/repo", ["/repo"]),
        ]
        for command, cwd, expected in cases:
            got = commit_directories(command, cwd)
            if got != expected:
                failures.append(f"F8 {command!r}: expected {expected}, got {got}")

        # F9 both output shapes.
        text = "problem"
        if deny_output({}, text)["hookSpecificOutput"]["permissionDecision"] != "deny":
            failures.append("F9 Claude shape")
        if deny_output({"cursor_version": "3.0"}, text).get("permission") != "deny":
            failures.append("F9 Cursor shape")

    if failures:
        for failure in failures:
            print(f"SELF-TEST FAILED: {failure}", file=sys.stderr)
        return 1
    print("SELF-TEST PASSED: pending sections, version agreement, index split, parsing, and both shapes")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    if "--check" in argv:
        problems: list[str] = []
        for name in argv[argv.index("--check") + 1:]:
            root = pathlib.Path(name).resolve()
            if (root / "package.json").is_file():
                problems.extend(problems_for(root))
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        print(f"checked {len(argv[argv.index('--check') + 1:])} package(s); {len(problems)} problem(s)")
        return 1 if problems else 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        response = gate_commit(payload if isinstance(payload, dict) else {})
    except Exception:
        # Fail open: this gate must never wedge a host.
        return 0
    if response is not None:
        json.dump(response, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
