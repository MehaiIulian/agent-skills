# Dependency Upgrade Plan — <project / scope>

- **Goal**: <security fix | end of life | needed feature | routine hygiene>
- **Ecosystem / package manager**: <e.g. npm 10, uv 0.5>
- **Manifest / lockfile**: <e.g. package.json + package-lock.json>
- **Baseline (before any change)**: tests <passed>/<total>, build <ok/fail>, type-check <errors>; commit `<sha>`
- **Frozen install command**: <e.g. npm ci>

## Inventory

| Package | Current | Target | Semver class | Direct / transitive | Runtime / dev | Usage surface (files) | Goal |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| <pkg> | <x.y.z> | <x.y.z> | patch / minor / major | direct | runtime | <paths> | <why> |

## Batches

One commit per batch (manifest + lockfile + forced adaptations only); at most one major per batch; the next batch starts only when this one is green.

| Batch | Packages (from → to) | Semver class | Breaking notes / changelog link | Tests (pass/fail counts) | Commit SHA | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| B1 | <pkg> 1.2.3 → 1.2.9 | patch | none | <n>/<n> | `<sha>` | planned / green / reverted |

### Breaking changes affecting this project

| Batch | Package | Breaking change (version) | Affected call site (`file:line`) | Characterization test | Adaptation |
| :--- | :--- | :--- | :--- | :--- | :--- |

## Advisories

| Advisory ID | Package (resolved version) | Direct parent | Fixed in | Reachable? | Fix (parent upgrade / override + removal note) | Escalated to `security`? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |

## Rollback

| Batch | Reason | Revert SHA (`git revert --no-edit <sha>`) | Reinstall command (frozen) | Follow-up |
| :--- | :--- | :--- | :--- | :--- |
