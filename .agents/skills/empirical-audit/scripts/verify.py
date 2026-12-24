#!/usr/bin/env python3
"""RCR verify harness. Mutate one line -> run filtered suite -> record reds -> revert.
Matches on NUnit methodname+classname, so duplicate bare names across fixtures and
parameterized [TestCase] rows (named "Method(args)") resolve correctly. A mutation
can set failure_contains to an expected NUnit diagnostic substring to verify
the intended assertion. Without it, assertion failures are exploratory results."""
from __future__ import annotations

import json, os, pathlib, subprocess, sys, tempfile, time
from typing import NamedTuple
from xml.etree import ElementTree

# Repo-relative so the harness runs on any checkout: scripts -> empirical-audit -> skills -> .agents.
ROOT = pathlib.Path(os.environ.get("RCR_ROOT") or pathlib.Path(__file__).resolve().parents[4]).resolve()
if not (ROOT/"Packages").is_dir():
    sys.exit(f"RCR_ROOT does not look like the Frameworks host: {ROOT}")
UNITY = os.environ.get("RCR_UNITY") or str(pathlib.Path.home()/".unity/bin/unity")


class TestCase(NamedTuple):
    fixture: str
    method: str
    name: str
    result: str
    label: str | None
    site: str | None
    message: str

    @property
    def identity(self):
        return f"{self.fixture}.{self.name}"

    def assertion_failed(self):
        return (self.result == "Failed" and self.label in (None, "Failure")
                and self.site in (None, "Test") and bool(self.message))


def read_cases(report):
    """Read fresh NUnit evidence, retaining outcome and actual failure diagnostics."""
    try:
        root = ElementTree.parse(report).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    if root.tag != "test-run":
        return None
    cases = []
    for case in root.iter("test-case"):
        name = case.get("name")
        cases.append(TestCase(
            case.get("classname"), case.get("methodname") or name, name,
            case.get("result"), case.get("label"), case.get("site"),
            (case.findtext("failure/message") or "").strip(),
        ))
    if not cases or any(not (case.fixture and case.name and case.result) for case in cases):
        return None
    if len(cases) != len({case.identity for case in cases}):
        return None
    return cases


def run(mode, filt, out):
    if out.exists():
        raise FileExistsError(f"refusing to overwrite an existing report: {out}")
    for _ in range(3):
        subprocess.run([UNITY, "test", "--mode", mode, "--filter", filt, "--output", str(out)],
                       cwd=ROOT, capture_output=True, timeout=1800)
        if out.exists():
            return read_cases(out)
        time.sleep(20)
    return None


def select_cases(cases, test, fixture):
    """Resolve the target to one fixture, retaining all of its parameterized cases."""
    matches = [
        case for case in cases
        if (case.method == test or case.name.startswith(test + "("))
        and (not fixture or case.fixture == fixture
             or ("." not in fixture and case.fixture.rsplit(".", 1)[-1] == fixture))
    ]
    if len({case.fixture for case in matches}) > 1:
        return []
    return matches


def mutation_verdict(cases, targets, assertion):
    """Count only a diagnostic assertion failure from the same baseline test case."""
    observed = {case.identity: case for case in cases}
    missing = targets - observed.keys()
    if missing:
        return "NOT-FOUND", f"baseline target cases absent from mutation report: {sorted(missing)}"
    failed = [observed[target] for target in sorted(targets) if observed[target].assertion_failed()]
    if assertion is None and failed:
        messages = [f"{case.identity}: {case.message}" for case in failed]
        return "ASSERTION-RED", f"exploratory failure without an expected diagnostic: {messages}"
    proven = [case for case in failed if assertion is not None and assertion in case.message]
    if proven:
        other = sorted(case.identity for case in cases if case.result == "Failed" and case.identity not in targets)
        diagnostics = "; ".join(f"{case.identity}: {case.message}" for case in proven)
        collateral = f"; also failed: {other}" if other else ""
        return "RED-OK", diagnostics + collateral
    if failed:
        messages = [f"{case.identity}: {case.message}" for case in failed]
        return "WRONG-ASSERTION", f"expected {assertion!r}; observed {messages}"
    unexpected = [f"{case.identity} ({case.label or case.site or case.result})"
                  for case in cases if case.identity in targets and case.result != "Passed"]
    if unexpected:
        return "NOT-ASSERTION", f"target did not report an assertion failure: {unexpected}"
    other = sorted(case.identity for case in cases if case.result == "Failed")
    return "STAYED-GREEN", f"failed instead: {other}" if other else "no test case failed"


def owning_repo(path):
    """The repository that owns this path. A host `git` sees nothing below a gitlink."""
    out = subprocess.run(["git", "-C", str(path.parent), "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True)
    return pathlib.Path(out.stdout.strip()) if out.returncode == 0 else ROOT

def porcelain(rels):
    """git status of each production path, asked of the repository that owns it."""
    state = {}
    for rel in rels:
        path = (ROOT/rel).resolve()
        top = owning_repo(path)
        try:
            relative = str(path.relative_to(top))
        except ValueError:
            relative = str(path)
        out = subprocess.run(["git", "-C", str(top), "status", "--porcelain", "--", relative],
                             capture_output=True, text=True)
        state[rel] = out.stdout
    return state

def run_dir(specfile):
    """One directory per attempt under the location AGENTS.md reserves for mutation records."""
    records = ROOT / ".test-all" / "rcr"
    records.mkdir(parents=True, exist_ok=True)
    prefix = f"{time.strftime('%Y%m%dT%H%M%S')}-{pathlib.Path(specfile).stem}-"
    result = pathlib.Path(tempfile.mkdtemp(prefix=prefix, dir=records))
    print(f"run id: {result.relative_to(ROOT)}")
    return result


def main(specfile):
    spec  = json.loads(pathlib.Path(specfile).read_text())
    mode, filt = spec["mode"], spec["filter"]
    muts = spec["mutations"]
    if not muts:
        print("!! mutation spec contains no mutations")
        return 1
    for mutation in muts:
        diagnostic = mutation.get("failure_contains")
        if diagnostic is not None and (not isinstance(diagnostic, str) or not diagnostic.strip()):
            print(f"!! failure_contains must name a non-empty diagnostic for {mutation['test']}")
            return 1

    files = {m.get("file", spec.get("file")) for m in muts}
    backups = {p: (ROOT/p).read_bytes() for p in files}
    run_path = run_dir(specfile)
    for index, (relative, original) in enumerate(sorted(backups.items()), start=1):
        (run_path/f"{index}-{pathlib.Path(relative).name}.orig").write_bytes(original)
    before = porcelain(files)

    base = run(mode, filt, run_path/"base.xml")
    if base is None:
        print("!! baseline produced no usable, non-empty NUnit report")
        return 1
    bad = [case.identity for case in base if case.result != "Passed"]
    if bad:
        print(f"!! baseline not green: {bad[:8]}")
        return 1
    print(f"baseline green: {len(base)} test cases in {run_path / 'base.xml'}\n")

    results = []
    proof_failed = False
    rc = 0
    try:
        for index, mutation in enumerate(muts, 1):
            t0 = time.time()
            rel = mutation.get("file", spec.get("file"))
            src = ROOT/rel
            fixture = mutation.get("fixture")
            test = mutation["test"]
            targets = {case.identity for case in select_cases(base, test, fixture)}
            find, replacement = mutation["find"].encode("utf-8"), mutation["replace"].encode("utf-8")
            current = src.read_bytes()
            matches = current.count(find)
            if not targets:
                verdict, detail = "BAD-TARGET", f"baseline target absent or ambiguous (fixture={fixture})"
            elif not find or matches != 1 or find == replacement:
                verdict, detail = "BAD-ANCHOR", f"{matches} matches or no effective mutation"
            else:
                report = run_path/f"m{index}.xml"
                try:
                    src.write_bytes(current.replace(find, replacement, 1))
                    rows = run(mode, filt, report)
                finally:
                    src.write_bytes(backups[rel])
                if rows is None:
                    verdict, detail = "NO-RESULTS", "unity produced no usable, non-empty NUnit report"
                else:
                    verdict, detail = mutation_verdict(rows, targets, mutation.get("failure_contains"))
                    detail = f"{report} ({len(rows)} test cases); {detail}"
            if verdict in ("BAD-TARGET", "BAD-ANCHOR", "NO-RESULTS", "NOT-FOUND"):
                proof_failed = True
            if mutation.get("failure_contains") is not None and verdict != "RED-OK":
                proof_failed = True
            results.append((test, verdict, detail))
            print(f"[{index}/{len(muts)}] {verdict:13} {test}  ({time.time()-t0:.0f}s)  {detail}")
    finally:
        for rel, original in backups.items():
            src = ROOT/rel
            if src.read_bytes() != original:
                src.write_bytes(original)
                print(f"!! restored {rel} after an interrupted run")
                rc = 2
        after = porcelain(files)
        drifted = {key: after[key] for key in after if after[key] != before[key]}
        if drifted:
            print(f"!! production working tree changed and was not restored: {drifted}")
            rc = 2
        print(f"\nall {len(backups)} production file(s) restored byte-identical\n" if rc == 0
              else "\nRESTORATION REQUIRED INTERVENTION\n")

    ok = sum(1 for _, v, _ in results if v == "RED-OK")
    print(f"RED-OK: {ok}/{len(results)}")
    for t, v, d in results:
        if v != "RED-OK": print(f"  {v}: {t} — {d}")
    if rc:
        return rc
    restored_report = run_path/"restored.xml"
    restored = run(mode, filt, restored_report)
    if restored is None or {case.identity for case in restored} != {case.identity for case in base}:
        print(f"!! restored run did not report the same cases as {run_path / 'base.xml'}: {restored_report}")
        return 1
    bad = [case.identity for case in restored if case.result != "Passed"]
    if bad:
        print(f"!! restored run not green in {restored_report}: {bad[:8]}")
        return 1
    print(f"restored green: {len(restored)} test cases in {restored_report}")
    (run_path/"results.json").write_text(json.dumps(results, indent=1))
    return int(proof_failed)

if __name__ == "__main__": sys.exit(main(sys.argv[1]))
