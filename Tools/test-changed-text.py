#!/usr/bin/env python3
"""Exercise changed text validation against isolated Git history and worktrees."""

import codecs
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).with_name("verify-changed-text.py").resolve()


class ChangedTextTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Text fixture",
            "GIT_AUTHOR_EMAIL": "text-fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Text fixture",
            "GIT_COMMITTER_EMAIL": "text-fixture@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "--quiet")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                        "-C", str(self.repo), *args], env=self.env, text=True).strip()

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def commit(self, message, *names):
        if names:
            self.git("add", "--", *names)
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def check(self, base, *, head=None, rejected=()):
        args = [sys.executable, "-B", str(CHECKER), "--root", str(self.repo), "--base", base]
        if head:
            args.extend(("--head", head))
        result = subprocess.run(args, env=self.env, text=True, capture_output=True, check=False)
        details = result.stdout + result.stderr
        self.assertEqual(1 if rejected else 0, result.returncode, details)
        for diagnostic in rejected:
            self.assertIn(diagnostic, details)
        return details

    def test_content_only_change_preserves_utf8_bom_crlf_and_final_newline(self):
        self.write("Api.cs", codecs.BOM_UTF8 + b"first\r\nsecond\r\n")
        base = self.commit("Record original text", "Api.cs")
        self.write("Api.cs", codecs.BOM_UTF8 + b"first\r\nchanged\r\n")

        details = self.check(base)
        self.assertIn("Compared 1 tracked text file(s)", details)
        self.assertIn("candidate=working tree", details)

    def test_one_edit_can_lose_bom_crlf_and_terminal_newline(self):
        self.write("Api.cs", codecs.BOM_UTF8 + b"first\r\nsecond\r\n")
        base = self.commit("Record original text", "Api.cs")
        self.write("Api.cs", b"first\nchanged")

        self.check(base, rejected=("Api.cs", "encoding or BOM changed", "CRLF to LF", "final newline removed"))

    def test_valid_utf16_text_is_checked_and_utf8_conversion_is_rejected(self):
        self.write("Notes.txt", codecs.BOM_UTF16_LE + "First\r\nSecond\r\n".encode("utf-16-le"))
        base = self.commit("Record UTF-16 notes", "Notes.txt")
        self.write("Notes.txt", codecs.BOM_UTF16_LE + "First\r\nOther\r\n".encode("utf-16-le"))
        self.assertIn("Compared 1 tracked text file(s)", self.check(base))

        self.write("Notes.txt", b"First\r\nOther\r\n")
        self.check(base, rejected=("Notes.txt", "UTF-16 LE BOM to UTF-8"))

    def test_new_final_newline_is_reported_for_a_single_line_file(self):
        self.write("Path.txt", b"first")
        base = self.commit("Record single-line input", "Path.txt")
        self.write("Path.txt", b"second\n")

        self.check(base, rejected=("Path.txt", "final newline added"))

    def test_rename_retains_original_content_baseline(self):
        text = b"".join(f"Stable line number {n:03} with enough content\r\n".encode() for n in range(100))
        self.write("Old File.cs", codecs.BOM_UTF8 + text)
        base = self.commit("Record path before rename", "Old File.cs")
        self.git("mv", "Old File.cs", "New File.cs")
        self.assertIn("Compared 1 tracked text file(s)", self.check(base))

        self.write("New File.cs", text)
        self.check(base, rejected=("New File.cs", "encoding or BOM changed"))

    def test_head_mode_uses_candidate_blobs_even_when_worktree_reverts_drift(self):
        self.write("Api.cs", b"first\r\nsecond\r\n")
        base = self.commit("Record CRLF base", "Api.cs")
        self.write("Api.cs", b"first\nchanged\n")
        head = self.commit("Change committed line endings", "Api.cs")
        self.write("Api.cs", b"first\r\nchanged\r\n")

        self.check(base)
        details = self.check(base, head=head, rejected=("CRLF to LF",))
        self.assertIn(f"base={base} candidate={head}", details)

    def test_compares_the_supplied_base_instead_of_the_previous_commit(self):
        self.write("Api.cs", b"first\nsecond\n")
        first = self.commit("Record LF base", "Api.cs")
        self.write("Api.cs", b"first\r\nsecond\r\n")
        later = self.commit("Convert to CRLF", "Api.cs")
        self.write("Api.cs", b"first\r\nchanged\r\n")
        head = self.commit("Edit the newer version", "Api.cs")

        self.check(first, head=head, rejected=("LF to CRLF",))
        self.check(later, head=head)

    def test_invalid_base_does_not_fall_back_to_head(self):
        self.write("Api.cs", b"unchanged\n")
        self.commit("Initial source", "Api.cs")

        self.check("no-such-base", rejected=("git rev-parse failed",))

    def test_binary_paths_are_skipped_and_text_corruption_is_detected(self):
        self.write(".gitattributes", b"Opaque.data -diff\n")
        self.write("Opaque.data", b"printable\n")
        self.write("Actual.bin", b"\x00\x87")
        self.write("Source.cs", b"printable\n")
        base = self.commit("Record different input forms", ".gitattributes", "Opaque.data", "Actual.bin", "Source.cs")
        self.write("Opaque.data", b"changed")
        self.write("Actual.bin", b"\x00\x86")
        self.write("Source.cs", b"\x80\x00")

        details = self.check(base, rejected=("Source.cs", "no longer readable"))
        self.assertIn("1 declared binary/LFS", details)
        self.assertIn("1 binary or unknown-encoding base files", details)
        self.assertNotIn("Opaque.data:", details)
        self.assertNotIn("Actual.bin:", details)

    def test_managed_gitlink_changes_are_counted_but_not_read_as_text(self):
        self.write("Anchor.txt", b"first\n")
        first = self.commit("Create an anchor object", "Anchor.txt")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{first},Packages/example")
        base = self.commit("Add Git link to fixture")

        self.git("update-index", "--cacheinfo", f"160000,{base},Packages/example")
        head = self.commit("Advance fixture Git link")
        details = self.check(base, head=head)
        self.assertIn("Compared 0 tracked text file(s) of 1 modified/renamed paths", details)
        self.assertIn("Skipped 1 non-regular", details)

    def test_checkout_with_eol_attribute_can_preserve_crlf_worktree_format(self):
        self.write(".gitattributes", b"Api.cs text eol=crlf\n")
        source = self.write("Api.cs", b"first\r\nsecond\r\n")
        base = self.commit("Store with Git line ending normalization", ".gitattributes", "Api.cs")
        self.assertEqual(b"first\r\nsecond\r\n", source.read_bytes())
        self.write("Api.cs", b"first\r\nchanged\r\n")

        details = self.check(base)
        self.assertIn("Compared 1 tracked text file(s)", details)


if __name__ == "__main__":
    unittest.main()
