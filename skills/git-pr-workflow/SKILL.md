---
name: git-pr-workflow
description: >-
  Manage Git branch strategy from main by AI-DLC depth (task branches and
  unit branches), atomic conventional commits, diff and secret self-audits,
  base-branch syncing, and structured Pull Request summaries linked to AI-DLC
  specs and test evidence. Use when choosing or naming branches for features or
  units, preparing commits, or opening pull requests.
license: MIT
metadata:
  phase: all
  category: collaboration
  version: "1.1.0"
---

# Git & Pull Request Workflow

Keep version control history clean, atomic, secret-free, and directly traceable to AI-DLC specs and verification evidence.

## Step 1: Pick the Branch Strategy by Depth

Never commit flow-driven work directly to the default branch (`main`). Check with `git branch --show-current` first; if on the default branch, create the task branch before the first edit.

| Depth | Branches | Commits |
| :--- | :--- | :--- |
| `fast-track` | One task branch `<type>/<slug>` | 1 atomic commit (2 max: test + fix) |
| `standard` | Task branch + one `unit/<id>-<slug>` per unit, each cut from the task branch **after** prior units are integrated | 1 atomic commit per unit |
| `deep` | Same as `standard`; units in the same wave may run in parallel only on disjoint files (`state.py register-unit`) | 1 atomic commit per unit |

Naming rules:
- `<type>` is a Conventional Commit type: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `ci`.
- `<slug>` is lowercase kebab-case, ≤ 40 chars, describing the intent (`fix/cart-rounding`, not `fix/bug`).
- Unit branches: `unit/<id>-<slug>` with `<id>` being the unit ID from `.aidlc/state.json`, lowercased (`U1` → `unit/u1-token-rotation`).
- Parallel units need isolated checkouts: one `git worktree` per unit branch (Claude Code: `Agent` with `isolation: "worktree"`; Antigravity: `share` workspace per author).

## Step 2: Audit Working Tree Before Staging

1. Run `git status` and `git diff` to verify only intended files are modified (no temp artifacts, debug logs, `.aidlc/` runtime scratch if gitignored, or accidental edits outside unit scope).
2. Scan staged/unstaged diffs for secrets, API keys, local absolute user paths, or unintended binary files.
3. Confirm all tests and validators pass **after** the final edit.

## Step 3: Atomic Conventional Commits

- Format (Conventional Commits): `<type>(<scope>): <imperative summary>` (≤ 72 chars), with a human-readable body following [commit-message](../commit-message/SKILL.md) (`skills/commit-message/SKILL.md`) that answers **Why**, **What**, **How**, and **Impact** in order. Scope is the component or agent (`feat(installer): ...`, `fix(orchestrator): ...`).
- Group only cohesive changes; generated files (`rules/gates.md`, agent tuning blocks, `.claude/agents/`) go in the same commit as the config change that produced them.
- During multi-unit Construction, commit units one by one: each unit branch contains **only** that unit's changes and yields an alignment line for `orchestrator`:
  `<branch> (<sha>) | <unit-id> | <BR/FR IDs> | <1-line summary> | <docs & app-context alignment>`

## Step 4: Integrate Units & Sync With the Base Branch

- Record the task-branch commit SHA before integrating each unit or wave; merge unit branches into the task branch in dependency order with `git merge --no-ff unit/<id>-<slug>` and confirm `git status` shows no conflict markers or out-of-scope files.
- To pick up base-branch changes, prefer `git merge origin/<base>` into the task branch. Rebase only branches that were never pushed.
- On rollback, revert non-destructively (`git revert --no-edit` via `scripts/state.py rollback --git-revert`), capture diffs in `.aidlc/rollbacks/`, and prompt the user to review all changes before continuing.
- Never use destructive git flags (`reset --hard`, `push --force`, `clean -fd`, `branch -D`) without explicit user authorization. If a force push is authorized, use `--force-with-lease`.

## Step 5: Push & Draft an Evidence-Backed PR

Push and open PRs only with user authorization. Target the default branch unless told otherwise; PR title = the Conventional Commit summary of the change.

Include in the PR description:
1. **Why & What**: Link to `.aidlc/inception/requirements.md` / design summary and bulleted behavioral changes.
2. **Verification Evidence**: Exact commands executed (`pytest`, `unittest`, `validate.py`, linters) with observed counts.
3. **Review & Security Status**: Reference `verifier` / `security` sign-off and any follow-ups.
4. **Operational Notes**: Migrations, config changes, or rollback steps if applicable.

## Step 6: Clean Up After Merge

Once the PR is merged: switch back to the default branch, pull, and delete merged local branches with `git branch -d` (safe delete; refuses unmerged work). Delete remote branches only with user authorization.
