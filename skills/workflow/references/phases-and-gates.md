# AI-DLC Phases, Governance Modes, and Gate Matrix

## Governance Mode Behavior

| Transition | `strict` | `balanced` (Default) | `autonomous` |
| :--- | :--- | :--- | :--- |
| `triage -> construction` (fast-track) | **Disallowed** (must pass Inception) | Allowed for low-risk 1-2 file fixes | Allowed for low-risk 1-2 file fixes |
| `inception -> construction` | `human` approval required | `human` approval required | `auto` (self-verified against spec completeness) |
| `construction -> operation` | `human` approval + verifier pass | `verifier` (`verifier` sign-off; `human` optional) | `verifier` (`verifier` sign-off required) |
| `operation -> completed` | `human` approval required | `human` approval required | `auto` (if zero blockers; pauses only on blockers) |

## Headless VM Mode (`--headless`, No Local `/dev/tty`)

When running in a headless/cloud VM without a local controlling terminal (e.g., mobile/tablet clients or CI), initialize the run with `python3 scripts/state.py init --project <dir> --title "..." --intent "..." --headless [--depth standard|deep]` (or pass `"headless": true` to `workflows/pipeline.py`).

- **Phase gates**: Selects `autonomous` phase transitions so the workflow does not block on local `/dev/tty` `signoff`, while preserving your chosen depth (`auto`, `standard`, or `deep`) and project volume settings (`max_parallel_subagents`, `always_security_audit`).
- **Enforced rigor**: Full `researcher` -> `architect` -> `developer` -> `verifier` -> `security` -> `operator` phases, disjoint file ownership (`register-unit`), independent `verifier` `APPROVED` handoff before Operation, `trace --strict`, hash-chained `audit.jsonl`, and mandatory Rollback Safeguard pauses still apply.
- **Human gate**: Recorded in `.aidlc/state.json` as `human_gate: "github_pr"`. Deliver finished work on a feature branch and open a Pull Request for human review/merge on GitHub — never push or merge directly to `main`/`master`.

## Required Artifacts by Depth

| Depth | `.aidlc/inception/` | `.aidlc/construction/` | `.aidlc/operation/` |
| :--- | :--- | :--- | :--- |
| `fast-track` | Optional intent note | Unit test output + diff verification | Concise summary |
| `standard` | `requirements.md`, `design.md`, registered units | Unit TDD runs + `verification-report.md` | `release-checklist.md` + updated docs |
| `deep` | `intent.md`, `requirements.md`, `design.md` + ADRs, threat model | Unit TDD runs + `verification-report.md` + security audit | `release-checklist.md` + rollback plan + runbook |

## Mandatory Re-Plan / Escalation Triggers

Stop Construction or Operation and run the **Rollback & User-Review Safeguard** (`orchestrator` -> user + `architect`) whenever:
1. A unit's implementation requires changing files owned by another active unit or breaks an approved interface contract.
2. Verification fails after `orchestration.max_review_rounds` peer-review cycles.
3. A `CRITICAL` security vulnerability invalidates the chosen design or trust boundary.
4. Discovered codebase behavior contradicts a key assumption in `.aidlc/inception/design.md`.
5. `operator` emits a `BLOCKED` Operation handoff because tests, migrations, or rollback checks fail.

### Rollback Safeguard Flow
1. Run `python3 scripts/state.py rollback --project <dir> --to <inception|construction> --reason "<why>" [--git-revert <shas>]` to revert commits non-destructively (`git revert --no-edit`), record changed files/diffs in `.aidlc/rollbacks/`, and set `pending_rollback_review`.
2. Notify the user immediately (in all governance modes, including `autonomous`), present all rolled-back changes for full review, and call `ask_question`.
3. Unlock progression only via `python3 scripts/state.py ack-rollback --project <dir> --approved-by human --decision "<user decision>"`.
