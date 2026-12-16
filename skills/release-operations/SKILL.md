---
name: release-operations
description: >-
  Verify in .aidlc/state.json that Construction units are approved and ready to
  clear the Operation release gate, run pre-release migration and rollback
  checks, verify CI/CD and observability readiness, and prepare
  .aidlc/operation/release-checklist.md before shipping or tagging a release.
license: MIT
metadata:
  phase: operation
  category: operation
  version: "1.0.0"
---

# Release Operations & Deployment Readiness (AI-DLC Operation)

Ensure changes are safe to deploy, observable in production, and straightforward to roll back.

## Step 1: Verify Pre-Release Gates & Operation Boundary

Confirm in `.aidlc/state.json` and recent tool outputs:
1. All Construction units are `approved` and `verifier` (plus `security` when applicable) signed off.
2. Full test suite, build, and repository validators (`scripts/validate.py`) pass **after** the final commit and documentation edit.
3. Configuration changes, new env vars, and feature flags have safe defaults documented.
4. **Operation-Only Boundary**: Never patch production source code or tests during Operation to force a release check to pass. If any unit is unapproved, a test/validator fails, or a security/migration blocker remains, stop and send a `BLOCKED` Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`) to `orchestrator` / `developer`.

## Step 2: Validate Migrations & Rollback Path

- **Zero-Downtime / Backward Compatibility**: Verify schema, API, and config migrations support old and new versions during rollout (expand-and-contract when needed).
- **Explicit Rollback Steps**: Write numbered, tested rollback steps (revert commit/tag, flag disable, down-migration) in `.aidlc/operation/release-checklist.md` (using `skills/workflow/assets/release-checklist-template.md`).

## Step 3: Verify Observability & Runbooks

- Confirm critical failure paths emit structured logs/metrics or actionable exit codes without leaking secrets.
- Verify health checks, alerts, or operational runbooks reflect new services/endpoints.

## Handoff & Governance Gate

Record the Operation handoff via `scripts/state.py record-handoff` (`READY` when all checks pass, or `BLOCKED` if any pre-release check fails) and present `.aidlc/operation/release-checklist.md` plus final verification evidence to the user / `orchestrator` to clear the Operation gate (`scripts/state.py advance --to completed`, requiring `human` approval in `strict` and `balanced` modes, or `auto` with zero blockers in `autonomous` mode).
