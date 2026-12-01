---
name: code-review
description: >-
  Perform adversarial, evidence-based code reviews against specifications and
  tests, producing severity-ranked findings with exact file:line citations and
  an APPROVED or CHANGES_REQUESTED verdict. Use during AI-DLC Construction
  verification or peer pull request reviews.
license: MIT
metadata:
  phase: construction
  category: verification
  version: "1.0.0"
---

# Adversarial Code Review (AI-DLC Verifier)

Review changes objectively against `.aidlc/inception/` specifications (`BR-*`, `FR-*`, `NFR-*`), invariants, and real test runs. Never edit files or run mutating commands (`--fix`, `--update-snapshots`, shell redirection, or `git checkout`/`reset`) during a verification pass.

## Step 1: Gather Evidence

1. Inspect `git status`, the full diff (`git diff` / changed files), assigned unit file-ownership boundaries, and the unit's `BR-*`, `FR-*`, and `NFR-*` acceptance criteria (flag out-of-unit edits or untracked debug artifacts).
2. Read the modified files in context (callers, interfaces, error paths, tests) — do not review diff hunks in isolation.
3. Run the actual test suite, typechecks, linters, and requirements-to-tests traceability check (`python3 scripts/state.py trace --project <dir>`) via `run_command` after the latest change. Record exact commands and outputs.

## Step 2: Audit Using the Review Checklist

Evaluate the change against [references/review-checklist.md](references/review-checklist.md):
- Correctness, edge cases, and `BR-*`/`FR-*`/`NFR-*` specification traceability
- State/concurrency safety and resource cleanup
- Error handling (no swallowed exceptions or silent fallbacks)
- Test rigor (real assertions, non-mocked integration boundaries where feasible)
- Workspace cleanliness (no untracked artifacts or edits outside assigned unit ownership)
- Code clarity (no duplicated logic, clean modular helpers)

## Step 3: Classify Findings & Render Verdict

Assign each verified issue a severity:
- **`CRITICAL`**: Correctness bug, data corruption/loss, security vulnerability, or failing tests. (**Blocks approval**)
- **`HIGH`**: Missing acceptance criterion, unhandled failure mode, race condition, or broken contract. (**Blocks approval**)
- **`MEDIUM`**: Maintainability issue, duplicated logic, or missing edge-case test.
- **`LOW`**: Minor clarity improvement or nitpick.

Verdict rules:
- Any `CRITICAL` or `HIGH` finding OR failing check -> **`CHANGES_REQUESTED`**
- Zero `CRITICAL`/`HIGH` findings AND all checks pass -> **`APPROVED`**

## Handoff

Emit verdicts using the standard Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`). Send `CHANGES_REQUESTED` findings with exact `file:line`, observed evidence, and concrete remediation directly to the author (`send_message` or Swarm `@mention`); if `CHANGES_REQUESTED` exceeds `orchestration.max_review_rounds`, escalate `BLOCKED` to `orchestrator`. For `APPROVED`, send the structured verification report (following `skills/workflow/assets/verification-report-template.md`) in your Handoff Envelope to `orchestrator` so `orchestrator` persists `.aidlc/construction/verification-report.md`.
