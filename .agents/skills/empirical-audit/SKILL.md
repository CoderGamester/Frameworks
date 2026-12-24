---
name: empirical-audit
description: Test causal claims with reversible experiments, including whether Unity tests catch specific regressions. Use code-standards-audit for mechanical checks.
---

# Empirical audit

Start with the actual failure artifact. Name the hypothesis, target and observable change. Vary one condition at a time with an unaffected control. An unobserved prediction is a hypothesis. Skip perturbations for questions settled directly by source or metadata.

1. Establish a fresh, green, nonempty baseline. Prove the harness on one real target before scaling. Inspect a known positive and negative outcome, including a failure to produce output.
2. Preserve exact original bytes and status in the owning repository. Use isolated inputs and unique output paths. Do not disturb live work. Separate independent preparation from serial mutations and Unity runs on the same checkout.
3. Compare named, distinct inputs and observations. Isolate shared causes by choosing a perturbation specific to each condition. Repeat in each environment that can change the outcome.
4. Restore the exact input even on failure. Compare bytes and repository status. Repeat the same cases and require green with matching identities. Report scope, environment, measured results, artifacts and gaps. Recheck each affected target after a fix.

## Unity mutation checks

Follow the package test guide for admission and annotation rules. Run `python3 .agents/skills/empirical-audit/scripts/verify.py <spec.json>` with the host Editor closed. Keep its run-specific evidence under `.test-all/rcr/`. Use one unambiguous production anchor and fully qualified fixture per target. Include parameterized cases. Only a matching assertion failure on a baseline case establishes the intended RED.

```json
{"mode":"EditMode","filter":"Example.Tests","mutations":[
  {"fixture":"Example.Tests","test":"RejectsZero","file":"path/to/Foo.cs",
   "find":"count <= 0","replace":"count < 0","failure_contains":"Expected: False"}
]}
```

Only after verified restoration and observed RED, run `python3 .agents/skills/empirical-audit/scripts/annotate.py <spec.json>` with clean production paths in `production` and test-file → test-name → comment blocks in `annotations`. Include the typed declaration, exact substitution and observed diagnostic. Validate with `python3 Tools/rcr-anchor-check.py`. Use a different verifier or later independent re-derivation for correctness-sensitive claims.
