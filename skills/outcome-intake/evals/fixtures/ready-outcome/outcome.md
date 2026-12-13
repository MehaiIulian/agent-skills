# Invoice CSV export

## Outcome

Finance analysts can download one month of invoices as a CSV file from the billing page without asking engineering. Today an engineer runs a database query by hand about 8 times per month.

## Success Criteria

1. Exporting a month with 10,000 invoices finishes and starts the download in under 5 s.
2. The CSV has exactly 12 columns in the order documented on the billing help page, with a header row.
3. Users without the `finance` role who call the export endpoint receive HTTP 403 and no file.

## Constraints

- Reads from the existing PostgreSQL 15 billing database; no new datastore.

## Non-Goals

- PDF or Excel export.
- Scheduled or emailed exports.

## Context

The billing page lives at /billing in the internal admin app. Amounts are stored in cents.

## Acceptance

- A finance analyst exports March 2026 on staging and the CSV totals match the ledger report to the cent.

## Open Questions

None
