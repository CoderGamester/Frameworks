#!/usr/bin/env python3
"""Check C# style policy and path selection through the audit CLI."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


REPOSITORY = Path(__file__).resolve().parents[1]
SCRIPT = REPOSITORY / "Tools/style-audit.py"
PACKAGE = Path("Packages/com.gamelovers.fixture")


class StyleAuditPolicyTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.project = self.workspace / "Project"
        self.project.mkdir()
        self.report = self.workspace / "findings.json"

    def write_source(self, area, name, source):
        relative = PACKAGE / area / name
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source).lstrip("\n"), encoding="utf-8")
        return relative

    def audit(self, *files, expected=0, warn_style=False):
        args = [sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "--json", str(self.report)]
        if warn_style:
            args.append("--warn-style")
        for file in files:
            args.extend(("--path", str(file)))
        result = subprocess.run(args, text=True, capture_output=True, check=False)
        details = result.stdout + result.stderr
        self.assertEqual(expected, result.returncode, details)
        if expected == 2:
            self.assertIn("inside --root", result.stderr)
            return None
        return json.loads(self.report.read_text(encoding="utf-8"))

    def findings_for(self, rule, *files):
        report = self.audit(*files, expected=1)
        return {name for _, _, name in report["findings"].get(rule, [])}

    def test_base_preserves_existing_findings_and_rejects_new_ones(self):
        path = self.write_source("Runtime", "Existing.cs", "internal class Existing { private void oldName() {} }")
        git = ["git", "-C", str(self.project), "-c", "user.name=Style Fixture", "-c", "user.email=style@example.invalid",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        for args in (("init", "-q"), ("add", "--", str(path)), ("commit", "-qm", "Baseline")):
            subprocess.run([*git, *args], check=True, capture_output=True)

        source = self.project / path
        original = source.read_text(encoding="utf-8")
        args = [sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "--base", "HEAD", "--list", "T"]
        source.write_text("\n" + original + "\n", encoding="utf-8")
        clean = subprocess.run(args, text=True, capture_output=True)
        self.assertEqual(0, clean.returncode, clean.stdout + clean.stderr)

        source.write_text(original.replace("{} }", "{} private void newName() {} }"), encoding="utf-8")
        failed = subprocess.run(args, text=True, capture_output=True)
        self.assertEqual(1, failed.returncode, failed.stdout + failed.stderr)
        self.assertIn("Existing.newName", failed.stdout)
        self.assertNotIn("Existing.oldName", failed.stdout)

    def test_external_types_and_extension_methods_require_documentation(self):
        path = self.write_source("Runtime", "Consumer.cs", """
            namespace Fixture
            {
                public class Consumer
                {
                    protected virtual void Extend() { }
                    public void Call() { }
                    protected class ExtensionTarget { }
                    internal void Maintain() { }
                }
            }
        """)
        report = self.audit(path, expected=1)
        labels = {rule: {name for _, _, name in locations}
                  for rule, locations in report["findings"].items()}
        self.assertEqual({"F": {"Consumer", "Consumer.ExtensionTarget"},
                          "H": {"Consumer.Extend", "Consumer.Call"}}, labels)

    def test_public_interface_members_require_documentation_without_explicit_modifier(self):
        path = self.write_source("Runtime", "IConsumer.cs", """
            namespace Fixture
            {
                /// <summary>Exposes work to callers.</summary>
                public interface IConsumer
                {
                    void Call();
                    int Count { get; }
                    event System.Action Changed;
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"H": {"IConsumer.Call"}, "G": {"IConsumer.Count"}, "I": {"IConsumer.Changed"}},
                         {rule: {name for _, _, name in locations}
                          for rule, locations in report["findings"].items()})

    def test_editor_consumer_api_requires_documentation(self):
        path = self.write_source("Editor", "EditorConsumer.cs", """
            namespace Fixture.Editor
            {
                public class EditorConsumer
                {
                    public void Extend() { }
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"EditorConsumer"}, {name for _, _, name in report["findings"]["F"]})
        self.assertEqual({"EditorConsumer.Extend"}, {name for _, _, name in report["findings"]["H"]})

    def test_internal_effective_api_may_include_or_omit_xml_contract(self):
        path = self.write_source("Runtime", "Workspace.cs", """
            namespace Fixture
            {
                internal class Workspace
                {
                    public void InternalByContainment() { }

                    /// <summary>Must run before an edit can be applied.</summary>
                    internal void Prepare() { }
                }
            }
        """)
        self.assertEqual({}, self.audit(path)["findings"])

    def test_private_xml_is_forbidden_including_public_members_of_private_nested_classes(self):
        path = self.write_source("Runtime", "PrivateMembers.cs", """
            namespace Fixture
            {
                /// <summary>Hosts a local operation.</summary>
                public class Consumer
                {
                    private class Hidden
                    {
                        /// <summary>Runs without a consumer contract.</summary>
                        public void Execute() { }

                        /// <summary>Stores local state.</summary>
                        public int Value;
                    }

                    /// <summary>Local helper.</summary>
                    private void Run() { }
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"Hidden.Execute", "Consumer.Run"}, {name for _, _, name in report["findings"]["D"]})
        self.assertEqual({"Hidden.Value"}, {name for _, _, name in report["findings"]["B"]})
        self.assertEqual({"B", "D"}, set(report["findings"]))

    def test_fields_and_public_constructors_may_be_documented_when_meaningful(self):
        path = self.write_source("Runtime", "Optional.cs", """
            namespace Fixture
            {
                /// <summary>Configures a read.</summary>
                public struct Options
                {
                    /// <summary>Maximum duration in milliseconds.</summary>
                    public int Timeout;
                    public int Retries;

                    /// <summary>Configures the timeout using milliseconds.</summary>
                    /// <param name="timeout">Timeout in milliseconds.</param>
                    public Options(int timeout)
                    {
                        Timeout = timeout;
                        Retries = 0;
                    }

                    public Options(int timeout, int retries)
                    {
                        Timeout = timeout;
                        Retries = retries;
                    }
                }
            }
        """)
        self.assertEqual({}, self.audit(path)["findings"])

    def test_undocumented_public_comparison_operators_are_reported_by_symbol(self):
        path = self.write_source("Runtime", "Measure.cs", """
            namespace Fixture
            {
                /// <summary>A numeric measurement.</summary>
                public struct Measure
                {
                    public int Value;

                    public static bool operator ==(Measure left, Measure right)
                    {
                        return left.Value == right.Value;
                    }

                    public static bool operator !=(Measure left, Measure right) => !(left == right);
                    public static bool operator <=(Measure left, Measure right) => left.Value <= right.Value;
                    public static bool operator >=(Measure left, Measure right) => left.Value >= right.Value;
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"E"}, set(report["findings"]))
        self.assertCountEqual(["Measure.==", "Measure.!=", "Measure.<=", "Measure.>="],
                              [name for _, _, name in report["findings"]["E"]])
        self.assertEqual(report["findings"], self.audit(path, warn_style=True)["findings"])

    def test_documented_public_comparison_operators_are_accepted(self):
        path = self.write_source("Runtime", "Measure.cs", """
            namespace Fixture
            {
                /// <summary>A numeric measurement.</summary>
                public struct Measure
                {
                    public int Value;

                    /// <summary>Compares measurements by value.</summary>
                    public static bool operator ==(Measure left, Measure right) => left.Value == right.Value;

                    /// <summary>Reports whether the measurements differ.</summary>
                    public static bool operator !=(Measure left, Measure right) => !(left == right);

                    /// <summary>Includes the upper bound.</summary>
                    public static bool operator <=(Measure left, Measure right) => left.Value <= right.Value;

                    /// <summary>Includes the lower bound.</summary>
                    public static bool operator >=(Measure left, Measure right) => left.Value >= right.Value;
                }
            }
        """)
        self.assertEqual({}, self.audit(path)["findings"])

    def test_operator_like_text_does_not_change_field_or_method_classification(self):
        path = self.write_source("Runtime", "OperatorNames.cs", """
            namespace Fixture
            {
                /// <summary>Provides a naming control for the style checker.</summary>
                public class OperatorNames
                {
                    private static readonly int result = @operator(3);
                    private string _example = "operator <=(";

                    public static int @operator(int value) => value;
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"O": {"OperatorNames.result"}, "H": {"OperatorNames.operator"}},
                         {rule: {name for _, _, name in locations}
                          for rule, locations in report["findings"].items()})

    def test_unescaped_xml_is_rejected(self):
        path = self.write_source("Editor", "BrokenXml.cs", """
            namespace Fixture.Editor
            {
                /// <summary>Runs import & export.</summary>
                public class Importer { }
            }
        """)
        self.assertEqual({"Importer"}, self.findings_for("Q", path))
        report = self.audit(path, expected=1, warn_style=True)
        self.assertIn("Q", report["findings"])

    def test_inheritdoc_from_a_documented_contract_is_accepted(self):
        path = self.write_source("Editor", "Inheritance.cs", """
            namespace Fixture.Editor
            {
                /// <summary>Base asset import contract.</summary>
                public abstract class Importer
                {
                    /// <summary>Returns the number of updated assets &amp; folders.</summary>
                    public abstract int Run();
                }

                /// <summary>Imports in-memory assets.</summary>
                public sealed class Concrete : Importer
                {
                    /// <inheritdoc />
                    public override int Run() => 0;
                }
            }
        """)
        self.assertEqual({}, self.audit(path)["findings"])

    def test_test_fixtures_generated_code_and_sample_drivers_need_no_xml(self):
        generated = self.write_source("Runtime", "Generated.cs", """
            // <auto-generated />
            namespace Fixture { public class Generated { public void Execute() { } } }
        """)
        test = self.write_source("Tests", "ExampleTest.cs", """
            namespace Fixture.Tests { public class ExampleTest { public void Check() { } } }
        """)
        sample = self.write_source("Samples~/Example", "ExampleDriver.cs", """
            namespace Fixture.Samples { public class ExampleDriver { public void Start() { } } }
        """)
        report = self.audit(generated, test, sample)
        self.assertEqual(3, report["files"])
        self.assertEqual({}, report["findings"])

    def test_explicit_repeated_paths_do_not_scan_neighbouring_violations(self):
        invalid = self.write_source("Runtime", "Invalid.cs", "namespace Fixture { public class Invalid { } }")
        first = self.write_source("Runtime", "First.cs", "namespace Fixture { internal class First { } }")
        second = self.write_source("Editor", "Second.cs", "namespace Fixture.Editor { internal class Second { } }")
        report = self.audit(first, second, first)
        self.assertEqual(2, report["files"])
        self.assertEqual({}, report["findings"])
        self.assertEqual({"Invalid"}, self.findings_for("F", invalid))

    def test_explicit_path_cannot_escape_audit_root(self):
        outside = self.workspace / "Outside.cs"
        outside.write_text("namespace Fixture { internal class Outside { } }\n", encoding="utf-8")
        self.audit(Path("../Outside.cs"), expected=2)

    def test_undecodable_input_fails_instead_of_disappearing(self):
        path = self.write_source("Runtime", "Undecodable.cs", "")
        (self.project / path).write_bytes(b"\xff")
        for warn_style in (False, True):
            with self.subTest(warn_style=warn_style):
                report = self.audit(path, expected=1, warn_style=warn_style)
                self.assertEqual([str(path)], [name for name, _ in report["parse_errors"]])

    def test_csharp_nine_syntax_rules_detect_real_violations(self):
        goto_file = self.write_source("Runtime", "Jump.cs", """
            namespace Fixture
            {
                internal class Jump
                {
                    internal void Execute()
                    {
                        goto End;
                    End:
                        return;
                    }
                }
            }
        """)
        file_scoped = self.write_source("Runtime", "FileScoped.cs", """
            namespace Fixture;
            internal class FileScoped { }
        """)
        global_using = self.write_source("Runtime", "Global.cs", """
            global using System.Text;
            namespace Fixture { internal class Global { } }
        """)
        report = self.audit(goto_file, file_scoped, global_using, expected=1)
        self.assertEqual({str(goto_file)}, {name for name, _, _ in report["findings"]["R"]})
        self.assertEqual({str(file_scoped), str(global_using)}, {name for name, _, _ in report["findings"]["S"]})
        for path, rule in ((goto_file, "R"), (file_scoped, "S"), (global_using, "S")):
            with self.subTest(path=path):
                report = self.audit(path, expected=1, warn_style=True)
                self.assertIn(rule, report["findings"])

    def test_private_field_constant_and_method_naming_rules_are_gated(self):
        path = self.write_source("Runtime", "PrivateNaming.cs", """
            namespace Fixture
            {
                internal class PrivateNaming
                {
                    private const int _limit = 2;
                    private static int value;
                    private void lowerCase() { }
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"O", "P", "T"}, set(report["findings"]))
        for rule, member in (("O", "value"), ("P", "_limit"), ("T", "lowerCase")):
            with self.subTest(rule=rule):
                self.assertEqual({f"PrivateNaming.{member}"}, {name for _, _, name in report["findings"][rule]})

    def test_warn_style_keeps_reporting_naming_and_documentation_findings(self):
        path = self.write_source("Runtime", "Consumer.cs", """
            namespace Fixture
            {
                public class Consumer
                {
                    private int value;
                    public void Call() { }
                }
            }
        """)
        report = self.audit(path, expected=1)
        self.assertEqual({"F", "H", "O"}, set(report["findings"]))
        self.assertEqual(report["findings"], self.audit(path, warn_style=True)["findings"])

    def test_comments_literals_and_valid_tuple_method_are_silent(self):
        path = self.write_source("Runtime", "SyntaxControl.cs", """
            namespace Fixture
            {
                internal class SyntaxControl
                {
                    // goto Exit; namespace Incorrect; global using System;
                    private string _text = "goto Exit; namespace Incorrect; global using System;";
                    private string _verbatim = @"quoted ""goto"" and global using System;";
                    private char _quote = '\\'';

                    /* goto Exit; global using System; */
                    private (int Number, string Text) BuildPair() => (1, _text);
                }
            }
        """)
        self.assertEqual({}, self.audit(path)["findings"])

    def test_tuple_method_diagnostic_identifies_the_actual_member(self):
        path = self.write_source("Runtime", "TupleContract.cs", """
            namespace Fixture
            {
                /// <summary>Provides a tuple to clients.</summary>
                public class TupleContract
                {
                    public (int Number, string Text) BuildPair() => (1, "x");
                }
            }
        """)
        self.assertEqual({"TupleContract.BuildPair"}, self.findings_for("H", path))


if __name__ == "__main__":
    unittest.main()
