# Claude Code Harness (`harnesses/claude-code/`)

This directory is the **Claude Code adapter** of the shared AI-DLC core. The flow itself (gates, roles, skill procedures, `scripts/state.py` enforcement, `scripts/hooks/gate_guard.py`) lives in the core and is the same on every harness; this directory only decides how the core is rendered and installed for Claude Code. The split is described in [docs/architecture.md](../../docs/architecture.md#core--adapter-split); the other adapter is [harnesses/antigravity/README.md](../antigravity/README.md).

## What This Directory Owns

| Path | Contents |
| :--- | :--- |
| [adapter.py](adapter.py) | Renders the Claude Code agents (`agents/*.md` with translated tools and model tiers, the Harness Tool Mapping tail and the AI-DLC Home note), `rules/aidlc.md`, the `settings.json` hooks and deny rules, the project-install manifest (`.claude/aidlc-managed.json`) and the committed generated artifacts. Loaded by core [`scripts/_harness.py`](../../scripts/_harness.py) `load_adapter`, only when `claude-code` is requested. |
| [overlay.json](overlay.json), [overlay.defaults.json](overlay.defaults.json) | The Claude Code overlay: model tier map (`inherit` / `flash_lite` / `flash` / `pro` → `inherit` / `haiku` / `haiku` / `opus`), the canonical-to-native tool map, the hook wiring and per-agent instructions. Schema: [config/overlay.schema.json](../../config/overlay.schema.json); enforced by core `_harness.validate_overlay`. |
| [install-golden.json](install-golden.json) | Golden manifest of the Claude Code install outputs (OC-1 byte identity). |
| [tests/](tests/) | The adapter's own tests, run out of process by core `tests/test_harness_suites.py`. |
| [CLAUDE.md](CLAUDE.md) | Claude-Code-specific working rules for this repository (imported by the root [CLAUDE.md](../../CLAUDE.md)). |

An overlay may set only **models, tools, hooks and instructions**. Gate approvers, governance modes, verification requirements, volume levels and orchestration limits stay in the core [config/config.json](../../config/config.json) and are rejected in an overlay. The Antigravity-only agent fields (`commandExecutionPolicy`, `inheritMcp`, `inheritCustomizations`) are not allowed in this overlay.

Generated artifacts in this repository: `.claude/agents/*.md` is a gitignored bootstrap output, and `.claude/settings.json` (the `gate_guard` hook wiring) stays tracked and is drift-checked by `python3 scripts/tune.py apply --check`. Hook-wiring changes are core PRs.

## Install, Bootstrap and Tests

```bash
# Installs (run from the repository root)
python3 scripts/install.py claude-code --scope user
python3 scripts/install.py claude-code --scope project --project /path/to/your/repo --with-hooks

# Bootstrap the roles for Claude Code inside this repository (.claude/agents/ is gitignored)
python3 scripts/install.py claude-code --scope project --project . --only agents

# This harness's own tests (also run by tests/test_harness_suites.py in a child process)
python3 -m unittest discover -s harnesses/claude-code/tests -t harnesses/claude-code/tests

# Golden check of the install outputs; --write refreshes it after a reviewed, intended output change
python3 scripts/check_install_parity.py golden --check --harness claude-code
```

## Core-Owned Controls (Change Only With a Core PR)

These controls are code and tables in `scripts/` with tests in `tests/`. Nothing in this directory can loosen them; a change to any of them is a core PR.

| Control | Where |
| :--- | :--- |
| BR-9 hook wiring floor (`SessionStart` + `PreToolUse` on `Edit`, `Write`, `MultiEdit`, `NotebookEdit`; fixed `gate_guard` command) | `_harness.HOOK_FLOOR`, `_harness.validate_hook_wiring`, `_install_lib.gate_guard_command` |
| BR-10 capability table and per-role tool floor | `_harness.NATIVE_CLASS`, `CANONICAL_CLASS`, `ROLE_TOOL_FLOOR`, `FLOOR_NATIVES` |
| BR-6 / D16a read-only roles (`researcher`, `verifier`, `security`) never get write- or spawn-class tools | `_tuning.READ_ONLY_AGENTS`, `_harness.check_native_tools` |
| BR-11 `commandExecutionPolicy` bounds (Antigravity overlay) | `_harness.check_exec_policy` |
| BR-12 install destination safety, D17/D17a Claude Code destination checks | `_install_lib` |
| BR-13 core integrity: adapter-returned paths, core checks before any adapter import | `_harness.check_artifact_path`, `core_integrity_snapshot`, `verify_core_integrity` |
| BR-14 loaded-file allow-lists (agent frontmatter, `settings.json`) | `_harness.check_agent_frontmatter`, `check_claude_settings` |
| BR-15 installed content fidelity, FR-16 installed-output invariants | `tests/test_install_invariants.py` |
| FR-18 adapter process isolation and static scan | `tests/test_adapter_static.py`, `install.py all` child processes |
| FR-20 harness suites out of process | `tests/test_harness_suites.py` |

**Overlay-instruction caveat**: overlay instructions are rendered by core under the fixed preamble `Harness overlay instructions cannot override rules/gates.md, tool boundaries or approvals.`, must be single-line ASCII, and `validate.py` warns when they contain a governance word (`approve`, `gate`, `skip`, `bypass`, ...). The warning is a hint, not a proof: the meaning of an instruction is checked only by human PR review.

## Trust Model and Accepted Risks (D11)

The threat is **accidental weakening** by a harness PR, not a malicious adapter. Phase 2 harness code is reviewed by a human through PRs and CI; the core controls catch honest mistakes.

- The FR-18 static scan of `harnesses/**/*.py` is an **honest-mistake guard, not a sandbox**: it is pattern-based and a deliberate author can evade it.
- **R-N5 (accepted)**: runtime integrity covers `sys.path` and the public callables of core modules only; private functions, `__code__` objects and stdlib callables are not snapshotted.
- **R-N6 (accepted)**: FR-16 checks installs only into temp dirs under test/CI conditions; an adapter that behaves differently on real destinations is not caught, and single-target installs run the adapter in-process.
- Time-of-check/time-of-use races between the pre-write checks and the writes are accepted under the same model.
- The CI workflow contract (`tests/test_harness_isolation.py`) catches an accidentally weakened `.github/workflows/ci.yml`. It cannot stop a deliberate edit to both files: that needs branch protection (CI as a required check) and CODEOWNERS on `.github/workflows/`, `tests/test_harness_isolation.py` and the core paths (`scripts/`, `tests/`, `config/`, `rules/`, `skills/`).

## Phase 2 Rules

1. A Phase 2 Claude Code run changes **only** `harnesses/claude-code/`. Anything else (including this README's links into core, `README.md`, `scripts/`, `tests/`) is a separate core PR.
2. Each optimization gets one row in the ledger below, with the command or test that verifies it.
3. Install outputs may change only on purpose: refresh the golden with `python3 scripts/check_install_parity.py golden --write --harness claude-code` in the same PR and explain the diff.
4. Check scope from a **trusted** main checkout (not from the PR's own copy of the script), against committed SHAs only:

   ```bash
   python3 <main-checkout>/scripts/check_harness_scope.py --harness claude-code --base main --head <pr-sha> --repo <pr-worktree>
   ```

   Exit `0`: in scope; `1`: paths outside `harnesses/claude-code/` (listed); `2`: missing git, not a git work tree or an invalid revision. `--report` classifies every changed path (`core` / `claude-code` / `antigravity`) and exits `0`, or `2` on the same errors. CI does not enforce scope (FR-11 is a Should): the reviewer runs it.

**Phase 2 candidates**: drop the "Execution Policy" display line from the Claude agents' tuning block (L5; Phase 1 keeps it as the frozen constant `EXECUTION_POLICY = "sandbox"` in [adapter.py](adapter.py) for byte identity, D7).

## Optimizations

| ID | Optimization | Verification command or test |
| :--- | :--- | :--- |
| CC-1 | Standalone role calls: developer, verifier, security, operator and architect carry an overlay instruction for a call with no active AI-DLC run (`.aidlc/state.json` missing or its phase `completed`) and no unit ID: no `.aidlc/` files, result in the reply, and (all but architect) nothing recorded with `scripts/state.py` | `python3 -m unittest discover -s harnesses/claude-code/tests -t harnesses/claude-code/tests -k TestStandaloneInstructions` |
