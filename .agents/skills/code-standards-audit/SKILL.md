---
name: code-standards-audit
description: Audit a repository or a fixed set of changed scripts for style, documentation, assembly and shell issues. Use empirical-audit for behavioral claims.
---

# Code standards audit

1. **Freeze scope.** For a changed-script request, record tracked changes and untracked C# and shell paths in every affected repository before editing. Include deletions in stale-reference checks. Preserve unrelated work. For a full audit use the repository gate.
2. **Measure.** Run `python3 Tools/style-audit.py` or narrow with `--root <package-root> --base <base>`. Include untracked source with explicit `--path` arguments. Use `--list H G`, `--json <file>` or `--advisory` for diagnosis. Separate advisory order findings from production Runtime and Editor violations. Review exempt tests, samples and imported code in scope manually. Check changed text and assembly boundaries with the host tools.
3. **Validate the checker.** Run `python3 .agents/skills/code-standards-audit/scripts/polarity-check.py`. Reconcile counts with independent source searches and inspect actual declarations per rule. Unexplained gaps, impossible names, competing rules or an entire category failing warrant investigation before bulk edits. Extend positive and negative fixtures when fixing the checker.
4. **Resolve.** Follow the nearest applicable guide and [host policy](../../../AGENTS.md#implementation-rules). Distinguish tool errors, stale guidance and genuine violations. Resolve settled cases directly. Group only material unresolved policy choices with counts, trade-offs and a recommendation. An audit alone does not authorize edits.
5. **Repair within scope.** Separate mechanical edits from contract prose. Preserve encoding, formatting and semantic references. Verify pure moves by comparing sorted nonblank line multisets with the pre-edit source. Use compiler checks for documentation targets. Run `python3 .agents/skills/code-standards-audit/scripts/post-edit-scan.py` after scripted mass edits.
6. **Verify.** Recheck the original inventory. Run `bash -n` and available ShellCheck on shell changes, the guide linter after guide edits and relevant compilation and tests for each affected environment. Report counts and gaps by rule and scope.
