# Brownfield Codebase Reverse-Engineering Checklist

Use this checklist during AI-DLC Inception to verify nothing critical is missed before designing changes, refactors, or migrations.

## 1. Repository, Runtime & Dependencies
- [ ] Language versions, runtimes, package managers, lockfiles, and build/test commands verified from manifests and CI configs (not only README).
- [ ] Generated code, vendored directories, and build outputs excluded from analysis.
- [ ] Sensitive files (`.env`, private keys, keystores) recorded as redacted paths only — never opened or quoted.
- [ ] Environment variable **names** inventoried from `.env.example` / config loaders (no values copied).

## 2. Entry Points & Execution Flows
- [ ] HTTP/GraphQL/gRPC routes, CLI subcommands, background workers, cron schedules, and webhook/queue consumers located (`file:line`).
- [ ] Middleware order traced (logging, request IDs, rate limiting, CORS, auth, error mapping).
- [ ] Top critical user/system flows traced end-to-end: entry point -> handler -> service/domain -> storage/external API.

## 3. Data Model, Schemas & State
- [ ] Database tables, collections, ORM models, constraints, indexes, and migration history mapped.
- [ ] Wire formats, DTOs, API schemas (OpenAPI/Protobuf/JSON Schema), and versioning rules noted.
- [ ] State machines and lifecycle transitions enumerated, including forbidden transitions and soft-delete / immutability rules.

## 4. Security, Auth & Trust Boundaries
- [ ] Authentication mechanisms, token/session lifecycles, and secret-loading paths identified (redacted).
- [ ] Authorization checks, RBAC/ABAC policies, and multi-tenant isolation boundaries verified at every entry point.
- [ ] Input validation, deserialization, shell/SQL/template sinks, and outbound SSRF surfaces flagged for `security-audit`.

## 5. Implicit Business Rules (`BR-*`)
- [ ] Hardcoded thresholds, caps, pricing/tax/discount formulas, grace periods, timeouts, and rounding rules extracted with `file:line`.
- [ ] Feature flags, config defaults, and fallback paths documented.
- [ ] Contradictions between docs, comments, tests, and runtime code explicitly flagged as ambiguities.
- [ ] Every rule labeled `observed` (direct code evidence) or `inferred` (needs confirmation).

## 6. Coupling Hotspots & Characterization-Test Seams
- [ ] Oversized modules, high-fan-in utilities, circular imports, global mutable state, and hidden side effects listed.
- [ ] Existing test suite scope, gaps, and flakiness risks recorded (without claiming tests pass if shell-less).
- [ ] Concrete characterization-test seams proposed for `refactoring` / `tdd-implementation` before changing legacy behavior.
