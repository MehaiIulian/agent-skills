# Writing a Strict Outcome File

An outcome file says **what result the human wants and how they will know it is achieved**. It is the authoritative input for an AI-DLC run: the orchestrator traces every requirement back to a numbered Success Criterion (`OC-n`) and treats anything else as a Non-Goal. Vague or incomplete outcomes produce vague runs, so `outcome.py check` is deliberately strict.

Start from [the template](../assets/outcome-template.md) (`outcome.py new --out <path> --title "<title>"`). Keep all seven sections, in order. Guidance goes in HTML comments only.

## Rules per section

| Section | Write | Avoid |
| :--- | :--- | :--- |
| `# Title` | One line naming the user-visible result ("Password reset by email"). | Solution names ("Add Redis cache"), ticket numbers only. |
| `## Outcome` | 2-4 sentences: who gets which observable result, and why it matters now. | Implementation plans, lists of tasks. |
| `## Success Criteria` | A **numbered** list. One observable, measurable behaviour per item. | Bullets (`-`) — they get no `OC` id; several behaviours in one item. |
| `## Constraints` | Hard limits the solution must respect: platforms, compatibility, data, budget, deadlines, mandated vendors. | Preferred designs disguised as constraints. |
| `## Non-Goals` | Things a reader might expect but that are explicitly out of scope. | Leaving it empty: write `None` if there are none. |
| `## Context` | Current behaviour, affected users and systems, links, earlier decisions. | Secrets, credentials, personal data. |
| `## Acceptance` | Who accepts the result, and the concrete check they run. | "Looks good to the team". |
| `## Open Questions` | While drafting: one bullet per unresolved question. Before READY: exactly `None`. | Hiding a question inside another section. |

## Success criteria: one observable behaviour, measurable

Each numbered item becomes `OC-1`, `OC-2`, ... in source order. A strong criterion:

- describes **behaviour observable from outside** (what a user, an API client or an operator sees);
- has a **measurable threshold**: a number with a unit, a status code, an exact message, a count;
- states **one** behaviour (split "and" lists into separate items);
- says **what**, not **how** (no technology choices unless they are real constraints);
- can be checked by the person named in `## Acceptance`.

Continuation lines indented under an item belong to it. `check` warns (`W-VAGUE`) when a criterion uses a vague term such as *fast, easy, robust, scalable, secure, reliable, intuitive, appropriate, etc.* and contains no number.

### Weak → strong

| Weak criterion | Why it is weak | Strong criterion |
| :--- | :--- | :--- |
| Export is fast. | Vague term, no threshold. | Exporting 10,000 invoices completes in under 5 s. |
| The API is secure. | Not observable. | Requests to `/api/*` without a valid session token return HTTP 401. |
| Use Redis to cache search results. | A solution, not an outcome. | Repeated searches return in under 200 ms at the 95th percentile. |
| Users like the new checkout. | Not verifiable. | In a moderated test with 5 users, at least 4 complete checkout without help. |
| Handle payment errors appropriately, etc. | Vague and open-ended. | When the payment provider does not answer within 10 s, the user sees "Payment pending" and is charged at most once. |
| Login works and is logged and rate-limited. | Three behaviours in one item. | Three numbered items, one per behaviour, each with its threshold. |

## Constraints are not solutions

A constraint is something the solution **must** respect whatever design is chosen ("must run on the existing PostgreSQL 15 database", "no new email vendor", "ship before 2027-03-01"). If removing the sentence would only change *how* the result is built, it is a design preference: leave it to Inception or move it to `## Context` as background.

## Non-goals

List what a reasonable reader might assume is included but is not: other platforms, adjacent features, migrations, admin UIs. Everything not traceable to an `OC-n` is a Non-Goal anyway; naming the likely ones prevents scope creep.

## Acceptance

Name the accepting person or role and the concrete check: which environment, which steps, which numbers. Acceptance must not be empty.

## Open Questions discipline

While drafting, write every unresolved question as a bullet. The agent running this skill asks the user each one and never answers on the user's behalf. Once every question is answered (and the answers are written into the right section), replace the list with `None`. An outcome with open questions is `NOT_READY`.

## What `check` reports

| Code | Severity | Meaning |
| :--- | :--- | :--- |
| `E-NO-TITLE` | error | No `# Title` line, or an empty one (such as `# #`). |
| `E-TITLE-LENGTH` | error | The title is longer than 120 characters. |
| `E-CONTROL-CHAR` | error | A control character (tab and CRLF line endings are allowed; a lone CR is not), a bidi control (U+061C, U+200E, U+200F, U+202A-U+202E, U+2066-U+2069), U+2028/U+2029, or a BOM after the file start. |
| `E-MISSING-SECTION` / `E-DUPLICATE-SECTION` | error | A required `##` section is missing or appears twice. |
| `E-EMPTY-OUTCOME` | error | `## Outcome` is empty. |
| `E-NO-CRITERIA` | error | No numbered item in `## Success Criteria`. |
| `E-EMPTY-ACCEPTANCE` | error | `## Acceptance` is empty. |
| `E-PLACEHOLDER` | error | A template placeholder (`<...>`, `TODO`, `TBD`, `FIXME`) is left outside code spans, code blocks and comments. |
| `E-OPEN-QUESTIONS` | error | `## Open Questions` is not `None` / `N/A`. |
| `W-VAGUE` | warning | A criterion uses a vague term and has no number. |
| `W-EMPTY-SECTION` | warning | `Constraints`, `Non-Goals` or `Context` is empty (write `None`). |
| `W-UNKNOWN-SECTION` | warning | An extra `##` section; move its content into a required one. |
| `W-NON-NUMBERED-CRITERION` | warning | A bullet in Success Criteria; it gets no `OC` id. |
| `W-FORMAT-CHAR` | warning | An invisible format character such as ZWNJ (U+200C), ZWJ (U+200D) or soft hyphen (U+00AD); keep it only if the text needs it. |

`READY` means zero errors. Warnings are allowed when the user accepts them.

## Worked example

This complete outcome passes `check` with no warnings.

<!-- outcome-intake:worked-example -->
````markdown
# Password reset by email

## Outcome

Registered users who forget their password can set a new one through a link sent by email, without contacting support. Support currently resets about 40 passwords per week by hand.

## Success Criteria

1. A user who submits a registered email address on the "Forgot password" page receives a reset email within 2 minutes.
2. The reset link works once and expires 30 minutes after it was sent; a used or expired link shows "This link has expired" and offers to send a new one.
3. Submitting an unregistered email address shows the same confirmation message as a registered one, and no email is sent.
4. After a successful reset, every existing session of that user is signed out within 1 minute.
5. At most 5 reset requests per email address per hour are accepted; further requests return HTTP 429.

## Constraints

- Email is sent through the existing transactional email provider; no new vendor.
- The current password policy stays unchanged (at least 12 characters).

## Non-Goals

- SMS or authenticator-app recovery.
- Redesigning the login page.

## Context

Accounts live in the `users` table of the main PostgreSQL database. The web app already sends sign-up confirmation emails through the same provider.

## Acceptance

- The product owner resets the password of a test account on staging end to end, including one attempt with an expired link.
- Two weeks after release, support confirms that manual password resets dropped below 10 per week.

## Open Questions

None
````
