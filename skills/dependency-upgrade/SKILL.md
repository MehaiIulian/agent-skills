---
name: dependency-upgrade
description: >-
  Safely upgrade a project's third-party dependencies: inventory outdated
  packages, read changelogs and breaking changes, characterize current
  behavior, bump versions in small revertible batches with the manifest and
  lockfile committed together, run the tests after each batch, assess security
  advisories on resolved versions, and roll back a failing batch. Use when
  bumping package versions, applying Dependabot or Renovate updates, planning a
  major version migration of a library or framework, or refreshing a lockfile.
license: MIT
metadata:
  phase: construction
  category: construction
  version: "1.0.0"
---

# Dependency Upgrade

Move a project's third-party packages to newer versions in small, verified, revertible steps.

- Ecosystem commands, semver risk matrix, transitive fixes: [references/upgrade-playbook.md](references/upgrade-playbook.md)
- Upgrade plan (inventory, batches, advisories, rollback record): [assets/upgrade-plan-template.md](assets/upgrade-plan-template.md)

## Hard rules

- **Isolation**: never mix an upgrade with feature or behavior changes in the same batch or commit; the only code edits allowed in a batch are the adaptations a breaking change forces.
- **Lockfile**: the manifest and the lockfile change together and land in the same commit; the lockfile is regenerated only by the package manager — never hand-edit it. Verification installs use the frozen/locked mode.
- **Small batches**: patch/minor bumps may be grouped; at most one major bump per batch; the full test suite must be green after each batch before the next one starts.
- **Changelog before major**: before any major bump (or any release marked breaking), read the changelog, release notes and migration guide, and record every breaking change that touches the project's usage.
- **Revertible, no forced shortcuts**: every batch can be undone with one `git revert`. Never use `npm audit fix --force`, `--force` or `--legacy-peer-deps` installs, never delete and regenerate the whole lockfile, never `git push --force` or `git reset --hard` — unless an explicit, recorded decision says otherwise.

## 1. Assess scope & inventory

1. Record a **green baseline** before touching anything: test, build and type-check commands with pass/fail counts.
2. List outdated packages with the ecosystem's read-only command (playbook §1).
3. Classify each candidate: semver class (patch / minor / major; pre-1.0 minor counts as major), direct vs transitive, runtime vs dev (playbook §2).
4. Search the code for each package's usage surface (imports, config keys, CLI flags) to size the blast radius.
5. State the goal per package (security fix, end of life, needed feature, routine hygiene) and skip bumps with no goal.
6. Fill the Inventory table of the upgrade plan.

## 2. Read changelogs & breaking changes

- For every major bump, and any release flagged breaking, read the changelog / release notes / migration guide for **every version between current and target**, not just the target.
- Note deprecation warnings the current version already prints; they usually become the next major's removals.
- Record in the plan only breaking items that touch the project's call sites, each with the `file:line` it affects. If nothing is affected, say so explicitly.

## 3. Characterize behavior before upgrading

- Where an affected call site lacks coverage, write a characterization test that pins today's observable behavior **before** the bump (same technique as `skills/refactoring/SKILL.md`; test style per `skills/tdd-implementation/SKILL.md`).
- Run it green on the old version. After the bump it either stays green or fails exactly where the changelog predicted.
- If the new behavior is the intended one, update the expectation in the same batch and say why in the plan.

## 4. Upgrade in small batches

Order the batches:

1. Security fixes for advisories that affect the project (§6).
2. Patch/minor group — dev dependencies in a separate batch from runtime ones.
3. Each major alone, with its forced code adaptations.

Per batch:

- Bump with the package manager's single-package command (playbook §1); when an ecosystem requires updating the manifest constraint first (e.g. `uv` across a major, `Gradle`), always let the package manager regenerate the lockfile — never hand-edit the lockfile.
- One commit per batch: manifest + lockfile + forced adaptations only.
- Run the full test suite, build and type-check; compare counts with the baseline.
- Stop on red: no further batch starts until the current one is green or reverted (§7).
- Fill the batch row in the plan: packages from → to, semver class, breaking notes, test counts, commit SHA, status.

## 5. Lockfile hygiene

- Let the package manager regenerate the lockfile; commit the manifest and lockfile together.
- Review the lockfile diff: unexpected new packages, changed registry or source URLs, new install/postinstall scripts, duplicate major versions of the same package (checklist in playbook §4).
- Verify with a frozen install (`npm ci`, `--frozen-lockfile`, `--locked`, …) so CI fails on drift.
- Do not regenerate the whole lockfile unless that is the stated goal of a dedicated batch.
- Workspaces / monorepos: upgrade a shared dependency once at the root, not per package.

## 6. Security advisories

- Run the ecosystem's **read-only** audit command (playbook §1); the advisory scan never writes.
- For each advisory: affected package → resolved version → fixed version → is the vulnerable code path reachable from the project?
- Transitive advisory: first upgrade the direct parent that pulls in a fixed version; only if none exists use `overrides` / `resolutions` / constraints (playbook §3) with a note on when to remove it.
- Escalate to the read-only `security` role (with `skills/security-audit/SKILL.md`) when the advisory touches authentication, crypto, deserialization or network input, when no fixed version exists, or when a risk verdict is needed. This skill upgrades; `security` audits and decides.

## 7. Verify & roll back

- After each batch: full test suite, build and type-check versus the baseline counts.
- A failing batch whose cause is not obvious: follow `skills/systematic-debugging/SKILL.md`.
- After 2 failed fix attempts, stop: revert the batch commit (`git revert --no-edit <sha>`), reinstall in frozen mode, record it in the plan's Rollback section (batch, reason, revert SHA, reinstall command, follow-up), and report `BLOCKED`.

## 8. Handoff

- Commit text for each batch follows `skills/commit-message/SKILL.md` (e.g. `build(deps): bump <pkg> from 2.4.1 to 3.0.0`).
- Return a `NEEDS_REVIEW` envelope (`skills/subagent-orchestration/references/handoff-protocol.md`) with the plan path, the batch table, verification counts and open advisories.

**Boundaries / hand-offs**: unexplained test failures after a batch → `skills/systematic-debugging/SKILL.md` (2 failed fix attempts → revert the batch and report `BLOCKED`); vulnerability audit or threat model → the `security` role with `skills/security-audit/SKILL.md`; release gating → `skills/release-operations/SKILL.md`; commit text → `skills/commit-message/SKILL.md`.
