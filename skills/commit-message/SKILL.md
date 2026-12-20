---
name: commit-message
description: >-
  Generate human-readable, easy-to-understand Git commit messages from a
  structured Why, What, How, and Impact template, and lint commit drafts for
  clarity, Conventional Commit headers, line wrapping, and secret safety. Use
  when drafting, formatting, reviewing, or rewriting commit messages from diffs
  in Antigravity or Claude Code.
license: MIT
metadata:
  phase: all
  category: collaboration
  version: "1.0.0"
---

# Human-Readable Commit Message Authoring (`Why / What / How / Impact`)

Turn code diffs and verification results into clear, human-readable Git commit messages that follow a single structured template answering **Why**, **What**, **How**, and **Impact** in exact order.

- Canonical template: [assets/commit-template.md](assets/commit-template.md) and [assets/gitmessage.txt](assets/gitmessage.txt)
- Writing rules & worked examples: [references/commit-writing-guide.md](references/commit-writing-guide.md)
- Harness & `commit-scribe` subagent guide: [references/harness-adapters.md](references/harness-adapters.md)
- CLI helper (inspect, template, render, check): [scripts/commit_msg.py](scripts/commit_msg.py)

## Step 1: Inspect the Diff & Safety Hazards

Run the read-only inspector against staged changes (or pass `--rev <ref>` to review an existing commit):

```bash
python3 <skill>/scripts/commit_msg.py inspect --project <project> --staged
```

Stop and clean up before committing if the inspector flags:
- Protected branch (`main` / `master`) — move to a task or unit branch per `skills/git-pr-workflow/SKILL.md`.
- Sensitive files (`.env*`, `*.pem`, `*.key`, credentials) or raw secret patterns (never copy raw secrets into a commit message).
- Debug artifacts (`console.log`, `pdb.set_trace()`, `breakpoint()`, `*.log`) or hardcoded local paths (`/Users/...`, `/home/...`).

## Step 2: Gather Context & Verification Evidence

Read the changed code, related requirement/issue IDs (`BR-*`, `FR-*`, `#issue`), and the **actual** test or validator command output produced after the final edit. Never invent test counts or claim checks ran when they did not.

## Step 3: Draft Using the `Why / What / How / Impact` Template

Follow [references/commit-writing-guide.md](references/commit-writing-guide.md) and [assets/commit-template.md](assets/commit-template.md):

1. **Header**: `<type>(<scope>): <imperative summary>` (`<= 72` chars, plain English, no trailing period, lowercase start; add `!` for breaking changes).
2. **`Why:`** — Motivation first: 1–3 plain-language sentences describing the problem, bug, risk, or user goal.
3. **`What:`** — Observable change: bullets describing behavior or capability changes rather than listing edited filenames.
4. **`How:`** — Key design choice: concise bullets covering the mechanism, trade-off, or why alternatives were avoided without line-by-line diff narration.
5. **`Impact:`** — Concrete effect & confidence: caller/API/config/migration effects, rollback safety, and verified test/validator evidence. Never write `"N/A"`, `"None"`, or `"see diff"`.

Add optional trailers (`BREAKING CHANGE:`, `Refs:`) after a blank line below `Impact:`.

You can render a wrapped, validated message directly with:

```bash
python3 <skill>/scripts/commit_msg.py render \
  --type fix --scope cache \
  --subject "prevent stampede when hot session keys expire" \
  --why "Concurrent requests missed expired hot keys and overloaded the primary DB." \
  --what "Allow one in-flight refresh per key while other callers wait." \
  --what "Add bounded jitter so session expirations spread evenly." \
  --how "Guard cache population with a per-key single-flight lock and +/- 10% TTL jitter." \
  --impact "Removes DB expiry spikes with no API or config changes." \
  --impact "Safe to revert cleanly; verified by 18 passing cache tests."
```

## Step 4: Lint the Draft Until `READY`

Validate every draft (file path or stdin `-`):

```bash
python3 <skill>/scripts/commit_msg.py check <draft-file> --strict
```

Fix every `[CODE]` error/warning reported (`E-HEADER`, `E-HEADER-LEN`, `E-BLANK-SEP`, `E-MISSING-SECTION`, `E-SECTION-ORDER`, `E-EMPTY-SECTION`, `E-BOILERPLATE-SECTION`, `E-VAGUE-SUBJECT`, `E-PLACEHOLDER`, `E-SECRET`, `W-SUBJECT-PERIOD`, `W-LINE-LEN`, `W-LOCAL-PATH`) until it prints `READY` (exit `0`).

## Step 5: Hand Off or Commit (Only When Authorized)

- **Read-only roles (`commit-scribe`)**: Return the `READY` commit message verbatim in a Handoff Envelope without mutating git history.
- **Authoring roles (`developer`, `operator`, `orchestrator`)**: Commit **only when the user authorized committing**, using `git commit -F <msg-file>` (never commit directly on `main`, and never run `git push` without explicit authorization). See [references/harness-adapters.md](references/harness-adapters.md) for Antigravity, Claude Code, and headless PR-gated flows.
