#!/usr/bin/env python3
"""Gate new IDE0059 reports on changed C# using SDK Roslyn and Unity define sets.

This check runs without Unity metadata. Methods that need unresolved Unity or
package symbols may be skipped by Roslyn. Unity compilation remains separate.
"""

import argparse
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

changed_text = importlib.import_module("verify-changed-text")


TOOLS = Path(__file__).resolve().parent
PROJECT = TOOLS / "UnusedAssignments"
HOST_SOURCE_ROOTS = ("Assets/", "Tools/", ".agents/skills/unity-package-release/scripts/")
PACKAGE_PREFIX = "Packages/com.gamelovers."


def changed_entries(root, base, head):
    raw = changed_text.Git(root, "diff", "--raw", "--no-abbrev", "-z", "--find-renames", "--diff-filter=AMRT",
              "--ignore-submodules=none", base, head, "--")
    fields = iter(raw.split(b"\0")[:-1])
    for descriptor in fields:
        old_mode, new_mode, old_id, new_id, status = descriptor[1:].split()
        old_path = os.fsdecode(next(fields))
        new_path = os.fsdecode(next(fields)) if status.startswith(b"R") else old_path
        yield old_path, new_path, old_id, new_id, old_mode, new_mode


def source_text(root, object_id, path):
    decoded = changed_text.DecodeText(changed_text.Git(root, "cat-file", "blob", object_id.decode("ascii")))
    if decoded is None:
        raise ValueError(f"{path}: C# source is not readable text")
    return decoded[1]


def added_package_entries(root, head):
    tree = changed_text.Git(root, "ls-tree", "-r", "-z", head)
    for entry in tree.split(b"\0")[:-1]:
        descriptor, raw_path = entry.split(b"\t", 1)
        mode, _, object_id = descriptor.split()
        path = os.fsdecode(raw_path)
        yield path, path, b"", object_id, b"000000", mode


def source_changes(root, base, head, *, host, prefix=""):
    entries = changed_entries(root, base, head) if base else added_package_entries(root, head)
    for old_path, path, old_id, new_id, old_mode, new_mode in entries:
        if host and path.startswith(PACKAGE_PREFIX) and new_mode == b"160000" and old_id != new_id:
            package = (root / path).resolve()
            if Path(os.fsdecode(changed_text.Git(package, "rev-parse", "--show-toplevel")).strip()).resolve() != package:
                raise ValueError(f"{path}: check out the package submodule before running the gate")
            package_base = changed_text.ResolveCommit(package, old_id.decode("ascii")) if old_mode == b"160000" else None
            package_head = changed_text.ResolveCommit(package, new_id.decode("ascii"))
            yield from source_changes(package, package_base, package_head, host=False, prefix=path + "/")
        if new_mode not in changed_text.REGULAR_MODES or not path.endswith(".cs"):
            continue
        if host and not path.startswith(HOST_SOURCE_ROOTS):
            continue
        had_source = old_mode in changed_text.REGULAR_MODES and old_path.endswith(".cs")
        if host:
            had_source = had_source and old_path.startswith(HOST_SOURCE_ROOTS)
        if had_source and old_id == new_id:
            continue
        yield {
            "Path": prefix + path,
            "Before": source_text(root, old_id, prefix + old_path) if had_source else None,
            "After": source_text(root, new_id, prefix + path),
        }


def run_analyzer(changes):
    if not changes:
        print("IDE0059: no changed C# files.")
        return 0
    with tempfile.TemporaryDirectory(prefix="unused-assignments-") as directory:
        scratch = Path(directory)
        for name in ("UnusedAssignments.csproj", "Program.cs", "global.json"):
            shutil.copyfile(PROJECT / name, scratch / name)
        request = scratch / "changes.json"
        request.write_text(json.dumps(changes), encoding="utf-8")
        env = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
                   DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE="true")
        build = subprocess.run(
            ["dotnet", "build", "UnusedAssignments.csproj", "-c", "Release", "--nologo", "-v", "quiet",
             "-p:UseSharedCompilation=false", "-p:NuGetAudit=false"], cwd=scratch, env=env, check=False,
            text=True, capture_output=True
        )
        if build.returncode:
            raise RuntimeError(f"could not build Roslyn runner\n{build.stdout}{build.stderr}")
        result = subprocess.run(["dotnet", "bin/Release/net10.0/UnusedAssignments.dll", str(request)],
                                cwd=scratch, env=env, check=False)
        if result.returncode not in {0, 1}:
            raise RuntimeError(f"Roslyn runner exited with status {result.returncode}")
        return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--host", action="store_true", help="Also follow changed GameLovers submodule pins.")
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        base = changed_text.ResolveCommit(root, args.base)
        head = changed_text.ResolveCommit(root, args.head)
        fork = changed_text.Git(root, "merge-base", base, head).decode("ascii").strip()
        return run_analyzer(list(source_changes(root, fork, head, host=args.host)))
    except (OSError, ValueError, RuntimeError) as error:
        print(f"IDE0059 check could not run: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
