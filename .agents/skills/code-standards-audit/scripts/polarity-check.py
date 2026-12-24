#!/usr/bin/env python3
"""Polarity-test Tools/style-audit.py: assert it flags what it must AND stays silent where it must.

A counting tool's false negatives are invisible and its false positives cause destructive edits, so
a fixture has to pin both directions. Every case below corresponds to a defect the checker actually
had -- see the bug-class table in SKILL.md. When a new class is found, add a case here rather than
only patching the parser, or the next rewrite reintroduces it.

Two kinds of case, and the split is deliberate:

  MUST-FLAG  -> tested against SYNTHETIC snippets parsed in memory. A clean repo contains no
                violations by definition, so anchoring these to live files makes them
                unsatisfiable the moment the audit reaches zero. (That is not hypothetical: the
                first version of this script anchored the private-field case to `floatP._raw`,
                whose doc comment the audit itself had removed hours earlier.)
  MUST-BE-SILENT -> tested against LIVE repo files. Asserting silence stays valid forever, and
                these are the cases where a false positive would drive a destructive edit.

Nothing here writes to the repo -- snippets are parsed via style-audit's own parse()/evaluate()
with a fabricated relative path, so no file is created under Packages/ where a concurrent
`git add -A` could sweep it up.

Usage:
    python3 .agents/skills/code-standards-audit/scripts/polarity-check.py [--verbose] [--root CHECKOUT]

Exit 0 when every expectation holds, 1 otherwise.
"""
import argparse
import importlib.util
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", ".."))


def load_auditor(root):
    spec = importlib.util.spec_from_file_location("style_audit", os.path.join(root, "Tools", "style-audit.py"))
    auditor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(auditor)
    return auditor

# A path the tool will classify as gated Runtime code.
FAKE_REL = os.path.join("Packages", "com.gamelovers.fixture", "Runtime", "Fixture.cs")

# ---------------------------------------------------------------- must-flag (synthetic)
# (rule, snippet, why this must be caught)
MUST_FLAG = [
    ("O", """
namespace Fx {
    public class C {
        private int count;
    }
}
""", "a private instance field with no underscore prefix"),
    ("O", """
namespace Fx {
    public class C {
        private static readonly System.Collections.Generic.Dictionary<int, string> Cache = new();
    }
}
""", "static readonly is still a private field; AGENTS.md says static fields are included"),
    ("O", """
namespace Fx {
    public class C {
        private int m_count;
    }
}
""", "the m_ prefix is forbidden outright"),
    ("O", """
namespace Fx {
    public class C {
        private static int s_count;
    }
}
""", "the s_ prefix is forbidden outright"),
    ("P", """
namespace Fx {
    public class C {
        private const int _max = 3;
    }
}
""", "a private constant is PascalCase, never underscore-prefixed"),
    ("B", """
namespace Fx {
    public class C {
        /// <summary>Doc on a private field.</summary>
        private int _x;
    }
}""", "a private field carrying a doc comment"),

    ("D", """
namespace Fx {
    public class C {
        /// <summary>Doc on a private method.</summary>
        private void M() { }
    }
}""", "a private method carrying a doc comment"),

    ("H", """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        public void Undocumented() { }
    }
}""", "an undocumented public method"),

    ("G", """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        public int Undocumented => 1;
    }
}""", "an undocumented public property (expression-bodied, the shape once misfiled as a field)"),

    ("D", """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        private class Nested {
            /// <inheritdoc />
            public override string ToString() => "x";
        }
    }
}""", "even a bare <inheritdoc /> on a member of a private nested type is forbidden"),

    ("J", """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        /// <remarks>Only remarks, no summary.</remarks>
        public void M() { }
    }
}""", "a doc block with <remarks> but no <summary> renders nothing in IntelliSense"),
]

# ------------------------------------------------------- must-be-silent (synthetic)
MUST_BE_SILENT_SYNTHETIC = [
    ("O", """
namespace Fx {
    public class C {
        private const int MaxCount = 3;
    }
}
""", "const is the only carve-out from the field-naming rule"),
    ("O", """
namespace Fx {
    public class C {
        private int _count;
        private static int _total;
        private readonly int _size;
    }
}
""", "conforming instance, static, and readonly fields"),
    ("O", """
namespace Fx {
    public class C {
        public int Count;
        protected int count;
        internal int total;
    }
}
""", "a field that is not private is outside the rule"),
    ("O", """
namespace Fx {
    public class C {
        [UnityEngine.SerializeField] private int _health;
    }
}
""", "an attribute does not change the rule and is stripped before the declaration is read"),
    ("O", """
namespace Fx {
    public enum E { A, B }
}
""", "enum values are not fields"),
    ("P", """
namespace Fx {
    public class C {
        private const int MaxCount = 3;
    }
}
""", "a conforming private constant"),

    ("H", """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        private class Nested {
            public override string ToString() => "x";
            public void AlsoUnreachable() { }
        }
    }
}""", "members of a PRIVATE nested type are effectively private, so no doc may be DEMANDED of "
      "them -- demanding one would produce documentation the same ruleset forbids"),

    ("H", """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        /// <summary>Documented, with a tool directive between doc and declaration.</summary>
        // ReSharper disable once UnusedMember.Global
        public void M() { }
    }
}""", "a // comment does not detach XML documentation in C#"),


]

# These forms all produce valid XML and should be accepted.
MUST_PASS_SYNTHETIC = [
    ("""
namespace Fx {
    /// <summary>Creates a fixture.</summary>
    public class C {
        /// <summary>Doc on a constructor.</summary>
        public C() { }
    }
}""", 'a documented public constructor is allowed'),
    ("""
namespace Fx {
    /// <summary>An enum.</summary>
    public enum E {
        /// <summary>Doc above an enum value.</summary>
        A,
        B
    }
}""", 'XML can document a consumer-visible enum value'),
    ("""
namespace Fx {
    internal interface I {
        /// <summary>Does a thing.</summary>
        /// <param name="a">The thing.</param>
        void M(int a);
    }
}""", 'internal contracts may use XML tags when helpful'),
    ("""
namespace Fx {
    internal class C {
        /// <summary>This deliberately oversized inline summary proves the checker measures the complete indented physical source line instead of only counting the XML content after trimming.</summary>
        internal void M() { }
    }
}""", 'summary wrapping is a readability choice'),
    ("""
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        /// <summary>One-liner on public Runtime API.</summary>
        public void M() { }
    }
}""", 'public summaries may use a concise inline form'),
    ("""
namespace Fx {
    internal class C {
        /// <summary>
        /// This intentionally long block-summary content line proves rule L targets collapsed inline layout instead of mass-firing on established XML prose and indivisible references.
        /// </summary>
        internal void M() { }
    }
}""", 'multi-line XML can include long content'),

]

# This signal is advisory. Unity callbacks and extern declarations belong to earlier groups.
METHOD_ORDERING_HINTS = [
    (True, """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        private void Helper() { }
        internal void Seam() { }
    }
}""", 'an internal method declared after a private one'),
    (False, """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C : UnityEngine.MonoBehaviour {
        private void OnDestroy() { }
        internal void Seam() { }
    }
}""", 'Unity message methods have their own ordering slot ahead of methods-by-access'),
    (False, """
namespace Fx {
    /// <summary>
    /// A type.
    /// </summary>
    public class C {
        [System.Runtime.InteropServices.DllImport("__Internal")]
        private static extern void Native();
        internal void Seam() { }
    }
}""", 'a [DllImport] extern declaration sits with the interop surface, not the private block'),

]

# ------------------------------------------------------------ must-be-silent (live repo)
# (rule, path-fragment, member-fragment, why)
MUST_BE_SILENT_LIVE = [
    ("O", "ConfigsScriptableObjectInspector.cs", "",
     "the inspector's cached colours were renamed to _camelCase"),
    ("O", "floatP.cs", "",
     "the math lookup tables were renamed to _camelCase"),
    ("P", "RngService.cs", "",
     "the service's private constants were renamed to PascalCase"),
    ("Q", "IUiService.cs", "",
     "consumer-facing parameter documentation is valid XML"),
    ("H", "IHapticsBackend.cs", "",
     "members of an INTERNAL interface default to public but are not consumer-facing API"),
    ("D", "CoroutineService.cs", "AsyncCoroutine",
     "AsyncCoroutine is a private nested class; effective accessibility makes its members private"),
    ("B", "RngService.cs", "",
     "RngData's explicit interface impls carry no access modifier by language rule"),
    ("B", "ValidationResult.cs", "",
     "auto-properties with initializers flush twice; the phantom field would have driven a "
     "deletion of valid property documentation"),
]


def inspect_snippet(auditor, snippet):
    """Return policy findings and the method-ordering advisory signal separately."""
    fd, path = tempfile.mkstemp(suffix=".cs")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(snippet)
        decls = auditor.parse(path, FAKE_REL)
        syntax = auditor.syntax_findings(path, FAKE_REL)
    finally:
        os.unlink(path)
    out, _ = auditor.evaluate(decls)
    order_hint, _ = auditor.ordering(decls)
    return {r for r, v in out.items() if v} | {r for r, _ in syntax}, bool(order_hint)


def live_findings(auditor, root):
    files = []
    for base in auditor.SCAN_ROOTS:
        for dp, dn, fn in os.walk(os.path.join(root, base)):
            dn[:] = [x for x in dn if x not in ("Library", "obj", "bin", ".git")]
            for f in fn:
                if f.endswith(".cs"):
                    p = os.path.join(dp, f)
                    files.append((p, os.path.relpath(p, root)))
    decls, syntax = [], []
    for p, r in sorted(files):
        decls.extend(auditor.parse(p, r))
        if auditor.area_of(r)[1] not in auditor.EXEMPT_AREAS:
            syntax.extend(auditor.syntax_findings(p, r))
    out, _ = auditor.evaluate(decls)
    for rule, finding in syntax:
        out[rule].append(finding)
    return out, len(files), len(decls)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--root", default=ROOT, help="Frameworks checkout to audit")
    args = ap.parse_args()
    auditor = load_auditor(args.root)

    print(f"ruleset: {auditor.RULESET_VERSION}")
    passed = failed = 0

    def report(ok, label, detail):
        nonlocal passed, failed
        passed += ok
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
        if not ok or args.verbose:
            print(f"        {detail}")

    print("\n-- must-flag (synthetic) --")
    for rule, snippet, why in MUST_FLAG:
        got, _ = inspect_snippet(auditor, snippet)
        report(rule in got, f"[{rule}] {why}",
               f"expected rule {rule} to fire; fired: {sorted(got) or 'nothing'}")

    print("\n-- must-be-silent (synthetic) --")
    for rule, snippet, why in MUST_BE_SILENT_SYNTHETIC:
        got, _ = inspect_snippet(auditor, snippet)
        report(rule not in got, f"[{rule}] {why.splitlines()[0]}",
               f"expected rule {rule} silent; fired: {sorted(got) or 'nothing'}")

    print("\n-- must pass in full (synthetic) --")
    for snippet, why in MUST_PASS_SYNTHETIC:
        got, _ = inspect_snippet(auditor, snippet)
        report(not got, why, f"unexpected findings: {sorted(got) or 'none'}")

    print("\n-- advisory method-ordering signal (synthetic) --")
    for expected, snippet, why in METHOD_ORDERING_HINTS:
        got, actual = inspect_snippet(auditor, snippet)
        report(actual == expected and not got, why,
               f"expected advisory={expected}; actual={actual}, gated findings={sorted(got)}")

    print("\n-- must-be-silent (live repo) --")
    findings, nfiles, ndecls = live_findings(auditor, args.root)
    print(f"        (scanned {nfiles} files, {ndecls} declarations)")
    for rule, path_frag, member_frag, why in MUST_BE_SILENT_LIVE:
        hits = [x for x in findings.get(rule, [])
                if path_frag in x[0] and (not member_frag or member_frag in x[2])]
        report(not hits, f"[{rule}] {path_frag} {member_frag}".rstrip(),
               f"{why}; hits: {hits[:2] or 'none'}")

    leaks = [x[0] for v in findings.values() for x in v if auditor.area_of(x[0])[1] in auditor.EXEMPT_AREAS]
    report(not leaks, "exempt-area scoping",
           f"{len(leaks)} leak(s), e.g. {leaks[:2]}")

    total = sum(len(v) for v in findings.values())
    print(f"\n{passed} passed, {failed} failed   (live audit currently reports {total} gated)")
    if failed:
        print("\nA failure here means the checker's own logic is wrong, or this fixture has drifted.")
        print("Resolve which before acting on any count -- see the bug-class table in SKILL.md.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
