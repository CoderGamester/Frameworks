#!/usr/bin/env python3
"""Check production C# documentation, naming and selected source conventions.

Run without paths to audit the Frameworks checkout. Pass --root and one or more
--path arguments to audit an explicit set of source files. With --base, report
new violations in C# files changed since that Git commit. Compiler diagnostics
own semantic checks such as the validity of documentation references.
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
from pathlib import Path
import xml.etree.ElementTree as ET

RULESET_VERSION = "Frameworks C# contributor rules"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_ROOTS = ("Packages", "Assets")
EXEMPT_AREAS = ("Tests", "Samples~", "Assets")

TYPE_KINDS = ("class", "struct", "interface", "enum", "record")
ACCESS = ("public", "private", "protected", "internal")
MODS = ("static", "abstract", "virtual", "override", "sealed", "readonly", "const",
        "async", "extern", "unsafe", "new", "partial", "volatile", "event", "delegate",
        "implicit", "explicit", "fixed", "required", "ref")
CONTROL = {"if", "else", "for", "foreach", "while", "do", "switch", "case", "default",
           "try", "catch", "finally", "using", "lock", "return", "throw", "yield",
           "break", "continue", "goto", "checked", "unchecked", "await", "when", "nameof",
           "typeof", "sizeof", "get", "set", "add", "remove", "value", "this", "base"}

STYLE_PREFERENCES = {
    "B": "private field carries a doc comment",
    "D": "private member carries a doc comment",
    "E": "operator missing doc",
    "F": "type missing doc",
    "G": "property missing doc",
    "H": "method missing doc",
    "I": "event missing doc",
    "J": "<remarks> without <summary>",
    "O": "private field is not _camelCase",
    "P": "private const is not PascalCase",
    "T": "private method is not PascalCase",
}

RULE_TITLES = {
    **STYLE_PREFERENCES,
    "Q": "malformed XML documentation",
    "R": "goto is forbidden",
    "S": "use a block-scoped namespace and avoid global usings",
}

# AGENTS.md gives private fields `_camelCase` and says explicitly that static fields are included,
# and gives private constants plain PascalCase. `const` is therefore the only carve-out: static,
# static readonly, readonly, volatile, and [SerializeField] fields are all private fields.
FIELD_NAME = re.compile(r"^_[a-z][A-Za-z0-9]*$")
CONST_NAME = re.compile(r"^[A-Z][A-Za-z0-9]*$")


# --------------------------------------------------------------------------- parse
def preprocess(text):
    """Return (stream, docs): a (char, line) stream with comments/strings neutralised,
    and {line: text} for every `///` line."""
    stream, docs, plain_comments = [], {}, set()
    line, i, n = 1, 0, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            stream.append((" ", line - 1))
            i += 1
            continue
        if c == "/" and i + 1 < n:
            if text[i + 1] == "/":
                j = text.find("\n", i)
                j = n if j == -1 else j
                seg = text[i:j]
                if seg.startswith("///"):
                    docs[line] = seg.strip()
                else:
                    plain_comments.add(line)
                i = j
                continue
            if text[i + 1] == "*":
                j = text.find("*/", i + 2)
                j = n if j == -1 else j + 2
                line += text.count("\n", i, j)
                stream.append((" ", line))
                i = j
                continue
        if c == '"' and text[i - 1:i] == "@":
            j = i + 1
            while j < n:
                if text[j] == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            line += text.count("\n", i, j)
            stream.append(('"', line))
            i = j + 1
            continue
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "\n":
                    break
                j += 1
            stream.append(('"', line))
            i = j + 1
            continue
        if c == "'":
            j = i + 1
            while j < n and text[j] != "'":
                if text[j] == "\\":
                    j += 2
                    continue
                j += 1
            stream.append(("'", line))
            i = j + 1
            continue
        if c == "#":
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        stream.append((c, line))
        i += 1
    return stream, docs, plain_comments


def strip_attrs(head):
    h = head.strip()
    while h.startswith("["):
        d = 0
        for i, ch in enumerate(h):
            if ch == "[":
                d += 1
            elif ch == "]":
                d -= 1
                if d == 0:
                    h = h[i + 1:].strip()
                    break
        else:
            break
    return h


def top_index(head, token):
    """Index of `token` at bracket depth 0, else -1. The token test must precede the
    depth update or a search for '(' can never match."""
    d = i = 0
    while i < len(head):
        if d == 0 and head.startswith(token, i):
            return i
        ch = head[i]
        if ch in "([":
            d += 1
        elif ch in ")]":
            d -= 1
        i += 1
    return -1


def access_of(head, owner_kind):
    acc = set()
    for t in re.findall(r'[A-Za-z_]\w*', head.split("(")[0]):
        if t in ACCESS:
            acc.add(t)
        elif t in MODS or t in TYPE_KINDS:
            continue
        else:
            break
    if not acc:
        return "public" if owner_kind == "interface" else ("internal" if owner_kind is None else "private")
    if {"private", "protected"}.issubset(acc):
        return "internal"
    for a in ("protected", "public", "internal"):
        if a in acc:
            return a
    return "private"


class Decl:
    __slots__ = ("kind", "name", "access", "line", "path", "doc", "owner", "owner_kind", "raw",
                 "enclosing")


def parameter_list(signature, modifiers):
    first = top_index(signature, "(")
    if first < 0 or any(word not in modifiers for word in signature[:first].split()):
        return first
    # A tuple return type can be the first parenthesized expression in a declaration.
    depth = 1
    for index in range(first + 1, len(signature)):
        depth += (signature[index] == "(") - (signature[index] == ")")
        if depth == 0:
            suffix = index + 1
            offset = top_index(signature[suffix:], "(")
            return suffix + offset if offset >= 0 else -1
    return -1


def parse(path, rel):
    return parse_source(Path(path).read_text(encoding="utf-8-sig"), rel)


def parse_source(text, rel):
    if re.search(r"^\s*//[/ ]*<(?:auto-generated|autogenerated)\b", text, re.MULTILINE | re.IGNORECASE):
        return []
    stream, docs, plain_comments = preprocess(text)
    decls, stack = [], []
    depth = bdepth = 0
    head, head_line, arrow = "", None, -1

    def emit(kind, name, acc, ln, body, owner, owner_kind, doclines):
        d = Decl()
        d.kind, d.name, d.access, d.line, d.path = kind, name, acc, ln, rel
        d.doc, d.owner, d.owner_kind, d.raw = doclines, owner, owner_kind, body[:200]
        # Effective accessibility is bounded by every enclosing type: a `public` member of an
        # `internal` interface is not reachable outside the assembly, so it is not consumer API.
        d.enclosing = tuple(e.get("access", "public") for e in stack if e["kind"] in TYPE_KINDS)
        decls.append(d)

    def handle(body_raw, term, ln, arrow_idx):
        nonlocal depth
        owner_e = stack[-1] if stack and stack[-1]["kind"] in TYPE_KINDS else None
        owner = owner_e["name"] if owner_e else None
        owner_kind = owner_e["kind"] if owner_e else None
        at_member = bool(owner_e) and depth == owner_e["body_depth"]
        at_ns = (not stack) or (stack[-1]["kind"] == "namespace" and depth == stack[-1]["body_depth"])
        in_enum = bool(stack) and stack[-1]["kind"] == "enum" and depth == stack[-1]["body_depth"]

        body = strip_attrs(body_raw)
        if not body:
            return
        # `public List<T> Foo { get; } = new();` flushes twice: once at the accessor brace (the real
        # property) and again at the initializer tail, which starts at the `=`. The tail carries the
        # same preceding doc lines, so without this it emits a phantom unnamed private field and
        # reports the property's doc as rule B.
        if body.lstrip().startswith("="):
            return
        doclines = []
        k = ln - 1
        while k in docs or k in plain_comments:
            if k in docs:
                doclines.append(docs[k])
            k -= 1
        doclines.reverse()

        m = re.match(r'namespace\s+([\w.]+)', body)
        if m:
            if term == "{":
                stack.append({"kind": "namespace", "name": m.group(1), "body_depth": depth + 1})
            return
        if in_enum:
            nm = re.match(r'([A-Za-z_]\w*)', body)
            if nm:
                emit("enumvalue", nm.group(1), "public", ln, body, owner, owner_kind, doclines)
            return
        if not (at_member or at_ns):
            return

        tm = re.search(r'\b(class|struct|interface|enum|record)\s+([A-Za-z_]\w*)', body)
        if tm:
            pre = body[:tm.start()]
            if not any(x in pre for x in ("where", "(", "=", ":")):
                kind, name = tm.group(1), tm.group(2)
                acc_t = access_of(body, owner_kind)
                emit("type:" + kind, name, acc_t, ln, body, owner, owner_kind, doclines)
                if term == "{":
                    stack.append({"kind": kind, "name": name, "body_depth": depth + 1, "access": acc_t})
                return

        mod_re = "|".join(ACCESS + MODS)
        if re.match(r'(?:(?:' + mod_re + r')\s+)*delegate\b', body):
            nm = re.search(r'([A-Za-z_]\w*)\s*(?:<[^()]*>)?\s*\(', body)
            emit("delegate", nm.group(1) if nm else "?", access_of(body, owner_kind), ln, body, owner, owner_kind, doclines)
            return
        if not at_member:
            return
        if re.match(r'(?:(?:' + mod_re + r')\s+)*event\b', body):
            nm = re.findall(r'([A-Za-z_]\w*)', body.split("=")[0])
            emit("event", nm[-1] if nm else "?", access_of(body, owner_kind), ln, body, owner, owner_kind, doclines)
            return

        # The `=>` position must be found in `body`, not carried in from the raw accumulated
        # head: the head keeps its leading whitespace, so an index taken there overshoots the
        # stripped body and leaves the arrow inside `sig`, where `=>` then reads as an
        # assignment and every expression-bodied property is misfiled as a field.
        arrow_pos = top_index(body, "=>")
        sig = body if arrow_pos < 0 else body[:arrow_pos]
        eq, par = top_index(sig, "="), parameter_list(sig, ACCESS + MODS)
        acc = access_of(body, owner_kind)

        # explicit interface implementation (`void IFoo.Bar()`) has no access modifier
        # by language rule but is part of the public surface, so it is not "private".
        name_part = (sig[:par] if par >= 0 else sig).strip()
        if acc == "private" and re.search(r'\b[A-Za-z_]\w*(?:<[^()]*>)?\s*\.\s*[A-Za-z_]\w*$', name_part):
            acc = "explicit-impl"

        if "this[" in sig.replace(" ", ""):
            emit("property", "this[]", acc, ln, body, owner, owner_kind, doclines)
            return
        operator = re.search(r'(?<!\S)operator\b\s*(.+)$', name_part) if par >= 0 else None
        if operator:
            emit("operator", operator.group(1).strip(), acc, ln, body, owner, owner_kind, doclines)
            return
        if eq >= 0 and (par < 0 or eq < par):
            nm = re.findall(r'([A-Za-z_]\w*)', sig[:eq])
            emit("field", nm[-1] if nm else "?", acc, ln, body, owner, owner_kind, doclines)
            return
        if par >= 0:
            if owner and re.match(r'(?:(?:' + mod_re + r')\s+)*~?' + re.escape(owner) + r'\s*(?:<[^()]*>)?\s*\(', sig):
                emit("ctor", owner, acc, ln, body, owner, owner_kind, doclines)
                return
            if sig.lstrip().startswith("~"):
                emit("ctor", owner or "?", "private", ln, body, owner, owner_kind, doclines)
                return
            nm = re.search(r'([A-Za-z_]\w*)\s*(?:<[^()]*>)?$', name_part)
            if nm and nm.group(1) not in CONTROL and nm.group(1) not in ACCESS + MODS:
                emit("method", nm.group(1), acc, ln, body, owner, owner_kind, doclines)
            return
        nm = re.findall(r'([A-Za-z_]\w*)', sig)
        name = nm[-1] if nm else "?"
        if term == "{" or arrow_pos >= 0:
            emit("property", name, acc, ln, body, owner, owner_kind, doclines)
        elif term == ";":
            emit("field", name, acc, ln, body, owner, owner_kind, doclines)

    def flush(term):
        nonlocal head, head_line, arrow
        h = head.strip()
        if h and head_line is not None:
            handle(h, term, head_line, arrow)
        head, head_line, arrow = "", None, -1

    i, N = 0, len(stream)
    while i < N:
        ch, ln = stream[i]
        if head_line is None and not ch.isspace():
            head_line = ln
        if ch in "([":
            bdepth += 1
        elif ch in ")]":
            bdepth -= 1
        if bdepth == 0:
            if ch == "=" and i + 1 < N and stream[i + 1][0] == ">" and arrow < 0:
                arrow = len(head)
            if ch == "{":
                flush("{")
                depth += 1
                i += 1
                continue
            if ch == "}":
                flush(None)
                depth -= 1
                while stack and stack[-1]["body_depth"] > depth:
                    stack.pop()
                i += 1
                continue
            if ch == ";":
                flush(";")
                i += 1
                continue
            if ch == "," and stack and stack[-1]["kind"] == "enum" and depth == stack[-1]["body_depth"]:
                flush(",")
                i += 1
                continue
        head += ch
        i += 1
    return decls


# ------------------------------------------------------------------------ evaluate
DOC_KINDS = ("method", "property", "delegate", "operator", "event")


def area_of(rel):
    parts = rel.split(os.sep)
    if parts[0] == "Assets":
        return "Assets", "Assets"
    pkg = parts[1] if len(parts) > 1 else "?"
    for marker in ("Samples~", "Tests", "Editor"):
        if marker in parts:
            return pkg, marker
    return pkg, "Runtime"


VISIBLE = ("public", "protected")
RESTRICTIVENESS = {"public": 0, "protected": 1, "internal": 2, "private": 3}


def effective_access(d):
    """The narrowest of the member's own access and every enclosing type's."""
    return max((d.access,) + d.enclosing, key=lambda a: RESTRICTIVENESS.get(a, 0))


def is_consumer_api(declaration):
    return effective_access(declaration) in VISIBLE


def evaluate(decls):
    out = collections.defaultdict(list)
    counted = collections.Counter()
    for d in decls:
        _, area = area_of(d.path)
        exempt = area in EXEMPT_AREAS
        effective = effective_access(d)
        location = (d.path, d.line, f"{d.owner + '.' if d.owner else ''}{d.name}")

        def add(rule):
            counted[(rule, area)] += 1
            if not exempt:
                out[rule].append(location)

        if d.kind == "field" and d.access == "private" and d.name != "?":
            modifiers = d.raw.split("=", 1)[0]
            is_constant = re.search(r"\bconst\b", modifiers)
            if is_constant and not CONST_NAME.match(d.name):
                add("P")
            if not is_constant and not FIELD_NAME.match(d.name):
                add("O")
        if (d.kind == "method" and d.access == "private" and not CONST_NAME.fullmatch(d.name)
                and not re.search(r"\bextern\b", d.raw)):
            add("T")

        if effective == "private":
            if d.doc:
                add("B" if d.kind == "field" else "D")
            continue

        requires_summary = is_consumer_api(d) and (d.kind in DOC_KINDS or d.kind.startswith("type:"))
        if not d.doc:
            if requires_summary:
                add({"operator": "E", "property": "G", "method": "H", "event": "I"}.get(d.kind, "F"))
            continue

        markup = "\n".join(line[3:] for line in d.doc)
        try:
            xml = ET.fromstring(f"<doc>{markup}</doc>")
        except ET.ParseError:
            add("Q")
            continue
        summary = xml.find("summary")
        has_summary = summary is not None and (len(summary) or (summary.text or "").strip())
        if requires_summary and not has_summary and xml.find("inheritdoc") is None:
            add("J")
    return out, counted


# §6.6's member order gives Unity's message methods their own slot BEFORE "methods by access",
# so a private Unity callback does not open the private block and cannot strand a later
# `internal` member. Without this, OnDestroy / Update / OnEnable false-positive rule N.
UNITY_MESSAGES = {
    "Awake", "Start", "Update", "LateUpdate", "FixedUpdate", "OnEnable", "OnDisable",
    "OnDestroy", "OnGUI", "OnValidate", "Reset", "OnApplicationFocus", "OnApplicationPause",
    "OnApplicationQuit", "OnBecameVisible", "OnBecameInvisible", "OnTransformParentChanged",
    "OnBeforeTransformParentChanged", "OnRectTransformDimensionsChange", "OnCanvasGroupChanged",
    "OnDidApplyAnimationProperties", "OnTriggerEnter", "OnTriggerExit", "OnTriggerStay",
    "OnCollisionEnter", "OnCollisionExit", "OnCollisionStay", "OnMouseDown", "OnMouseUp",
    "OnMouseEnter", "OnMouseExit", "OnMouseOver", "OnMouseDrag", "OnMouseUpAsButton",
    "OnDrawGizmos", "OnDrawGizmosSelected", "OnPreRender", "OnPostRender", "OnPreCull",
    "OnRenderObject", "OnWillRenderObject", "OnRenderImage", "OnAnimatorMove", "OnAnimatorIK",
    "OnParticleCollision", "OnParticleTrigger", "OnAudioFilterRead", "OnJointBreak",
    "OnControllerColliderHit", "OnLevelWasLoaded", "OnPlayerConnected", "OnServerInitialized",
    "CreateGUI", "CreateInspectorGUI", "CreatePropertyGUI", "OnInspectorGUI", "OnSceneGUI",
    "OnPreprocessBuild", "OnPostprocessBuild", "OnAfterDeserialize", "OnBeforeSerialize",
}


def ordering(decls):
    """Return member-order candidates and method-access advisories."""
    groups = collections.defaultdict(list)
    for d in decls:
        if d.kind == "method" and d.owner and d.access in ACCESS:
            groups[(d.path, d.owner)].append(d)
    rank = {"public": 0, "internal": 1, "protected": 2, "private": 3}
    gated, advisory = [], []
    for (path, owner), ms in groups.items():
        pkg, sub = area_of(path)
        if sub in EXEMPT_AREAS:
            continue
        ms.sort(key=lambda x: x.line)
        seen_private = None
        for d in ms:
            if d.access == "private":
                # `[DllImport] private static extern` P/Invoke declarations sit with the interop surface
                # at the top of the type, not in the private-methods block, so they cannot strand a
                # later `internal` member either.
                if d.name not in UNITY_MESSAGES and not re.search(r'\bextern\b', d.raw):
                    seen_private = d.line
            elif d.access == "internal" and seen_private is not None:
                gated.append((path, d.line, f"{owner}.{d.name} internal after private@{seen_private}"))
        worst, wname, wline = -1, None, None
        for d in ms:
            r = rank[d.access]
            if r < worst:
                advisory.append((path, d.line, f"{owner}.{d.name} [{d.access}] after [{wname}]@{wline}"))
                break
            if r > worst:
                worst, wname, wline = r, d.access, d.line
    return gated, advisory


# -------------------------------------------------------------------------- report
def syntax_findings(path, rel):
    return syntax_findings_in(Path(path).read_text(encoding="utf-8-sig"), rel)


def syntax_findings_in(text, rel):
    if re.search(r"^\s*//[/ ]*<(?:auto-generated|autogenerated)\b", text, re.MULTILINE | re.IGNORECASE):
        return []
    stream, _, _ = preprocess(text)
    code = "".join(char for char, _ in stream)
    rules = {
        "R": r"(?<![\w@])goto(?!\w)",
        "S": r"\b(?:global\s+using\b|namespace\s+[\w.]+\s*;)",
    }
    return [(rule, (rel, stream[match.start()][1], match.group(0)))
            for rule, pattern in rules.items() for match in re.finditer(pattern, code)]


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip())
    return result.stdout


def changed_sources(root, base):
    revision = git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").decode().strip()
    subjects = iter(os.fsdecode(git(root, "diff", "--name-status", "--find-renames", "-z", revision, "--")).split("\0")[:-1])
    paths = {}
    for status in subjects:
        old = next(subjects)
        new = next(subjects) if status[0] in "RC" else old
        if status[0] in "AMRC" and new.endswith(".cs") and (root / new).is_file():
            paths[new] = old if status[0] in "MR" and old.endswith(".cs") else None
    return revision, paths


def new_findings(root, revision, changed, findings):
    previous = collections.Counter()
    for rel, old in sorted(changed.items()):
        if old is None:
            continue
        text = git(root, "show", f"{revision}:{old}").decode("utf-8-sig")
        rules, _ = evaluate(parse_source(text, old))
        for rule, rows in rules.items():
            previous.update((rule, rel, label) for _, _, label in rows)
        if area_of(old)[1] not in EXEMPT_AREAS:
            previous.update((rule, rel, label) for rule, (_, _, label) in syntax_findings_in(text, old))
    current = collections.defaultdict(list)
    for rule, rows in findings.items():
        for rel, line, label in rows:
            identity = (rule, rel, label)
            if previous[identity]:
                previous[identity] -= 1
            else:
                current[rule].append((rel, line, label))
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(ROOT))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--path", type=Path, action="append", help="C# path relative to --root, repeatable")
    scope.add_argument("--base", help="Report new violations compared with this Git commit")
    parser.add_argument("--warn-style", action="store_true", help="warn on naming and documentation preferences")
    parser.add_argument("--advisory", action="store_true", help="print the member-ordering report")
    parser.add_argument("--json", metavar="PATH", help="write all findings as JSON")
    parser.add_argument("--list", nargs="*", metavar="RULE", help="print every finding for these rule ids")
    args = parser.parse_args()
    root = args.root.resolve()

    if args.base:
        try:
            revision, changed = changed_sources(root, args.base)
        except (OSError, ValueError) as error:
            parser.error(f"cannot compare C# against {args.base}: {error}")
        paths = {root / path for path in changed}
        print(f"C# changes since {revision} in {root}: {len(paths)} files")
        if not paths:
            return 0
    elif args.path:
        paths = { (root / path).resolve() for path in args.path }
        if any(not path.is_relative_to(root) or path.suffix != ".cs" or not path.is_file() for path in paths):
            parser.error("--path must identify an existing C# file inside --root")
    else:
        paths = {path for base in SCAN_ROOTS for path in (root / base).rglob("*.cs")
                 if not {"Library", "obj", "bin", ".git"}.intersection(path.relative_to(root).parts)}
    files = sorted((str(path), str(path.relative_to(root))) for path in paths)
    if not files:
        parser.error("No C# input files")

    decls = []
    syntax = []
    parse_errors = []
    for path, rel in files:
        try:
            decls.extend(parse(path, rel))
            if area_of(rel)[1] not in EXEMPT_AREAS:
                syntax.extend(syntax_findings(path, rel))
        except (OSError, UnicodeError, IndexError, ValueError) as error:
            parse_errors.append((rel, str(error)))
            print(f"PARSE FAIL {rel}: {error}", file=sys.stderr)

    out, counted = evaluate(decls)
    _, advisory = ordering(decls)
    for rule, finding in syntax:
        out[rule].append(finding)
    if args.base:
        try:
            out = new_findings(root, revision, changed, out)
        except (OSError, ValueError) as error:
            parser.error(f"cannot read baseline C# at {revision}: {error}")

    # §2.2: a verifier must name what it inspected, not just return a verdict.
    print(f"style-audit — ruleset: {RULESET_VERSION}")
    print(f"scanned: {len(files)} .cs files under {'/, '.join(SCAN_ROOTS)}/  ->  {len(decls)} declarations")
    print("checked areas: Runtime, Editor")
    print()

    total = sum(len(v) for v in out.values())
    print(f"{'rule':5} {'found':>6} {'exempt':>7}  description")
    print("-" * 78)
    for rule in sorted(RULE_TITLES):
        g = len(out.get(rule, []))
        ex = sum(
            n for (r, sub), n in counted.items() if r == rule and sub in EXEMPT_AREAS)
        if g or ex:
            print(f"{rule:5} {g:6d} {ex:7d}  {RULE_TITLES[rule]}")
    print("-" * 78)
    print(f"{'TOTAL':5} {total:6d}")
    print()

    if total:
        print("by package / area:")
        per = collections.Counter()
        for rule, v in out.items():
            for p, _, _ in v:
                pkg, sub = area_of(p)
                per[(pkg, sub)] += 1
        for (pkg, sub), n in sorted(per.items(), key=lambda x: -x[1]):
            print(f"   {n:5d}  {pkg}/{sub}")
        print()
        print("worst files:")
        fc = collections.Counter(p for v in out.values() for p, _, _ in v)
        for f, n in fc.most_common(10):
            print(f"   {n:5d}  {f}")
        print()

    if args.list is not None:
        wanted = args.list or sorted(out)
        for rule in wanted:
            v = out.get(rule, [])
            print(f"=== {rule}: {RULE_TITLES.get(rule, '?')} ({len(v)})")
            for p, ln, label in sorted(v):
                print(f"   {p}:{ln}  {label}")
        print()

    if args.advisory:
        print(f"ADVISORY — access-order (NOT gated; does not model the Unity-callback slot,")
        print(f"so CreateGUI / Dispose / OnValidate false-positive): {len(advisory)} types")
        for p, ln, label in advisory[:40]:
            print(f"   {p}:{ln}  {label}")
        print()

    if args.json:
        payload = {"ruleset": RULESET_VERSION, "files": len(files), "declarations": len(decls),
                   "findings": {k: [list(x) for x in v] for k, v in out.items()},
                   "advisory_access_order": [list(x) for x in advisory],
                   "parse_errors": [list(x) for x in parse_errors]}
        with open(args.json, "w") as f:
            json.dump(payload, f, indent=1)
        print(f"wrote {args.json}")

    if parse_errors:
        print(f"FAIL: unable to parse {len(parse_errors)} input file(s)")
        return 1
    if args.warn_style:
        for rule in STYLE_PREFERENCES:
            findings = out.get(rule, [])
            if findings:
                print(f"::warning::{RULE_TITLES[rule]} ({len(findings)})")
                total -= len(findings)
    if total:
        print(f"FAIL: {total} violation(s) of {RULESET_VERSION}")
        return 1
    print(f"PASS: 0 blocking violations across {len(files)} files ({RULESET_VERSION})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
