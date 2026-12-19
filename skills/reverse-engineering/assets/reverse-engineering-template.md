# Reverse-Engineering Report: <System / Repository Name>

> Generated during AI-DLC Inception using `skills/reverse-engineering/SKILL.md`.
> Every claim cites `file:line` evidence and is labeled **`observed`** (directly read in code/config) or **`inferred`** (needs confirmation). No raw secrets, tokens, or PII are included.

## 1. Executive Summary & Scope

- **Repository / Target Path**: `<path>`
- **Purpose (as observed)**: `<1-2 sentences>`
- **In Scope**: `<modules / flows inspected>`
- **Out of Scope / Skipped**: `<generated dirs, vendored code, inaccessible systems>`
- **Harness / Mode**: `<antigravity | claude-code>` | `<local | headless (github_pr)>`

## 2. Stack & Repository Inventory

- **Languages & Counts**: `<from scripts/inventory.py or read_file sweep>`
- **Manifests & Build Configs**: `<pyproject.toml, package.json, go.mod, ...>`
- **Detected Test Runner & Commands**: `<observed command(s) — never claim pass unless actually executed>`
- **Environment Variable Names (Values Redacted)**: `<VAR_1, VAR_2, ...>`
- **Redacted Sensitive Files (Contents Never Read)**: `<.env, *.pem, ... or none>`

## 3. Entry Points & Critical Runtime Flows

| Entry Point | Type (HTTP/CLI/Worker/Job) | Handler / Symbol (`file:line`) | Key Downstream Dependencies |
| :--- | :--- | :--- | :--- |
| `<route or command>` | `<type>` | `<path:line symbol>` | `<services, DB, APIs>` |

### Flow Trace Notes
1. **`<Flow 1>`**: `<entry -> middleware/auth -> domain -> persistence/side effects>`

## 4. Data Model, Schemas & External Contracts

- **Schemas / Migrations**: `<path:line — tables, collections, key constraints>`
- **External APIs / Queues / Files**: `<client path:line — protocol, retry/timeout behavior>`
- **Auth & Tenant Boundaries**: `<path:line — how identity and ownership are enforced>`

## 5. Extracted Business Rules (`BR-*`)

| ID | Rule / Invariant | Enforcement Evidence (`file:line`) | Confidence (`observed` / `inferred`) | Notes / Edge Cases |
| :--- | :--- | :--- | :--- | :--- |
| `BR-1` | `<rule statement>` | `<path:line symbol>` | `observed` | `<edge case or conflict>` |

## 6. As-Is Architecture

```mermaid
flowchart LR
    User["User / Client"] --> Entry["Entry Point (HTTP / CLI / Worker)"]
    Entry --> Domain["Core Domain / Rules"]
    Domain --> Store["Database / Storage"]
    Domain --> Ext["External Integrations"]
```

## 7. Technical Debt, Coupling Hotspots & Unknowns

- **Hotspots**: `<oversized files, circular deps, global state, duplicated rules with file:line>`
- **Stale Docs / Code Contradictions**: `<doc vs code mismatch>`
- **Open Unknowns / Questions for Human**: `<items requiring confirmation>`

## 8. Characterization-Test Seams

| Seam / Module (`file:line`) | Current Behavior to Pin | Existing Coverage | Recommended Test Approach |
| :--- | :--- | :--- | :--- |
| `<path:line>` | `<behavior>` | `<none / partial / test file>` | `<characterization test input -> output>` |

## 9. Handoff Summary

- **Status**: `READY` | `BLOCKED`
- **Next Skill / Role**: `requirements-discovery` / `architecture-ddd` (`architect`) or `refactoring` (`developer`)
- **Security Audit Triggers**: `<auth/crypto/SQL/secret/SSRF findings to flag for security>`
