#!/usr/bin/env python3
"""Exercise the Unity evidence CLI with isolated, NUnit-shaped reports."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET


TOOLS = Path(__file__).resolve().parent
BATCH = "batch-PlayMode"
EDITOR = "editor-PlayMode"
PLAY_ASSEMBLY = "GameLovers.Example.PlayMode.Tests"
EDIT_ASSEMBLY = "GameLovers.Example.Editor.Tests"
BATCH_PID = 111
EDITOR_PID = 222


class UnityTestEvidenceTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name)
        self.results = self.project / ".test-all/runs/evidence"
        self.results.mkdir(parents=True)
        self.scene = self.project / "Assets/Example.unity"
        self.scene.parent.mkdir()
        self.scene.write_text("Scene: example\n", encoding="utf-8")
        settings = self.project / "ProjectSettings"
        settings.mkdir()
        (settings / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.7.1f1\n", encoding="utf-8")
        tests = self.project / "Packages/com.gamelovers.example/Tests"
        tests.mkdir(parents=True)
        for assembly, platforms in ((PLAY_ASSEMBLY, []), (EDIT_ASSEMBLY, ["Editor"])):
            (tests / f"{assembly}.asmdef").write_text(json.dumps({
                "name": assembly,
                "includePlatforms": platforms,
                "defineConstraints": ["UNITY_INCLUDE_TESTS"],
                "precompiledReferences": ["nunit.framework.dll"],
            }), encoding="utf-8")
        (tests / "Helpers.asmdef").write_text(json.dumps({
            "name": "GameLovers.Example.Tests.Helpers",
            "defineConstraints": ["UNITY_INCLUDE_TESTS"],
        }), encoding="utf-8")

    def run_cli(self, verb, phase=None, *, error=None):
        args = [sys.executable, "-B", str(TOOLS / "test-result-evidence.py"), verb]
        if verb == "compare":
            args.append(str(self.results))
        else:
            args.extend((str(self.project), str(self.results), phase))
            if (verb, phase) == ("start", EDITOR):
                args.extend(("--pid", str(EDITOR_PID)))
            elif verb == "finish" and phase != EDITOR:
                args.extend(("--pid", str(BATCH_PID)))
        result = subprocess.run(args, text=True, capture_output=True, check=False)
        details = result.stdout + result.stderr
        if error is None:
            self.assertEqual(0, result.returncode, details)
        else:
            self.assertNotEqual(0, result.returncode, details)
            self.assertIn(error, result.stderr)
            self.assertNotIn("BOTH ENVIRONMENTS GREEN", details)
        return details

    def write_report(self, phase, *, assembly=None, started=None, include_start=True, passed_count=1, pid=None):
        assembly = assembly or (EDIT_ASSEMBLY if phase == "batch-EditMode" else PLAY_ASSEMBLY)
        started = started or datetime.now(timezone.utc)
        counts = {
            "testcasecount": str(passed_count),
            "total": str(passed_count),
            "passed": str(passed_count),
            "failed": "0",
            "inconclusive": "0",
            "skipped": "0",
            "asserts": "0",
            "result": "Passed",
        }
        root = ET.Element("test-run", counts, id="2", **{
            "engine-version": "3.5.0.0",
            "clr-version": "4.0.30319.42000",
            "end-time": started.strftime("%Y-%m-%d %H:%M:%SZ"),
            "duration": "0.1",
        })
        if include_start:
            root.set("start-time", started.strftime("%Y-%m-%d %H:%M:%SZ"))
        project_suite = ET.SubElement(root, "test-suite", type="TestSuite", name="Frameworks")
        suite = ET.SubElement(project_suite, "test-suite", type="Assembly", name=f"{assembly}.dll",
                              fullname=str(self.project / "Library/ScriptAssemblies" / f"{assembly}.dll"))
        properties = ET.SubElement(suite, "properties")
        pid = pid if pid is not None else (EDITOR_PID if phase == EDITOR else BATCH_PID)
        ET.SubElement(properties, "property", name="_PID", value=str(pid))
        ET.SubElement(properties, "property", name="platform",
                      value="EditMode" if phase == "batch-EditMode" else "PlayMode")
        fixture = ET.SubElement(suite, "test-suite", type="TestFixture", name="ExampleTest")
        ET.SubElement(fixture, "test-case", name="Pass", fullname=f"{assembly}.ExampleTest.Pass", result="Passed")
        report = self.results / f"{phase}.xml"
        ET.ElementTree(root).write(report, encoding="utf-8", xml_declaration=True)
        return report

    def seal(self, phase, *, started=None):
        self.run_cli("start", phase)
        self.write_report(phase, started=started)
        self.run_cli("finish", phase)
        return datetime.now(timezone.utc)

    def seal_distinct_pair(self):
        batch_finished = self.seal(BATCH)
        # Unity writes timestamps at whole-second precision.
        time.sleep(1.05 - batch_finished.microsecond / 1_000_000)
        self.seal(EDITOR)

    def test_complete_run_records_distinct_editor_and_batch_reports(self):
        self.seal("batch-EditMode")
        self.seal_distinct_pair()

        tools = self.project / "Tools"
        tools.mkdir()
        for filename in ("test-all.sh", "test-result-evidence.py"):
            shutil.copyfile(TOOLS / filename, tools / filename)
        result = subprocess.run(["bash", str(tools / "test-all.sh"), "compare"],
                                env={**os.environ, "FRAMEWORKS_TEST_RUN_ID": "evidence"},
                                text=True, capture_output=True, check=False)

        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("BOTH ENVIRONMENTS GREEN", result.stdout)
        self.assertIn(f"Expected assemblies (1): {PLAY_ASSEMBLY}", result.stdout)
        self.assertRegex(result.stdout, r"Same inputs: [a-f0-9]{64} \([1-9][0-9]* files\)")

    def test_same_timestamp_rejects_both_reports_even_when_bytes_differ(self):
        for phase in (BATCH, EDITOR):
            self.run_cli("start", phase)
        started = datetime.now(timezone.utc)
        batch_report = self.write_report(BATCH, started=started)
        editor_report = self.write_report(EDITOR, started=started)
        with editor_report.open("ab") as stream:
            stream.write(b"\n")
        self.assertNotEqual(batch_report.read_bytes(), editor_report.read_bytes())
        for phase in (BATCH, EDITOR):
            self.run_cli("finish", phase)

        self.run_cli("compare", error="distinct runs")

    def test_two_blank_source_identities_cannot_compare_green(self):
        self.seal_distinct_pair()
        for phase in (BATCH, EDITOR):
            path = self.results / f"{phase}.receipt.json"
            record = json.loads(path.read_text(encoding="utf-8"))
            record["inputs"]["digest"] = ""
            path.write_text(json.dumps(record), encoding="utf-8")

        self.run_cli("compare", error="Invalid source identity")

    def test_unrelated_passing_assembly_does_not_seal(self):
        self.seal(BATCH)
        self.run_cli("start", EDITOR)
        self.write_report(EDITOR, assembly=EDIT_ASSEMBLY)

        self.run_cli("finish", EDITOR, error=f"Missing passing test assemblies: {PLAY_ASSEMBLY}")
        self.assertFalse((self.results / f"{EDITOR}.receipt.json").exists())
        self.run_cli("compare", error=f"{EDITOR}.receipt.json")

    def test_foreign_editor_pid_does_not_seal(self):
        self.run_cli("start", EDITOR)
        self.write_report(EDITOR, pid=BATCH_PID)

        self.run_cli("finish", EDITOR, error="PID")
        self.assertFalse((self.results / f"{EDITOR}.receipt.json").exists())

    def test_absent_start_time_does_not_seal(self):
        self.run_cli("start", EDITOR)
        self.write_report(EDITOR, include_start=False)

        self.run_cli("finish", EDITOR, error="Missing NUnit start-time")
        self.assertFalse((self.results / f"{EDITOR}.receipt.json").exists())

    def test_stale_report_with_recent_mtime_does_not_seal(self):
        self.run_cli("start", EDITOR)
        self.write_report(EDITOR, started=datetime.now(timezone.utc) - timedelta(minutes=5))

        self.run_cli("finish", EDITOR, error="predates this attempt")

    def test_current_xml_with_stale_file_mtime_does_not_seal(self):
        self.run_cli("start", EDITOR)
        report = self.write_report(EDITOR)
        old = time.time() - 300
        os.utime(report, (old, old))

        self.run_cli("finish", EDITOR, error="predates this attempt")

    def test_scene_edit_during_run_invalidates_the_receipt(self):
        self.run_cli("start", EDITOR)
        self.write_report(EDITOR)
        self.scene.write_text("Scene: changed\n", encoding="utf-8")

        self.run_cli("finish", EDITOR, error="Project inputs changed")
        self.assertFalse((self.results / f"{EDITOR}.receipt.json").exists())

    def test_sealed_report_cannot_be_replaced_with_another_passing_report(self):
        self.seal_distinct_pair()
        report = self.results / f"{EDITOR}.xml"
        with report.open("ab") as stream:
            stream.write(b"\n")

        self.run_cli("compare", error="does not match the recorded run")

    def test_fabricated_passing_count_does_not_seal(self):
        self.run_cli("start", BATCH)
        self.write_report(BATCH, passed_count=2)

        self.run_cli("finish", BATCH, error="test cases do not match its reported counts")

    def test_existing_attempt_and_receipt_are_immutable(self):
        self.seal(EDITOR)
        existing = {path: path.read_bytes() for path in self.results.iterdir()}

        self.run_cli("start", EDITOR, error="File exists")
        self.run_cli("finish", EDITOR, error="File exists")

        self.assertEqual(existing, {path: path.read_bytes() for path in self.results.iterdir()})

    def fake_editor(self):
        tools = self.project / "Tools"
        tools.mkdir()
        for filename in ("test-all.sh", "test-result-evidence.py"):
            shutil.copyfile(TOOLS / filename, tools / filename)
        processes = self.project / "fixture-bin"
        processes.mkdir()
        lock = self.project / "Temp/UnityLockfile"
        lock.parent.mkdir()
        self.write_report(EDITOR).replace(processes / "nunit-template.xml")
        assembly = self.project / "Library/ScriptAssemblies/Example.dll"
        assembly.parent.mkdir(parents=True)
        assembly.touch()
        scripts = {
            "lsof": '#!/bin/sh\ncat "$2"\n',
            "ps": '#!/bin/sh\ncase " $* " in\n'
                  '  *" -p $(cat Temp/UnityLockfile) "*) echo "$UNITY_BIN -projectPath $PWD" ;;\n'
                  '  *) exit 1 ;;\nesac\n',
            "sleep": '#!/bin/sh\nexec /bin/sleep 0.1\n',
            "Unity": f"#!{sys.executable}\n" + '''\
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import xml.etree.ElementTree as ET

args = sys.argv[1:]
pid = os.getpid()
fixture = Path(__file__).parent
with (fixture / "launches.jsonl").open("a", encoding="utf-8") as launches:
    launches.write(json.dumps({"pid": pid, "args": args}) + "\\n")
lock = Path("Temp/UnityLockfile")
lock.write_text(str(pid), encoding="utf-8")
try:
    time.sleep(1.2)
    if "-testResults" in args:
        report = ET.parse(fixture / "nunit-template.xml")
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        for field in ("start-time", "end-time"):
            report.getroot().set(field, timestamp)
        report.find('.//property[@name="_PID"]').set("value", str(pid))
        result = Path(args[args.index("-testResults") + 1])
        result.parent.mkdir(parents=True, exist_ok=True)
        pending = result.with_suffix(".tmp")
        report.write(pending, encoding="utf-8", xml_declaration=True)
        pending.replace(result)
        Path(args[args.index("-logFile") + 1]).write_text("Fixture PlayMode\\n", encoding="utf-8")
    time.sleep(0.8)
finally:
    lock.unlink(missing_ok=True)
''',
        }
        for name, body in scripts.items():
            script = processes / name
            script.write_text(body, encoding="utf-8")
            script.chmod(0o755)
        env = {**os.environ, "UNITY_BIN": str(processes / "Unity"), "FRAMEWORKS_TEST_RUN_ID": "evidence",
               "PATH": f"{processes}{os.pathsep}{os.environ['PATH']}"}
        return env, ["bash", str(tools / "test-all.sh"), "editor"], lock, processes / "launches.jsonl"

    def test_editor_runs_playmode_and_seals_only_once_for_the_run_id(self):
        env, command, lock, launches = self.fake_editor()
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=7)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        launch = json.loads(launches.read_text(encoding="utf-8"))
        args = launch["args"]
        self.assertNotIn("-batchmode", [arg.lower() for arg in args])
        self.assertIn("-runTests", args)
        self.assertEqual("PlayMode", args[args.index("-testPlatform") + 1])
        for flag in ("-testResults", "-logFile"):
            output = Path(args[args.index(flag) + 1])
            self.assertTrue(output.is_absolute(), output)
            self.assertTrue(output.is_file(), output)
        receipt = json.loads((self.results / f"{EDITOR}.receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(launch["pid"], receipt["pid"])

        deadline = time.monotonic() + 3
        while lock.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(lock.exists(), "Wait for the fixture Editor to release the project lock")
        sealed = {path: path.read_bytes() for path in self.results.iterdir()}
        replay = subprocess.run(command, env=env, text=True, capture_output=True, timeout=7)
        self.assertNotEqual(0, replay.returncode, replay.stdout + replay.stderr)
        self.assertEqual(sealed, {path: path.read_bytes() for path in self.results.iterdir()})
        self.assertEqual(launch, json.loads(launches.read_text(encoding="utf-8")))

    def test_editor_refuses_to_launch_when_an_editor_owns_the_project(self):
        env, command, lock, launches = self.fake_editor()
        with subprocess.Popen([env["UNITY_BIN"], "-projectPath", str(self.project)], cwd=self.project, env=env) as owner:
            deadline = time.monotonic() + 2
            while not lock.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(str(owner.pid), lock.read_text(encoding="utf-8"))
            result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=7)
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIsNone(owner.poll(), "The running Editor must keep running")
            self.assertEqual(str(owner.pid), lock.read_text(encoding="utf-8"))
        self.assertEqual(owner.pid, json.loads(launches.read_text(encoding="utf-8"))["pid"])
        self.assertEqual([], list(self.results.iterdir()))


if __name__ == "__main__":
    unittest.main()
