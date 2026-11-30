---
name: security-audit
description: >-
  Conduct threat modeling (STRIDE-lite) and security code/configuration audits
  to uncover vulnerabilities, secret leaks, injection flaws, and trust-boundary
  gaps. Use during deep Inception design review or Construction security gates.
license: MIT
metadata:
  phase: all
  category: security
  version: "1.0.0"
---

# Threat Modeling & Security Audit (AI-DLC Security)

Identify realistic security risks across Inception designs, Construction diffs/dependencies, and Operation runtime configurations before changes ship. Stay strictly read-only and non-destructive: never edit files, mutate git/package state, or run live exploit payloads, and always redact discovered secrets, tokens, or PII from reports.

## Step 1: Map Trust Boundaries & Assets (STRIDE-lite)

1. Identify untrusted inputs (HTTP/API payloads, CLI flags, file paths, environment vars, webhook/hook stdin, LLM/tool outputs) and trace `BR-*` security policies across `.aidlc/inception/design.md`, `git diff`, and release configs.
2. Identify high-value assets (credentials, user data, auth tokens, writeable filesystems, shell execution paths).
3. Check trust boundaries for: Spoofing, Tampering, Repudiation, Information Disclosure, Denial of Service, Elevation of Privilege.

## Step 2: Inspect Code, Configs & Dependencies

Audit changes against [references/owasp-checklist.md](references/owasp-checklist.md):
- Run available read-only static/dependency/secret scanners (`pip-audit`, `npm audit`, `bandit`, `semgrep`, `gitleaks`, etc.) if installed in the project environment, and verify every finding manually to eliminate false positives.
- Manually trace tainted inputs from entry point to sink (`subprocess`, SQL, file paths, templates, deserializers).

## Step 3: Report & Gate

Emit verdicts using the standard Handoff Envelope (`skills/subagent-orchestration/references/handoff-protocol.md`). For every verified issue, output (with any raw secrets/tokens redacted):
- **Severity**: `CRITICAL`, `HIGH`, `MEDIUM`, or `LOW`
- **Location**: exact `file:line`
- **Attack Scenario**: concrete exploitability path (no speculative filler)
- **Remediation**: specific, testable fix

Gate rule:
- Any unresolved `CRITICAL` or `HIGH` finding -> **`CHANGES_REQUESTED`** sent directly to `developer`, `architect`, or `operator` via `send_message` (or Swarm `@mention`) and copied to `orchestrator`.
- If `CHANGES_REQUESTED` repeats beyond `orchestration.max_review_rounds` or a `CRITICAL` finding invalidates `.aidlc/inception/design.md` or trust boundaries -> escalate **`BLOCKED`** immediately to `orchestrator`.
- Zero `CRITICAL`/`HIGH` findings -> **`APPROVED`** (noting any `MEDIUM`/`LOW` advisories).
