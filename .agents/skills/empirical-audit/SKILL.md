---
name: empirical-audit
description: Audit a codebase claim by experiment rather than by reading. Use when an audit's findings must be PROVEN — verifying that tests actually catch regressions (mutation testing / RCR), that a guard is reachable, that a benchmark measures what it claims, or that a documented behaviour still holds. Ships a mutate-run-revert harness. NOT for ordinary code review, or for changes cheap enough to confirm by inspection.
---

# Empirical audit

Reading code tells you what it *appears* to do. This skill is for the cases where that
is not good enough and the claim has to be demonstrated.

The prompt is always some form of: *"is this thing actually doing its job?"* Line
coverage says a line executed; it does not say any test would notice if that line were
wrong. A test named `X_Throws` may pass with the throw deleted. A benchmark may measure
an empty region. Only an experiment separates these.

## The core loop

0. **Read the artifact first.** If something already failed, get its actual output —
   names, messages, counts — before theorising. A cause proposed ahead of the evidence is
   a guess, and a plausible one will absorb the whole investigation.
1. **State the hypothesis** — name the specific behaviour and the file + symbol that
   implements it.
2. **Design a perturbation** that should change an observable. One change at a time.
3. **Establish the baseline.** Green before you start, or you cannot read the result. The harness prints `baseline green: N test cases`; read N from that line rather than running the fixture again to count it.
4. **Apply, observe, revert.** Record what actually happened, not what you predicted.
5. **Assert restoration.** Restore the source byte for byte and run the same cases again to verify they pass.

> **A finding is not a finding until the perturbation has been observed to change the
> outcome.** If you did not watch it change, you have a hypothesis. Write it down as one.

The single most common failure is skipping step 4 and recording the prediction as though
it were the observation. See root `AGENTS.md` §2.2.

## Mode: mutation-verification of a test suite (RCR)

The worked mode. For each test, find the one-line production edit that should make *that*
test fail, apply it, and confirm it goes red.

Admission criteria, the ADMIT/RCR comment format, and the A5 / D2 / UNFALSIFIABLE verdict
table live in each package's `Tests/AGENTS.md` §1–§2 — read them there, do not restate
them here.

```bash
python3 .agents/skills/empirical-audit/scripts/annotate.py spec-annotations.json   # insert comment blocks
python3 .agents/skills/empirical-audit/scripts/verify.py  spec-mutations.json      # mutate -> run -> revert -> report
```

`verify.py` invokes exactly `~/.unity/bin/unity test --mode <EditMode|PlayMode> --filter <one expression> --output <xml>` with the host root as its working directory; there is no `--testFilter`. Checkpoints, per-mutation XML, and `results.json` land in `.test-all/rcr/<run-id>/`, and the run id is printed first. The Editor must be closed, because one project has one lock.

Spec shapes:

```jsonc
// annotations: the production paths the comments cite, then file -> test -> comment block
// (no leading indent; \n between lines). annotate.py refuses to write while any listed
// production path is dirty, and refuses a comment citing a file not listed here.
{ "production": ["path/To/Foo.cs"],
  "annotations": { "path/To/FooTest.cs": { "TestName": "// ADMIT: ...\n// RCR: Foo.cs Symbol — ..." } } }

// mutations
{ "mode": "EditMode", "filter": "<runner filter>",
  "mutations": [ { "test": "TestName", "fixture": "FooTest",
                   "file": "path/To/Foo.cs",
                   "find": "<substring, must occur exactly once>",
                   "replace": "<mutated substring>",
                   "failure_contains": "<distinct assertion diagnostic>" } ] }
```

For new verified anchors, use a typed declaration and include the observed diagnostic. Example form

```text
// RCR: Foo.cs method:Foo.Go — change `return true;` to `return false;` → RED (Expected: True)
```

`Tools/rcr-anchor-check.py` verifies that the mutation matches one location inside the declaration.

## Harness contract

Every clause below exists because its absence produced a wrong answer:

- **Delete the expected output before each run**; treat a missing report as an error, not
  as an empty result. A failed run otherwise leaves the *previous* run's file in place and
  the harness reports another spec's results as yours.
- **Match on a fully-qualified identifier**, never a bare name. Duplicate method names
  across fixtures are common; without a `fixture` field a red in one silently attributes
  to the other.
- **Handle parameterized cases** whose reported name differs from the declared one
  (`Method(args)` vs `Method`).
- **Verify each `find` occurs exactly once** before running — ambiguous anchors mutate the
  wrong site.
- **Assert byte-identical restoration** of every touched file at the end, and compare `git status --porcelain` for those paths before and after — asked of the repository that owns each one, since a host `git` reports anything below a gitlink as clean.
- **Require an all-passing, non-empty baseline and restored run with matching case identities.** A verified RED matches an assertion diagnostic on the same baseline case. An exploratory mutation without `failure_contains` does not prove a specific assertion.
- **Record which environment produced each result, and re-run where the observable can
  differ.** A perturbation's effect is only established in the environment you ran it in.
  For Unity that means batchmode and the Editor are separate runs: batchmode never
  instantiates the URP renderer, so anything branching on renderer/pipeline state takes a
  different path there. A suite that is green in one and red in the other is not flaky —
  it is environment-coupled, which is a finding in itself.
- **Make every comparison print the identity of what it compared.** A harness that reports
  "pass" or "both agree" over unnamed inputs is unfalsifiable, and the failure is silent:
  the tool reads a different input than its label claims and reports success over it.
  Recorded instance: a both-environments gate printed `BOTH ENVIRONMENTS GREEN` having
  compared one run with itself, because the two environments wrote the same results path
  and the gate re-read that path after the second had overwritten the first. Snapshot each
  input under its own name at the moment it is produced, and have the gate emit the
  identifiers (timestamps, run ids) it actually compared. That emitted line is the
  evidence; the verdict is not.
- **A finding is closed by re-deriving its claim, not by reading the commit that fixed
  it.** Re-check every symbol and fixture the finding names against current source. A
  partial fix and a complete one produce the same green suite and the same confident commit
  message, so the commit cannot be evidence for its own completeness. Recorded instance: a
  fix that genuinely stopped fixtures inheriting process-wide static state did so for two
  of the three fixtures its finding named; the third passed only because its siblings
  happened to restore the static in their `finally` blocks.

## Probe before you assign

For a fixture of any size, do **not** guess a perturbation per observation and verify them
one at a time. Guessing scales badly and produces confident wrong records.

Instead run a **probe pass**: pick a handful of candidate perturbations covering the
seams the fixture plausibly exercises, apply each, and record the *full set* of
observations it changes. That yields a matrix — candidate × affected observations — and
the assignment falls out of it:

- an observation changed by exactly one candidate has an isolated perturbation; take it
- a candidate that changes many observations pins none of them individually; use it only
  where nothing sharper exists, and say so
- an observation **no** candidate changes is a result, not a gap in your imagination —
  it is double-covered, redundant with a sibling, or asserting something the code does not
  own. Classify it before acting.

Worked instance: seven candidates over a 17-test fixture produced a clean 2×2 separation
for six tests, isolated one, exposed one double-guarded validation, and showed six tests
that no candidate could tell apart — the flags they claimed to vary were unreachable on
their path. Per-test guessing would have recorded six plausible, false claims.

Run the probe with a deliberately non-matching observation name so the harness reports the
whole changed set rather than short-circuiting on a match.

## Isolating a shared cause

When one perturbation changes several observations, it pins none of them individually.
Split it so each observation gets a perturbation that leaves its siblings unchanged.

A guard covering two conditions becomes two mutations: narrow it so it still fires for the
sibling's input but not for this one, then invert for the other. If no split exists — the
input trips two independent guards — that is a real result: the behaviour is
double-covered and not single-line falsifiable. Record it, do not fabricate a mutation.

## Parallelism boundary

**Analysis parallelises; execution serialises when the system under test holds a global
lock.** One Unity project = one lock (root `AGENTS.md` §2.3), so agents may read code and
draft specs concurrently, but must never invoke the runner. Verification runs centrally
afterwards. Agents that run a locked tool concurrently produce silent garbage.

Corollary worth keeping: the agent that drafts a spec should not be the one that blesses
it. Have the verifier be a different pass.

## When NOT to use this

- Changes cheap enough to confirm by reading — the experiment costs more than the answer.
- Exploratory review where you do not yet have a specific claim to test.
- Anything where a perturbation would be destructive and cannot be cleanly reverted.

## Reporting

Report observations, separating confirmed from predicted, and state the count of each.
Findings that resisted the expected remedy get classified before any action is taken, with
the evidence for the classification (root `AGENTS.md` §2.2). Never present a prediction as
a result.
