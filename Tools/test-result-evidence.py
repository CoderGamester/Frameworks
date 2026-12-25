#!/usr/bin/env python3
"""Check NUnit reports and record which Frameworks inputs produced them."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time


# BEGIN MANAGED NUNIT XML
# Core SHA-256: 5b6d31887b902ed4a6a3a42170fbc477bd16541d2034f87713cd3eb44ab31214
from collections.abc import Iterator
from os import PathLike
from typing import Union
import xml.etree.ElementTree as ET


def read_nunit_xml(source: Union[bytes, str, PathLike[str]]) -> ET.Element:
    """Parse report bytes or a file path into an unmodified XML element tree."""
    if isinstance(source, bytes):
        return ET.fromstring(source)
    return ET.parse(source).getroot()


def nunit_local_name(tag: str) -> str:
    """Return the local part of an ElementTree tag."""
    return tag.rsplit("}", 1)[-1]


def nunit_elements(scope: ET.Element, tag: str, *, match_local_name: bool = False) -> Iterator[ET.Element]:
    """Visit matching elements in document order within the supplied XML subtree."""
    if match_local_name:
        return (element for element in scope.iter() if nunit_local_name(element.tag) == tag)
    return scope.iter(tag)
# END MANAGED NUNIT XML


PHASES = {"batch-EditMode": "EditMode", "batch-PlayMode": "PlayMode", "editor-PlayMode": "PlayMode"}
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")


class EvidenceError(Exception):
    """The report does not establish a successful test run."""


class TestFailure(EvidenceError):
    """Unity reported a failing test or suite."""


def read_timestamp(value):
    if not value:
        raise EvidenceError("Missing NUnit start-time or end-time")
    try:
        # Unity's NUnit writer uses a space before the time and Z for UTC.
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError()
        return stamp.astimezone(timezone.utc)
    except ValueError as error:
        raise EvidenceError(f"Invalid NUnit timestamp {value!r}") from error


def inspect_report(path, expected, pid=None, mode=None):
    data = path.read_bytes()
    if not data:
        raise EvidenceError(f"Empty NUnit report {path}")
    if not expected:
        raise EvidenceError("No expected test assemblies were supplied")
    root = read_nunit_xml(data)
    if root.tag != "test-run":
        raise EvidenceError(f"{path} does not contain a test-run")
    start = read_timestamp(root.get("start-time"))
    end = read_timestamp(root.get("end-time"))
    if end < start:
        raise EvidenceError(f"{path} ends before it starts")
    counts = {key: int(root.attrib[key]) for key in ("total", "passed", "failed", "inconclusive", "skipped")}
    cases = list(nunit_elements(root, "test-case"))
    suites = {
        suite.get("name", "").removesuffix(".dll"): suite
        for suite in nunit_elements(root, "test-suite")
        if suite.get("type") == "Assembly"
        and any(case.get("result") == "Passed" for case in nunit_elements(suite, "test-case"))
    }
    observed = set(suites)
    print(f"{path} bytes={len(data)} start={start.isoformat()} " + " ".join(f"{key}={value}" for key, value in counts.items()))
    print(f"Expected assemblies ({len(expected)}): {', '.join(sorted(expected))}")
    print(f"Observed passing assemblies ({len(observed)}): {', '.join(sorted(observed))}")
    for case in cases:
        if case.get("result") == "Failed":
            print(f"FAILED {case.get('fullname')}: {(case.findtext('failure/message') or '').strip()}")
    if counts["failed"] or root.get("result", "").startswith("Failed") or any(c.get("result") == "Failed" for c in cases):
        raise TestFailure(f"{path} reports failed tests")
    if root.get("result") != "Passed" or min(counts.values()) < 0 or counts["inconclusive"] or not counts["passed"]:
        raise EvidenceError(f"{path} has incomplete test results")
    if sum(counts[k] for k in ("passed", "failed", "inconclusive", "skipped")) != counts["total"]:
        raise EvidenceError(f"{path} reports inconsistent counts")
    if counts["total"] != len(cases) or counts["passed"] != sum(case.get("result") == "Passed" for case in cases):
        raise EvidenceError(f"{path} test cases do not match its reported counts")
    missing = expected - observed
    if missing:
        raise EvidenceError("Missing passing test assemblies: " + ", ".join(sorted(missing)))
    if pid is not None:
        for name in sorted(expected):
            properties = {entry.get("name"): entry.get("value") for entry in suites[name].findall("properties/property")}
            if properties.get("_PID") != str(pid) or properties.get("platform") != mode:
                raise EvidenceError(f"{name} has unexpected Unity PID or test platform: "
                                    f"{properties.get('_PID')} / {properties.get('platform')}, expected {pid} / {mode}")
        print(f"Unity PID {pid} ran {mode}")
    return start, hashlib.sha256(data).hexdigest()


def expected_assemblies(project, mode):
    expected = []
    for path in sorted(project.glob("Packages/com.gamelovers.*/Tests/**/*.asmdef")):
        assembly = json.loads(path.read_text(encoding="utf-8-sig"))
        if ("nunit.framework.dll" not in assembly.get("precompiledReferences", [])
                and "TestAssemblies" not in assembly.get("optionalUnityReferences", [])):
            continue
        editor_only = assembly.get("includePlatforms") == ["Editor"]
        if editor_only == (mode == "EditMode"):
            expected.append(assembly["name"])
    if not expected or len(expected) != len(set(expected)):
        raise EvidenceError(f"Expected a non-empty, unique {mode} assembly list")
    return sorted(expected)


def input_snapshot(project):
    digest = hashlib.sha256()
    count = 0
    for directory in ("Assets", "Packages", "ProjectSettings"):
        root = project / directory
        if not root.is_dir():
            raise EvidenceError(f"Missing test input directory {root}")
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(project)
            if any(part.startswith(".") for part in relative.parts) or path.suffix == ".md" or not path.is_file():
                continue
            digest.update(relative.as_posix().encode("utf-8") + b"\0")
            file_hash = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    file_hash.update(block)
            digest.update(file_hash.digest())
            count += 1
    if not count:
        raise EvidenceError("No test inputs were found")
    return {"digest": digest.hexdigest(), "files": count}


def write_new(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")


def load_identity(path, phase):
    record = json.loads(path.read_text())
    if (record["phase"] != phase or not DIGEST_PATTERN.fullmatch(record["inputs"]["digest"])
            or not isinstance(record["inputs"]["files"], int) or record["inputs"]["files"] <= 0):
        raise EvidenceError(f"Invalid source identity {path}")
    return record


def start(project, directory, phase, pid):
    if phase == "editor-PlayMode" and (pid is None or pid <= 0):
        raise EvidenceError("The live Editor PID is required")
    record = {
        "phase": phase,
        "pid": pid,
        "inputs": input_snapshot(project),
        "expected": expected_assemblies(project, PHASES[phase]),
        "prepared_ns": time.time_ns(),
    }
    write_new(directory / f"{phase}.inputs.json", record)
    print(f"{phase} source {record['inputs']['digest']} ({record['inputs']['files']} files)")


def finish(project, directory, phase, pid):
    report = directory / f"{phase}.xml"
    record = load_identity(directory / f"{phase}.inputs.json", phase)
    process = record["pid"] if phase == "editor-PlayMode" else pid
    if process is None or process <= 0:
        raise EvidenceError("The Unity PID is required")
    stamp, digest = inspect_report(report, set(record["expected"]), process, PHASES[phase])
    if stamp.timestamp() < record["prepared_ns"] // 10**9 or report.stat().st_mtime_ns < record["prepared_ns"]:
        raise EvidenceError(f"{report} predates this attempt")
    if input_snapshot(project) != record["inputs"]:
        raise EvidenceError(f"Project inputs changed while recording {phase}")
    write_new(directory / f"{phase}.receipt.json", {**record, "pid": process, "report": digest, "started": stamp.isoformat()})


def compare(directory):
    records = []
    for phase in ("batch-PlayMode", "editor-PlayMode"):
        record = load_identity(directory / f"{phase}.receipt.json", phase)
        path = directory / f"{phase}.xml"
        if not isinstance(record["pid"], int) or record["pid"] <= 0:
            raise EvidenceError(f"{path} lacks the Unity PID")
        stamp, digest = inspect_report(path, set(record["expected"]), record["pid"], PHASES[phase])
        if record["report"] != digest or stamp.isoformat() != record["started"] or stamp.timestamp() < record["prepared_ns"] // 10**9:
            raise EvidenceError(f"{path} does not match the recorded run")
        records.append(record)
    batch, editor = records
    if batch["started"] == editor["started"] or batch["report"] == editor["report"] or batch["pid"] == editor["pid"]:
        raise EvidenceError("The two reports do not identify distinct runs")
    if batch["inputs"] != editor["inputs"] or batch["expected"] != editor["expected"]:
        raise EvidenceError("The two runs used different project inputs or expected assemblies")
    print(f"Same inputs: {batch['inputs']['digest']} ({batch['inputs']['files']} files)")
    print("BOTH ENVIRONMENTS GREEN")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "finish"):
        command = commands.add_parser(name)
        command.add_argument("project", type=Path)
        command.add_argument("directory", type=Path)
        command.add_argument("phase", choices=PHASES)
        command.add_argument("--pid", type=int)
    commands.add_parser("compare").add_argument("directory", type=Path)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("report", type=Path)
    inspect.add_argument("expected", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            inspect_report(args.report, set(args.expected.read_text().splitlines()) - {""})
        elif args.command == "start":
            start(args.project, args.directory, args.phase, args.pid)
        elif args.command == "finish":
            finish(args.project, args.directory, args.phase, args.pid)
        else:
            compare(args.directory)
    except TestFailure as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except (EvidenceError, OSError, ValueError, KeyError, TypeError, ET.ParseError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 125 if args.command == "inspect" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
