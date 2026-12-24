#!/usr/bin/env python3
"""Check changed tracked text against an exact Git base for format drift."""

import argparse
import codecs
from collections import Counter
import os
from pathlib import Path
import re
import subprocess
import sys


REGULAR_MODES = {b"100644", b"100755"}
MARKERS = (
    (codecs.BOM_UTF32_LE, "UTF-32 LE BOM", "utf-32-le"),
    (codecs.BOM_UTF32_BE, "UTF-32 BE BOM", "utf-32-be"),
    (codecs.BOM_UTF8, "UTF-8 BOM", "utf-8"),
    (codecs.BOM_UTF16_LE, "UTF-16 LE BOM", "utf-16-le"),
    (codecs.BOM_UTF16_BE, "UTF-16 BE BOM", "utf-16-be"),
)
LINE_ENDINGS = re.compile(r"\r\n|\n|\r")
EOL_NAMES = {"\r\n": "CRLF", "\n": "LF", "\r": "CR"}
BINARY_CONTROLS = re.compile(r"[\x00-\x08\x0e-\x1f]")
LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"


def Git(root, *args, data=None):
    command = ["git", "--no-optional-locks", "-C", str(root), *args]
    result = subprocess.run(command, input=data, capture_output=True)
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()
        raise ValueError(f"{root}: git {args[0]} failed: {reason}")
    return result.stdout


def ResolveCommit(root, revision):
    return Git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()


def ChangedFiles(root, base, head):
    diff = Git(
        root, "diff", "--raw", "--no-abbrev", "-z", "--find-renames", "--diff-filter=MR",
        "--ignore-submodules=none", base, *([head] if head else []), "--",
    )
    fields = iter(diff.split(b"\0")[:-1])
    for descriptor in fields:
        old_mode, new_mode, old_id, new_id, status = descriptor[1:].split()
        old_path = next(fields)
        new_path = next(fields) if status.startswith(b"R") else old_path
        yield old_path, new_path, old_id, new_id, old_mode in REGULAR_MODES and new_mode in REGULAR_MODES


def Attributes(root, paths, revision):
    args = ["check-attr", "-z", "--stdin"]
    if revision:
        args.extend(("--source", revision))
    args.extend(("diff", "filter"))
    output = Git(root, *args, data=b"\0".join(paths) + b"\0") if paths else b""
    fields = output.split(b"\0")[:-1]
    attributes = {}
    for path, key, value in zip(fields[::3], fields[1::3], fields[2::3]):
        attributes.setdefault(path, {})[key] = value
    return attributes


def IsBinary(attributes):
    return attributes[b"diff"] == b"unset" or attributes[b"filter"] == b"lfs"


def DecodeText(data):
    if data.startswith(LFS_POINTER):
        return None
    for bom, name, codec in MARKERS:
        if data.startswith(bom):
            break
    else:
        bom, name, codec = b"", "UTF-8 without BOM", "utf-8"
    try:
        text = data[len(bom):].decode(codec)
    except UnicodeDecodeError:
        return None
    if BINARY_CONTROLS.search(text):
        return None
    return name, text


def DescribeEndings(endings):
    return ", ".join(sorted(EOL_NAMES[eol] for eol in endings))


def FormatChanges(before, after):
    encoding, previous = before
    if after is None:
        return [f"content is no longer readable as known text (base {encoding})"]
    next_encoding, current = after
    changes = []
    if encoding != next_encoding:
        changes.append(f"encoding or BOM changed from {encoding} to {next_encoding}")
    previous_endings = set(LINE_ENDINGS.findall(previous))
    current_endings = set(LINE_ENDINGS.findall(current))
    if previous_endings and current_endings and previous_endings != current_endings:
        changes.append(f"line endings changed from {DescribeEndings(previous_endings)} to {DescribeEndings(current_endings)}")
    if previous and current and previous.endswith(("\r", "\n")) != current.endswith(("\r", "\n")):
        changes.append("final newline removed" if previous.endswith(("\r", "\n")) else "final newline added")
    return changes


def Check(root, base, head):
    actual_root = Path(os.fsdecode(Git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
    if actual_root != root:
        raise ValueError(f"--root must be a Git repository root: {root}")

    changes = list(ChangedFiles(root, base, head))
    old_attributes = Attributes(root, sorted({old for old, _, _, _, regular in changes if regular}), base)
    new_attributes = Attributes(root, sorted({new for _, new, _, _, regular in changes if regular}), head)
    counts = Counter()
    for old_path, new_path, old_id, new_id, regular in changes:
        if not regular:
            counts["non-regular"] += 1
            continue
        attributes = old_attributes[old_path]
        if IsBinary(attributes) or IsBinary(new_attributes[new_path]):
            counts["binary attribute"] += 1
            continue

        blob = os.fsdecode(old_id)
        if head:
            base_bytes = Git(root, "cat-file", "blob", blob)
        else:
            if attributes[b"filter"] not in {b"unspecified", b"unset", b"set"}:
                counts["custom checkout filter"] += 1
                continue
            # Reproduce Git's built-in checkout conversions using the base's attributes.
            base_bytes = Git(root, f"--attr-source={base}", "cat-file", "--filters",
                             f"--path={os.fsdecode(old_path)}", blob)
        before = DecodeText(base_bytes)
        if before is None:
            counts["binary or unknown encoding"] += 1
            continue
        path = root / os.fsdecode(new_path)
        if head:
            candidate = Git(root, "cat-file", "blob", os.fsdecode(new_id))
        else:
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"{path}: expected a regular tracked file inside {root}")
            candidate = path.read_bytes()
        counts["checked"] += 1
        for issue in FormatChanges(before, DecodeText(candidate)):
            print(f"ERROR: {path}: {issue}", file=sys.stderr)
            counts["issues"] += 1

    print(f"Changed text {root}: base={base} candidate={head or 'working tree'}")
    print(f"Compared {counts['checked']} tracked text file(s) of {len(changes)} modified/renamed paths. "
          f"Skipped {counts['non-regular']} non-regular, {counts['binary attribute']} declared binary/LFS, "
          f"{counts['binary or unknown encoding']} binary or unknown-encoding base files, "
          f"and {counts['custom checkout filter']} custom checkout filters. "
          f"Found {counts['issues']} format issue(s).")
    return 1 if counts["issues"] else 0


def Main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Git repository root")
    parser.add_argument("--base", required=True, help="Exact comparison base commit")
    parser.add_argument("--head", help="Compare committed blobs at this revision instead of working tree bytes")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        base = ResolveCommit(root, args.base)
        head = ResolveCommit(root, args.head) if args.head else None
        return Check(root, base, head)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(Main())
