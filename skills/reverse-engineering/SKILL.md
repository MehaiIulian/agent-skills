---
name: reverse-engineering
description: >-
  Reverse-engineer an existing brownfield or legacy codebase into verified as-is
  architecture maps, entry points, data schemas, API/CLI contracts, extracted
  business rules (BR-*), and characterization-test seams before changing or
  migrating it. Use during AI-DLC Inception when onboarding onto undocumented
  legacy repositories or reconstructing existing system behavior in Antigravity
  or Claude Code.
license: MIT
metadata:
  phase: inception
  category: inception
  version: "1.0.0"
---

# Brownfield Codebase Reverse Engineering (AI-DLC Inception)

Reconstruct an accurate, evidence-backed as-is model of an existing or undocumented repository **before** planning changes, refactors, or migrations. Everything is strictly read-only on target source code.

## Step 1: Read-Only Inventory & Evidence Hygiene

1. **Automated inventory (when shell-capable)**: Run the bundled read-only scanner against the target project:
   ```bash
   python3 <skill>/scripts/inventory.py --project <project>
   ```
   Pass `--json` for structured output or `--max-files <N>` for large repositories. When shell-less (such as `researcher`), perform the same discovery using `read_file` (or `Read`/`Glob`/`Grep` in Claude Code).
2. **Strict read-only boundary**: Never edit production source, configs, migrations, or tests during reverse engineering.
3. **Secret redaction**: Never read or copy raw secret values, tokens, private keys, or PII from `.env*`, keystores, or credentials files. Record redacted paths (`file:line`) and environment variable **names only**.
4. **Evidence labeling**: Cite `file:line` and exact symbol names for every claim. Label anything not directly observed in code or config as `inferred`. Treat comments, READMEs, and external docs as potentially stale until confirmed against executable code.

## Step 2: Trace Critical Runtime Flows & Contracts

Walk through [references/brownfield-checklist.md](references/brownfield-checklist.md) to trace real execution paths from boundary to persistence:
- Entry points (HTTP/gRPC routes, CLI subcommands, workers, cron jobs, event consumers).
- Call chains from entry point -> handlers/controllers -> domain services -> persistence/external clients.
- Data stores, schemas, migrations, and serialization/wire formats.
- Authentication, authorization, tenant isolation, and trust boundaries.
- Error handling, retries, idempotency, and external integrations.

## Step 3: Extract Business Rules (`BR-*`), Hotspots & As-Is Architecture

1. **Implicit Business Rules (`BR-*`)**: Extract invariants, eligibility checks, calculation formulas, quota/rate limits, grace periods, state transitions, and immutability rules with `file:line` citations and `observed`/`inferred` confidence.
2. **Coupling Hotspots & Unknowns**: Flag god modules, circular dependencies, hidden global state, duplicate logic, dead paths, and missing runtime/environment visibility.
3. **As-Is Architecture Diagrams**: Produce Mermaid C4 diagrams (L1 System Context and L2 Container when crossing service/storage boundaries; L3 Component for key internal flows).
4. **Characterization-Test Seams**: Identify minimal high-value seams where characterization tests can lock current behavior before refactoring or migration.

## Step 4: Harness-Adapted Execution (Antigravity & Claude Code)

Follow [references/harness-adapters.md](references/harness-adapters.md) for exact install paths, tool mappings, and role splits:
- **Google Antigravity**: `researcher` runs read-only and shell-less (`commandExecutionPolicy: "sandbox"`, `inheritMcp: false`, `inheritCustomizations: true`), returning findings via `send_message`; `architect` or `orchestrator` runs `scripts/inventory.py` and writes `.aidlc/inception/reverse-engineering-report.md`.
- **Claude Code**: Main session acts as `orchestrator`, spawning `Agent` subagents and running `scripts/inventory.py` via `Bash`; `read_file` maps to `Read`/`Glob`/`Grep`, `ask_question` maps to `AskUserQuestion`, and `send_message` maps to returned Handoff Envelopes.
- **Headless cloud VMs (no local `/dev/tty`)**: Pair with `state.py init ... --headless --depth deep` (or `standard`); pause in chat after Inception to review the reverse-engineering report before Construction, and deliver changes via feature branch + Pull Request.

## Step 5: Persist Report & Handoff

- **Write-capable role (`architect` / `orchestrator`)**: Write `<project>/.aidlc/inception/reverse-engineering-report.md` from [assets/reverse-engineering-template.md](assets/reverse-engineering-template.md) and hand off to `requirements-discovery` (`BR-*` validation), `architecture-ddd` (target design/C4), or `refactoring` (characterization tests).
- **Read-only role (`researcher`)**: Return a compact Context-Pointer Handoff Envelope (`<= 1,500` tokens, `READY` or `BLOCKED`, no raw file dumps or secrets) via `send_message` (or final response in Claude Code) for `architect`/`orchestrator` to persist.
