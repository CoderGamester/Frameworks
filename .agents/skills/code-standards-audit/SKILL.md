---
name: code-standards-audit
description: Audit changed or existing source, scripts, workflows and configuration for maintainability and standards. Use empirical-audit for behavioral claims.
---

# Code standards audit

1. **Freeze scope.** Record tracked changes and untracked source, scripts, workflows, and configuration in scope before editing. Include deletions when checking stale references. Preserve unrelated work.
2. **Run the relevant checks.** Use `bash Tools/check-package-pr.sh <package-root> <base-sha>` for package PR parity. For a host C# PR use `python3 Tools/style-audit.py --base <base-sha> --warn-style`. For a full C# inventory omit `--base`. Use `--path <file>` instead of `--base` to inspect specific files, including untracked ones. See the [contributor checks](../../../CONTRIBUTING.md#check-your-change) for other host changes.
3. **Review what the tools cannot decide.** Check comment rationale, variable lifetime, duplicated state, and illegal state combinations. Treat IDE feedback as advice. Before removing or making a Unity member readonly, check serialization, implicit Unity callbacks, and binding by name. Review exempt tests and samples in scope.
4. **Validate the checker.** Run `python3 .agents/skills/code-standards-audit/scripts/polarity-check.py`. Reconcile counts with independent source searches and inspect actual declarations per rule. Unexplained gaps, impossible names, competing rules or an entire category failing warrant investigation before bulk edits. Extend positive and negative fixtures when fixing the checker.
5. **Resolve.** Follow the nearest applicable guide and [host policy](../../../AGENTS.md#implementation-rules). Distinguish tool errors, stale guidance and genuine violations. Resolve settled cases directly. Group only material unresolved policy choices with counts, trade-offs and a recommendation. An audit alone does not authorize edits.
6. **Repair within scope.** Separate mechanical edits from contract prose. Preserve encoding, formatting and semantic references. Verify pure moves by comparing sorted nonblank line multisets with the pre-edit source. Use compiler checks for documentation targets. Run `python3 .agents/skills/code-standards-audit/scripts/post-edit-scan.py` after scripted mass edits.
7. **Verify.** Recheck the original inventory. Run `bash -n` and available ShellCheck on shell changes, the guide linter after guide edits and relevant compilation and tests for each affected environment. Report counts and gaps by rule and scope.
