#!/usr/bin/env python3
"""Resolve the `// RCR:` anchors in package tests against the production code they name.

An RCR line is a claim about production: change this snippet in this file and the test goes RED.
Nothing compiles it, so a rename silently turns it into a claim about code that no longer exists,
and the next reader trusts it. This resolves both halves without Unity, so rot fails in the commit
that causes it. New checks can name an exact declaration and a diagnostic:

    // RCR: Foo.cs method:Foo.Go — change `return true;` to `return false;` → RED (expected True).

Declaration kinds are method, property, field, event, ctor, and type. Use Type.Member
for a member, or Type alone for a ctor or type. This checks source and record shape.
The empirical harness supplies the actual assertion failure.

    python3 Tools/rcr-anchor-check.py [--root . | --package path]
    python3 Tools/rcr-anchor-check.py --self-test
"""
from __future__ import annotations

import argparse
import functools
import pathlib
import re
import runpy
import sys
import tempfile

TEST_GLOB = "Packages/com.gamelovers.*/Tests/**/*.cs"
RCR_LINE = re.compile(r"^\s*//\s*RCR:\s*(.*)$")
COMMENT_LINE = re.compile(r"^\s*//\s?(.*)$")
ADMIT_LINE = re.compile(r"^\s*//\s*ADMIT:")
# "no isolated red", "none claimed": a deliberate statement that nothing was mutated.
NO_CLAIM = re.compile(r"^(?:none|no)\b", re.IGNORECASE)
CANONICAL_HEAD = re.compile(r"^(\S+\.cs)\s+(\S+)")
CHANGE_SNIPPET = re.compile(r"change\s+`([^`]+)`")
MIN_PREFIX = 8

TYPED_TARGET = re.compile(r"(?P<kind>[a-z]+):(?P<owner>[A-Za-z_]\w*)(?:\.(?P<member>[A-Za-z_]\w*))?$")
TYPED_MUTATION = re.compile(
    r"\s+—\s+change\s+`([^`]+)`\s+to\s+`([^`]*)`\s+→\s+RED\s+\((\S.*?)\)(?:[.\s]|$)"
)
MEMBER_KINDS = {"method", "property", "field", "event"}
CSHARP_TOKENS = re.compile(
    r"(?P<ignore>//[^\n]*|/\*[\s\S]*?\*/|(?m:^[ \t]*\#[^\n]*))"
    r"|(?:\$@|@\$|@)\"(?:\"\"|[^\"])*\""
    r"|\$?\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
    r"|@?\w+|=>|[^\s]"
)


def collapse(text):
    # Compare with whitespace removed, not merely collapsed: a long snippet wraps across comment
    # lines and the join lands a space mid-token, so `if (!activity` + `.IsCompleted)` must still
    # match `if (!activity.IsCompleted)`. Indentation differences fall out for free.
    return "".join(text.split())


def anchor_blocks(text: str):
    """Yield (line-number, joined-text) for each RCR block, following its continuation comments."""
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = RCR_LINE.match(lines[index])
        if not match:
            index += 1
            continue
        start = index + 1
        parts = [match.group(1).strip()]
        index += 1
        while index < len(lines):
            following = COMMENT_LINE.match(lines[index])
            if not following or RCR_LINE.match(lines[index]) or ADMIT_LINE.match(lines[index]):
                break
            parts.append(following.group(1).strip())
            index += 1
        yield start, " ".join(part for part in parts if part)


def production_files(package: pathlib.Path) -> dict[str, list[pathlib.Path]]:
    by_name: dict[str, list[pathlib.Path]] = {}
    for path in package.rglob("*.cs"):
        relative = path.relative_to(package).parts
        if "Tests" in relative or any(part.endswith("Samples~") for part in relative):
            continue
        by_name.setdefault(path.name, []).append(path)
    return by_name


@functools.lru_cache(maxsize=1)
def declaration_parser():
    """Use the host's declaration parser so the two checks recognize the same C#."""
    return runpy.run_path(str(pathlib.Path(__file__).with_name("style-audit.py")))["parse"]


def csharp_tokens(text):
    return tuple(token.group() for token in CSHARP_TOKENS.finditer(text) if token.lastgroup != "ignore")


def matches_at(tokens, pattern):
    return (
        offset for offset in range(len(tokens) - len(pattern) + 1)
        if tokens[offset:offset + len(pattern)] == pattern
    )


def declaration_tokens(lines, declaration):
    """Get code through the declaration's matching body or terminating semicolon."""
    source = "".join(lines[declaration.line - 1:])
    lexemes = [token for token in CSHARP_TOKENS.finditer(source) if token.lastgroup != "ignore"]
    tokens = tuple(token.group() for token in lexemes)
    raw = csharp_tokens(declaration.raw)
    stop = next((index for index, token in enumerate(raw) if token in ("=", "=>")), len(raw))
    marker = raw[:stop]
    origins = matches_at(tokens, marker) if marker else iter(())
    start, same_line_candidate = next(origins, None), next(origins, None)
    if start is None:
        return ()
    if same_line_candidate is not None:
        between = source[lexemes[start].start():lexemes[same_line_candidate].start()]
        if "\n" not in between:
            return ()
    braces = brackets = 0
    expression = False
    for index in range(start, len(tokens)):
        token = tokens[index]
        if token in ("(", "["):
            brackets += 1
        elif token in (")", "]"):
            brackets -= 1
        if brackets:
            continue
        if token == "{":
            braces += 1
        elif token == "}":
            braces -= 1
            if braces == 0 and not expression and tokens[index + 1:index + 2] != ("=",):
                return tokens[start:index + 1]
            if braces < 0:
                break
        elif braces == 0 and token == ";":
            return tokens[start:index + 1]
        elif braces == 0 and token in ("=", "=>"):
            expression = True
    return ()


@functools.lru_cache(maxsize=None)
def parsed_declarations(path, source):
    return declaration_parser()(path, str(path))


def check_typed_target(block, head, path, source):
    selector = head.group(2)
    target = TYPED_TARGET.fullmatch(selector)
    if not target:
        return f"invalid typed declaration {selector!r}; use kind:Type.Member, ctor:Type, or type:Type"
    kind, owner, member = target.groups()
    if not ((kind in MEMBER_KINDS and member) or (kind in ("type", "ctor") and member is None)):
        return f"invalid typed declaration {selector!r}; use kind:Type.Member, ctor:Type, or type:Type"
    mutation = TYPED_MUTATION.match(block, head.end())
    if not mutation:
        return "typed RCR requires a change, replacement, and → RED (assertion diagnostic)"
    before, after, diagnostic = mutation.groups()
    expected = csharp_tokens(before)
    if not expected or expected == csharp_tokens(after) or not diagnostic.strip():
        return "typed RCR requires an effective code change and a non-empty assertion diagnostic"

    lines = source.splitlines(keepends=True)
    declarations = parsed_declarations(path, source)
    if kind == "type":
        candidates = [d for d in declarations if d.kind.startswith("type:") and d.name == owner]
    elif kind == "ctor":
        candidates = [d for d in declarations if d.kind == "ctor" and d.name == owner]
    else:
        candidates = [d for d in declarations if d.kind == kind and d.owner == owner and d.name == member]
    if not candidates:
        return f"typed declaration {selector!r} does not exist in {path.name}"
    matches = sum(
        1 for declaration in candidates
        for _ in matches_at(declaration_tokens(lines, declaration), expected)
    )
    if matches != 1:
        return f"mutation snippet for {selector!r} occurs {matches} times in its declaration(s) in {path.name}"
    return None


def check_block(block: str, by_name: dict[str, list[pathlib.Path]]) -> str | None:
    if NO_CLAIM.match(block):
        return None
    head = CANONICAL_HEAD.match(block)
    if not head:
        return ("non-canonical head; the shared test block prescribes `<file>.cs <symbol> — <mutation>`, "
                f"got {block[:60]!r}")
    name = head.group(1)
    candidates = by_name.get(name, [])
    if not candidates:
        return f"cites {name}, which does not exist in this package outside Tests/"
    if len(candidates) > 1:
        return f"cites {name}, which is ambiguous: {[str(c) for c in candidates]}"
    path = candidates[0]
    if ":" in head.group(2):
        source = path.read_text(encoding="utf-8-sig")
        return check_typed_target(block, head, path, source)
    snippet_match = CHANGE_SNIPPET.search(block)
    if not snippet_match:
        return None
    snippet = snippet_match.group(1)
    body = collapse(path.read_text(encoding="utf-8", errors="replace"))
    if "..." in snippet:
        # An elided snippet can only be checked up to the elision.
        prefix = snippet.split("...", 1)[0].rstrip()
        if len(prefix.strip()) < MIN_PREFIX:
            return None
        if collapse(prefix) not in body:
            return f"snippet prefix {prefix!r} does not occur in {name}"
        return None
    if collapse(snippet) not in body:
        return f"snippet {snippet!r} does not occur in {name}"
    return None


def check(root: pathlib.Path, package_root: pathlib.Path | None = None) -> tuple[list[str], int, int]:
    failures: list[str] = []
    anchors = checked = 0
    packages = [package_root] if package_root is not None else sorted(root.glob("Packages/com.gamelovers.*"))
    for package in packages:
        tests = package / "Tests"
        if not tests.is_dir():
            continue
        by_name = production_files(package)
        for path in sorted(tests.rglob("*.cs")):
            text = path.read_text(encoding="utf-8", errors="replace")
            for line, block in anchor_blocks(text):
                anchors += 1
                if CHANGE_SNIPPET.search(block):
                    checked += 1
                problem = check_block(block, by_name)
                if problem:
                    failures.append(f"{path.relative_to(root)}:{line}: {problem}")
    return failures, anchors, checked


def self_test() -> int:
    with tempfile.TemporaryDirectory() as scratch:
        root = pathlib.Path(scratch)
        package = root / "Packages" / "com.gamelovers.fixture"
        (package / "Runtime" / "Internal").mkdir(parents=True)
        (package / "Tests" / "Editor").mkdir(parents=True)
        (package / "Runtime" / "Internal" / "Foo.cs").write_text(
            "class Foo { void Go() { if (!activity.IsCompleted) { Do(a, b); } } void Other() { Do(c, d); } }\n",
            encoding="utf-8")
        tests = package / "Tests" / "Editor" / "FooTest.cs"

        def run(body: str) -> list[str]:
            tests.write_text(body, encoding="utf-8")
            return check(root)[0]

        cases = [
            ("// RCR: Foo.cs Go — change `if (!activity.IsCompleted)` to `if (true)` → RED\n", False),
            ("// RCR: Foo.cs Go — change `if (!_activity.IsCompleted)` to `if (true)` → RED\n", True),
            ("// RCR: Bar.cs Go — change `if (true)` to `if (false)` → RED\n", True),
            ("// RCR: none claimed for this fixture\n", False),
            ("// RCR: no isolated red\n", False),
            ("// RCR: Foo.cs Go — change `Do(a, ...)` to nothing → RED\n", False),
            ("// RCR: Foo.Go — skip the thing → RED\n", True),
            ("// RCR: Foo.cs Go — change `if (!activity\n// .IsCompleted)` to `if (true)` → RED\n", False),
            ("// RCR: Foo.cs method:Foo.Go — change `Do(a, b);` to `// ignored` → RED (Expected: 1)\n", False),
            ("// RCR: Foo.cs property:Foo.Go — change `Do(a, b);` to `// ignored` → RED (Expected: 1)\n", True),
            ("// RCR: Foo.cs method:Foo.Go — change `Do(c, d);` to `// ignored` → RED (Expected: 1)\n", True),
            ("// RCR: Foo.cs method:Foo.Go — change `Do(a, b);` to `// ignored` → GREEN\n", True),
        ]
        for body, should_fail in cases:
            failed = bool(run(body))
            if failed != should_fail:
                verb = "accepted" if should_fail else "rejected"
                print(f"SELF-TEST FAILED: {verb} {body.strip()!r}", file=sys.stderr)
                return 1
    print(f"SELF-TEST PASSED: {len(cases)} legacy and typed anchor cases")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd())
    scope.add_argument("--package", type=pathlib.Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    package = args.package.resolve() if args.package else None
    if package and not (package / "package.json").is_file():
        parser.error("--package must point to a Unity package root")
    failures, anchors, checked = check(package or args.root.resolve(), package)
    print(f"anchors={anchors} checked-snippets={checked}")
    for failure in failures:
        print(f"ERROR: {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
