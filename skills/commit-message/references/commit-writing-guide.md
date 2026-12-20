# Commit Message Writing Guide (`Why / What / How / Impact`)

Write commit messages for the **next human reader** debugging a regression six months from now — not as a transcription of `git diff`.

## Section Rules

### 1. Subject Line (`<= 72` chars)
- Format: `<type>(<scope>): <imperative summary>` (or `<type>(<scope>)!: ...` for breaking changes).
- Allowed types: `feat`, `fix`, `refactor`, `perf`, `docs`, `test`, `build`, `ci`, `chore`, `revert`.
- Use plain, specific English in imperative mood ("prevent", "add", "replace", "reject"), lowercase after the colon, and **no trailing period**.
- Bad: `fix: update auth.py`, `chore: wip`, `fix: minor fixes`.
- Good: `fix(auth): allow 30s clock-skew leeway during JWT verification`.

### 2. `Why:` — Motivation First
- Explain the **problem, risk, bug, or user goal** that triggered the change before describing the solution.
- Include symptoms or constraints that make the change make sense to someone who was not in the meeting or chat thread.
- Keep it to 1–3 crisp sentences in active voice.

### 3. `What:` — Observable Change
- Describe **what is now true or different** from a user, API, operator, or maintainer perspective.
- Group bullets by capability or behavior rather than listing every modified filename.
- Avoid restating individual lines of code.

### 4. `How:` — Key Mechanism & Trade-Offs
- Summarize the **approach, design choice, or trade-off** chosen to deliver the change.
- Mention why an obvious alternative was skipped when that decision matters for future edits.
- Keep bullets concise and concrete (1–3 bullets for typical commits).

### 5. `Impact:` — Blast Radius, Safety & Proof
- **Never write `"N/A"`, `"None"`, `"nothing"`, or `"see diff"`.**
- Cover the dimensions that apply:
  - **Users / Callers / APIs**: behavior change, breaking changes, or explicit statement of compatibility.
  - **Config / Data / Ops**: env vars, schema migrations, latency/memory effects, or deployment notes.
  - **Rollback safety**: whether reverting this commit alone cleanly restores prior behavior.
  - **Verification evidence**: exact test command/count or validator result actually executed.
- For low-risk changes, write a truthful statement such as:
  `No breaking API or config changes; isolated to unit tests and verified by 12 passing tests.`

## Readability & Safety Checklist

- Wrap prose lines to roughly **72 characters** (never exceed 80 chars outside URLs or trailers).
- Prefer short bullets with active verbs over walls of text.
- Define domain acronyms or internal codes on first mention when non-obvious.
- Never paste API keys, tokens, private keys, PII, or local machine paths (`/Users/...`, `/home/...`).
- Validate every draft before handing it off or committing:
  ```bash
  python3 <skill>/scripts/commit_msg.py check <draft-file> --strict
  ```

## Worked Examples

### Feature (`feat`)

```text
feat(export): stream CSV reports to keep memory usage flat

Why:
Large monthly exports loaded every row into memory before responding,
causing worker containers to hit out-of-memory kills past 250k rows.

What:
- Stream CSV rows incrementally as database batches arrive instead of
  buffering the full file in RAM.
- Preserve existing HTTP headers, UTF-8 BOM, and column ordering.

How:
- Yield formatted rows through a chunked generator reading 1,000 records
  per cursor fetch rather than calling fetchall().
- Flush partial chunks to the response writer without changing query SQL.

Impact:
- Peak memory per export stays under 40 MB regardless of report size, with
  no API or client changes required.
- Safe to roll back by reverting this commit; verified by 9 passing
  export unit and streaming integration tests.
```

### Refactor (`refactor`)

```text
refactor(pricing): centralize currency rounding in money helper

Why:
Discount and tax calculations each implemented separate float rounding,
which risked one-cent discrepancies across checkout invoices.

What:
- Route checkout subtotal, discount, and tax rounding through a single
  shared helper with explicit half-up decimal rounding.
- Keep all external invoice totals and API shapes unchanged.

How:
- Replace ad-hoc round() calls with Decimal quantize inside Money.round()
  backed by characterization tests captured before moving code.

Impact:
- Eliminates duplicated rounding rules with zero intended behavior change
  for existing invoice fixtures.
- Verified with 24 passing pricing characterization tests; clean revert
  if any rounding edge case surfaces.
```

### Breaking Change (`feat!`)

```text
feat(http)!: replace HTTP_TIMEOUT_SEC with millisecond HTTP_TIMEOUT_MS

Why:
Whole-second timeouts prevented services from enforcing sub-second
deadlines on fast internal health checks and payment probes.

What:
- Replace the HTTP_TIMEOUT_SEC environment variable with HTTP_TIMEOUT_MS.
- Reject startup when HTTP_TIMEOUT_MS is unset or not a positive integer.

How:
- Parse HTTP_TIMEOUT_MS into a Duration at client initialization and
  remove the deprecated seconds-based fallback to avoid silent misconfigs.

Impact:
- Existing deployments using HTTP_TIMEOUT_SEC will fail fast at startup
  until updated to HTTP_TIMEOUT_MS (for example 5 -> 5000).
- Roll back by reverting this commit alongside reverting the deploy env
  var; verified by 15 passing client config tests.

BREAKING CHANGE: HTTP_TIMEOUT_SEC is removed; set HTTP_TIMEOUT_MS in
milliseconds before deploying this release.
Refs: FR-4
```
