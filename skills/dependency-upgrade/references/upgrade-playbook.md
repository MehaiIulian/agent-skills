# Dependency Upgrade Playbook

Reference for [../SKILL.md](../SKILL.md). Commands are starting points: check the project's tool version and its docs before running them. "—" means the ecosystem has no native command; the cell names the usual companion tool instead of inventing flags.

## 1. Ecosystem command table

| Ecosystem | List outdated | Upgrade one package | Frozen install (verification / CI) | Read-only audit |
| :--- | :--- | :--- | :--- | :--- |
| npm | `npm outdated` | `npm install <pkg>@<version>` | `npm ci` | `npm audit` (read-only; `npm audit fix` writes — run it only as a reviewed batch) |
| pnpm | `pnpm outdated` | `pnpm update <pkg>@<version>` (or `pnpm add <pkg>@<version>` across a major) | `pnpm install --frozen-lockfile` | `pnpm audit` |
| yarn 2+ (berry) | — / `yarn upgrade-interactive` (TTY only, requires `interactive-tools` plugin on 2/3) or `yarn npm info <pkg> --fields version` | `yarn up <pkg>@<version>` | `yarn install --immutable` | `yarn npm audit` |
| yarn 1 (classic) | `yarn outdated` | `yarn upgrade <pkg>@<version>` | `yarn install --frozen-lockfile` | `yarn audit` |
| pip + pip-tools | `pip list --outdated` | `pip-compile --upgrade-package <pkg>==<version>` then `pip-sync` | `pip-sync requirements.txt` (or `pip install --require-hashes -r requirements.txt`, which needs a lockfile compiled with `pip-compile --generate-hashes`) | — / use `pip-audit` |
| uv | `uv tree --outdated` | `uv lock --upgrade-package <pkg>` (edit the `pyproject.toml` constraint first across a major) | `uv sync --locked` | — / use `pip-audit` |
| poetry | `poetry show --outdated` | `poetry add <pkg>@^<version>` (or `poetry update <pkg>` within constraints) | `poetry check --lock` (Poetry 1.6+), then `poetry sync` (Poetry 2.x) or `poetry install --sync` (Poetry 1.x; deprecated in 2.x) | — / use `pip-audit` |
| cargo | `cargo update --dry-run` (or the `cargo-outdated` plugin) | `cargo update -p <crate> --precise <version>` (`cargo add <crate>@<version>` across a major) | `cargo build --locked` | — / use `cargo audit` (RustSec) |
| Go modules | `go list -m -u all` | `go get <module>@<version>`, then `go mod tidy` | `go mod verify` + builds with `-mod=readonly` | — / use `govulncheck ./...` |
| Maven | `mvn versions:display-dependency-updates` | `mvn versions:use-dep-version -Dincludes=<group>:<artifact> -DdepVersion=<version>` | — (no native lockfile: pin exact versions, review `mvn dependency:tree`) | — / use the OWASP dependency-check plugin |
| Gradle | `./gradlew dependencyUpdates` (versions plugin) | edit the version in the build file or version catalog, then `./gradlew dependencies --write-locks` | dependency locking enabled (build fails on lock mismatch) | — / use the OWASP dependency-check plugin |
| Bundler | `bundle outdated` | `bundle update --conservative <gem>` | `BUNDLE_FROZEN=true bundle install` (or `bundle config set --local frozen true`, then `bundle install`) | — / use `bundle audit` (bundler-audit) |

Never reach for these shortcuts to make an install pass: `npm audit fix --force`, `npm install --force`, `--legacy-peer-deps`, or deleting `node_modules` and the lockfile to regenerate everything (`rm -rf node_modules package-lock.json`). Do not use them without an explicit, recorded decision in the plan.

## 2. Semver risk matrix

| Change | Runtime dependency | Dev / build-only dependency |
| :--- | :--- | :--- |
| patch (`x.y.Z`) | low — group with other patches; full suite | very low — group freely |
| minor (`x.Y.z`) | low–medium — group, but skim the changelog for deprecations | low — group |
| major (`X.y.z`), or minor on `0.x` | high — own batch, changelog + migration guide, characterization tests | medium — own batch; build/test tooling can break CI |

Adjust the risk upward for: direct packages with a wide usage surface, packages that touch serialization, auth, crypto or I/O, and packages without a changelog. A transitive bump inherits the risk of the direct parent's usage.

## 3. Transitive fixes

Prefer, in order:

1. **Upgrade the direct parent** to a release that already depends on the fixed version.
2. **Pin the transitive version** only when no parent release exists, with a comment and a plan entry "remove when the parent catches up":
   - npm / pnpm: `overrides` in `package.json` (pnpm: `pnpm.overrides`).
   - yarn: `resolutions` in `package.json`.
   - pip / pip-tools / uv: a constraints file (`-c constraints.txt`; uv: `constraint-dependencies`).
   - cargo: `cargo update -p <crate> --precise <fixed-version>` when the parent's version requirement allows that version (the pin lives in `Cargo.lock`). `[patch]` cannot pin a crates.io version (Cargo rejects a `[patch.crates-io]` entry that points back to crates.io); it only swaps in a git or path source, so use `[patch.crates-io]` with a git/path fork only as a last resort.
   - Go: a `replace` directive in `go.mod` (or require the fixed version directly).
   - Maven / Gradle: `dependencyManagement` / dependency constraints.
3. If neither works, record the advisory as open and escalate to `security` (SKILL.md §6).

## 4. Lockfile-diff review checklist

- [ ] Only the packages of this batch (and their transitive closure) changed.
- [ ] No new top-level packages you did not ask for.
- [ ] No registry, source URL or git ref changes (typosquat / dependency-confusion signal).
- [ ] No new install / postinstall / build scripts in added packages.
- [ ] No second major version of the same package unless expected.
- [ ] Integrity hashes present for every new entry.

## 5. Monorepos & workspaces

- Upgrade a shared dependency once at the workspace root so every package resolves the same version.
- Run the affected packages' tests (or the whole workspace) after each batch, not just the package you edited.
