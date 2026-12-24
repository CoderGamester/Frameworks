#!/usr/bin/env python3
"""Exercise the package guardrails entry point for docs and mixed PRs."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


CHECK = Path(__file__).with_name("check-package-pr.sh").resolve()
PACKAGE = "com.gamelovers.fixture"
README = """# Fixture

[Usage](Usage.md#run)

## Install

```json
{"dependencies": {"com.gamelovers.fixture": "https://github.com/example/fixture.git#master"}}
```
"""


class PackageReadmeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Guardrails Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("remote", "add", "origin", "https://github.com/example/fixture.git")
        self.write("README.md", README)
        self.write("Usage.md", "# Run\n")
        self.write("package.json", json.dumps({"name": PACKAGE, "version": "1.0.0"}) + "\n")
        self.write("Runtime/Fixture.asmdef", '{"name": "Fixture.Runtime"}\n')
        self.write("Samples~/Example/README.md", "# Example\n")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self):
        self.git("add", "--", ".")
        self.git("commit", "-qm", "Guardrails fixture")
        return self.git("rev-parse", "HEAD")

    def run_guardrails(self):
        self.commit()
        return subprocess.run(["bash", str(CHECK), str(self.repo), self.base],
                              capture_output=True, text=True, timeout=15)

    def test_readme_only(self):
        self.write("README.md", README + "\nInstall the package in a Unity project.\n")
        self.write("Samples~/Example/README.md", "# Example\n\n[Usage](../../Usage.md#run)\n")
        result = self.run_guardrails()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("README-only change", result.stdout)
        self.assertIn("Checked install example", result.stderr)
        self.assertNotIn("Package boundaries", result.stdout)

    def test_readme_rejects_broken_links_and_invalid_install_examples(self):
        cases = [
            ("Usage.md#run", "Usage.md#missing", "missing heading anchor"),
            ("Usage.md#run", "missing.md", "broken link"),
            ('"dependencies":', 'dependencies:', "Expecting property name"),
            ("fixture.git#master", "fixture.git", "explicit revision"),
            ("fixture.git#master", "different.git#master", "outside the package repository"),
            (f'"{PACKAGE}"', '"com.gamelovers.other"', "expected one package manifest"),
        ]
        for before, after, error in cases:
            with self.subTest(error=error):
                self.write("README.md", README.replace(before, after))
                result = self.run_guardrails()
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(error, result.stderr)
        self.write("README.md", README.rstrip("\n"))
        result = self.run_guardrails()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("final newline removed", result.stdout + result.stderr)

    def test_mixed_change_still_checks_package_inputs(self):
        self.write("README.md", README + "\nDescription.\n")
        self.write("Runtime/Example.prefab", "fixture\n")
        result = self.run_guardrails()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("full package checks", result.stdout)
        self.assertIn("Example.prefab", result.stdout + result.stderr)
        self.assertIn("Checked install example", result.stderr)

        self.write("Runtime/Example.prefab.meta", "fileFormatVersion: 2\nguid: 0123456789abcdef0123456789abcdef\n")
        passing = self.run_guardrails()
        self.assertEqual(passing.returncode, 0, passing.stdout + passing.stderr)
        self.assertIn("full package checks", passing.stdout)

    def test_added_sample_readme_still_requires_asset_metadata(self):
        self.write("Samples~/Another/README.md", "# Another\n")
        result = self.run_guardrails()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("full package checks", result.stdout)
        self.assertIn("README.md: missing .meta", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
