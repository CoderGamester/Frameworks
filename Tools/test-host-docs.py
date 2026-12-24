#!/usr/bin/env python3
"""Exercise the documentation check without modifying the checkout."""

import json
from pathlib import Path
import runpy
import tempfile
import unittest

check = runpy.run_path(str(Path(__file__).with_name("verify-host-docs.py")))["check"]
HOST = "[Editor](ProjectSettings/ProjectVersion.txt)"
README = f"""{HOST}

| [Demo](https://github.com/CoderGamester/Demo#install)<br>[![Demo tag](https://img.shields.io/github/v/tag/CoderGamester/Demo?label=)](https://github.com/CoderGamester/Demo/tags) | Play<br>Try [Flow](https://github.com/CoderGamester/Demo/tree/master/Samples~/Flow) · Requires UniTask |

1 examples
| Scope | Editor version |
| --- | --- |
| Package minimum | **Unity 6000.0** |
| [Runner](Tools/verify-unity-compatibility.sh) targets | `6000.3.2f1` · `6000.7.1f1` |
"""


class HostDocsTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        package = self.root / "Packages/demo"
        (package / "Samples~/Flow").mkdir(parents=True)
        (package / "Samples~/Flow/README.md").write_text("# Flow")
        (package / "README.md").write_text("# GameLovers Demo\n## Install")
        (package / "package.json").write_text(json.dumps({
            "name": "com.gamelovers.demo", "unity": "6000.0",
            "dependencies": {"com.cysharp.unitask": "2.5.11"},
            "samples": [{"displayName": "Flow", "path": "Samples~/Flow"}],
        }))
        (self.root / ".gitmodules").write_text(
            '[submodule "demo"]\npath = Packages/demo\nurl = https://github.com/CoderGamester/Demo.git')
        (self.root / "ProjectSettings").mkdir()
        (self.root / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.7.1f1")
        (self.root / "Tools").mkdir()
        (self.root / "Tools/verify-unity-compatibility.sh").write_text("editors=(6000.3.2f1 6000.7.1f1)")

    def test_valid(self):
        self.assertEqual([], check(self.root, README, HOST)[0])

    def test_rejects_drift(self):
        for before, after, reason in [
            ("[Demo]", "[Wrong]", "installation row"),
            ("#install", "#installation", "unknown heading"),
            ("UniTask", "—", "Git packages"),
            ("Play", "URP only", "URP requirement"),
            ("[Flow]", "[Missing]", "featured sample"),
            ("1 examples", "3 examples", "Expected 1 examples"),
            ("6000.0", "6000.2", "minimum Unity"),
            ("6000.3.2f1", "6000.1.1f1", "compatibility targets"),
            (" · `6000.7.1f1`", "", "compatibility targets"),
            ("Demo/tags", "Other/tags", "tag badge"),
            (HOST, "6000.3.2f1", "stale Editor"),
            (HOST, HOST + " ![Game](missing.png)", "missing or empty"),
            (HOST, HOST + ' <img src="missing.png" width="49%">', "missing or empty"),
        ]:
            with self.subTest(reason=reason):
                errors, _ = check(self.root, README.replace(before, after), HOST)
                self.assertIn(reason, "\n".join(errors))


if __name__ == "__main__":
    unittest.main()
