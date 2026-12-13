# Shared AI-DLC core with isolated Claude Code and Antigravity adapters

## Outcome

The repository owner can let Claude Code optimize the Claude Code harness and Gemini optimize the Antigravity harness, in parallel, without either harness changing what the other one installs or how it behaves. The skills, agent roles, rules and governance stay defined once, on `main`, and both harnesses use that same definition. Today harness-specific code and settings are mixed into shared files (`scripts/install.py`, `scripts/hooks/gate_guard.py`, `config/config.json`, root `CLAUDE.md`, `plugin.json`, `hooks.json`, `.claude/`), so any harness-specific change risks a conflict with the other harness.

## Success Criteria

1. Phase 1 is behaviour-preserving: for each command `install.py claude-code --scope user`, `install.py claude-code --scope project --project <dir> --with-hooks`, `install.py antigravity --scope user` and `install.py antigravity --scope project --project <dir>`, run into an empty target directory, the installed files are byte-identical before and after Phase 1, except for lines that contain the absolute path of the repository.
2. A change confined to files under `harnesses/antigravity/` changes 0 files in the output of the four install commands for `claude-code` listed in criterion 1.
3. A change confined to files under `harnesses/claude-code/` changes 0 files in the output of the four install commands for `antigravity` listed in criterion 1.
4. A harness overlay that sets any key outside models, tools, hooks and instructions (for example a gate approver, a governance mode, a verification requirement, a volume level or an orchestration limit) makes `python3 scripts/validate.py` exit 1 with an error naming the overlay file and the key.
5. Skill text exists once: `git ls-files '*SKILL.md'` lists 0 files outside `skills/`, and an edit to a file under `skills/` appears in both harness installs after re-running each install command once.
6. CI runs the four existing checks (`validate.py`, `evals.py validate`, `tune.py apply --check`, `unittest discover`) plus all install commands from criterion 1 on every pull request, and the pull request fails when any of them exits non-zero.
7. In Phase 2, each harness's pull request changes only files under its own `harnesses/<harness>/` directory: `git diff --name-only main...<branch>` lists 0 paths outside it.
8. In Phase 2, each harness's pull request lists every optimization it makes in `harnesses/<harness>/README.md`, one entry per optimization, each with the command or test that shows it works.
9. `README.md` and `docs/architecture.md` describe the core / adapter split and link to both `harnesses/claude-code/README.md` and `harnesses/antigravity/README.md`, and every one of those links resolves to an existing file.

## Constraints

- Two phases. Phase 1 (criteria 1 to 6 and 9) is done by Claude Code: it moves shared and harness-specific files into the core plus `harnesses/claude-code/` and `harnesses/antigravity/` layout, builds the installer composition and the overlay validation. Phase 2 (criteria 7 and 8) starts only after Phase 1 is merged into `main`; then Claude Code and Gemini work in parallel, each only in its own `harnesses/<harness>/` directory.
- A core change needed during Phase 2 goes in its own pull request against `main`, separate from the harness pull request.
- `main` is the only long-lived branch. Work branches are short-lived and merged into `main` through pull requests.
- A harness overlay may set only models, tools, hooks and instructions. Gate approvers, governance modes, verification requirements, volume levels and orchestration limits stay in the shared core config and are the same for both harnesses.
- The install commands keep their current targets and flags (`claude-code`, `antigravity`, `--scope`, `--project`, `--method`, `--only`, `--with-hooks`, `--skills`, `--uninstall`, `--dry-run`, `--target-dir`), and an existing user install keeps working after re-running the same command.
- Each harness run uses its own git worktree and branch, so the two runs never share `.aidlc/state.json` or a checked-out branch.
- The AI-DLC flow does not change: gates, modes, agent roles, skill procedures and `scripts/state.py` enforcement stay as they are.
- Python stays stdlib-only and must run on Python 3.12 (the CI version).

## Non-Goals

- Long-lived per-harness branches.
- Support for harnesses other than Claude Code and Google Antigravity.
- Changing gate policy, governance modes, agent roles or skill procedures.
- Rewriting skill content for one harness.

## Context

The repository is the AI-DLC plugin (7 agents, 17 skills). After the integration pull request of 2026-12-13, `main` contains per-project volume (`state.py volume`), per-project tuning (`.aidlc/tuning.json`, read only by Claude Code project installs), the outcome-intake skill, and installers for Antigravity and Claude Code only (Cursor and Codex exporters were removed).

Harness-specific parts today: `HARNESS_TOOL_MAPS` and model-tier mapping (`pro` to `opus`, `flash`/`flash_lite` to `haiku`) in `scripts/install.py`; `scripts/hooks/gate_guard.py` answers both Antigravity and Claude Code hook payloads; `plugin.json` and `hooks.json` (Antigravity, hook enabled by default) at the repository root; `CLAUDE.md`, generated `.claude/agents/` and `.claude/settings.json` for Claude Code. Agent tool allowlists use Antigravity's native tool names as the canonical names. Claude Code reads `CLAUDE.md` from the repository root, and the Antigravity user install symlinks the plugin directory to the repository root.

On 2026-12-13 the owner reviewed and rejected one long-lived branch per harness, because shared files (installer, hook, config, generated agent files) would conflict on every merge from `main`.

## Acceptance

- The repository owner runs the four commands from criterion 1 into empty directories on the commit before Phase 1 and on the Phase 1 merge commit, and `diff -r` shows no difference other than absolute repository paths.
- The repository owner adds a model override for one agent in the Antigravity overlay, re-runs the Claude Code installs and sees 0 changed files, then adds `require_verifier_for_code_changes` to the same overlay and sees `validate.py` exit 1 naming the overlay and the key.
- For each Phase 2 pull request, the repository owner checks `git diff --name-only main...<branch>` and the CI result before merging.

## Open Questions

None
