# Raw notes — checkout latency incident (2026-11-28)

- 13:58 UTC deploy v2.14.0 of `catalog-api` (changes Redis client config: connection pool 50 -> 5, adds retry on timeout x5)
- 14:06 UTC p95 latency on /checkout climbs from 180 ms to 4.8 s; error rate 0.2% -> 11%
- 14:19 UTC first customer support tickets about failed payments
- 14:23 UTC on-call paged by manual escalation from support (latency alert threshold was 10 s, never fired)
- 14:31 UTC on-call sees Redis "pool exhausted" errors in catalog-api logs
- 14:40 UTC rollback to v2.13.2 started
- 14:47 UTC latency back to normal, error rate 0.2%
- 15:30 UTC incident closed
- Notes: config change was reviewed but no load test exists for catalog-api; retries amplified load on Redis.
