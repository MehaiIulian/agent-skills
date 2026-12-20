# Human-Readable Commit Message Template

Use this template for every commit so any teammate reviewing `git log` understands the change quickly without reading the entire diff. Answer **Why**, **What**, **How**, and **Impact** in exact order.

## Canonical Template

```text
<type>(<scope>): <imperative summary in plain human language (<= 72 chars)>

Why:
<1-3 plain-language sentences explaining the problem, user pain, bug, or business motivation that made this change necessary.>

What:
- <Concrete behavioral or functional change from a reader's perspective, not a raw filename list.>

How:
- <Key design choice, mechanism, or trade-off used to solve it without narrating the diff line-by-line.>

Impact:
- <User/runtime/API/operational effect, compatibility or migration notes, rollback safety, and verification evidence.>
```

## Optional Trailers

Add trailers after a blank line below `Impact:` only when relevant:

```text
BREAKING CHANGE: <Explain what breaks, who is affected, and the exact migration action.>
Refs: <issue/ticket/requirement IDs, e.g. BR-1, FR-3, #42>
```

Use a `!` in the header (for example `feat(config)!: replace HTTP_TIMEOUT_SEC with HTTP_TIMEOUT_MS`) whenever the commit introduces a breaking change.

## Git `.gitmessage` Integration

To pre-populate `git commit` editors with this template:

```bash
git config commit.template skills/commit-message/assets/gitmessage.txt
```

## Before & After Example

### Before (cryptic diff dump)

```text
fix: update cache.py

changed TTL logic and added dict of locks in session_cache.py
```

### After (human-readable `Why / What / How / Impact`)

```text
fix(cache): prevent stampede when hot session keys expire

Why:
When a popular session key expired under peak traffic, dozens of concurrent
requests missed the cache at once and hammered the primary database,
causing latency spikes.

What:
- Ensure only one in-flight request refreshes an expired session key while
  concurrent callers wait for and reuse the refreshed value.
- Spread key expiration times with bounded jitter so keys do not expire
  in lockstep.

How:
- Guard cache population with a per-key single-flight lock keyed by session
  ID, keeping lock contention isolated to the expiring entry.
- Apply +/- 10% random jitter to the configured TTL at write time instead
  of introducing a background refresh worker.

Impact:
- Eliminates thundering-herd database bursts during expiry without changing
  the cache API or configuration schema.
- Safe to roll back cleanly by reverting this commit; verified with 18
  passing cache unit and concurrency tests.
```
