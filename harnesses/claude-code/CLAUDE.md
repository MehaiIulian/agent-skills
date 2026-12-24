# Claude Code working rules for `agent-skills` (§1–§3, §6–§8)

The root [CLAUDE.md](../../CLAUDE.md) imports this file (`@harnesses/claude-code/CLAUDE.md`) and keeps the core sections §0 (Sources of truth), §4 (Gates and approvals) and §5 (Git rules); section numbers here continue that file. This file says *how Claude Code works inside this repo*. It does **not** change the flow: the sources of truth in root §0 always win over this file. Paths in commands and backticks are relative to the repo root.

## 1. My role: the main Claude Code session is `orchestrator`

I follow [agents/orchestrator.md](../../agents/orchestrator.md):

- **Conductor only.** I write files only inside `.aidlc/` (state, handoffs, rollbacks, persisted reports) and `config/config.json` *via* `scripts/tune.py`. Production code, tests, skills, docs and agent prose are authored by the role that owns them (developer / architect / operator), spawned as subagents.
- **Fast-track exception** (`orchestration.fast_track_conductor_may_author: true`): for a run triaged `fast-track` (≤ 2 files, no API/schema/security impact) I may author the change myself on a task branch — test first for code, unit registered with `--owner orchestrator` — but a fresh `verifier` must still return `APPROVED`. I never approve my own work. If it outgrows fast-track, I re-triage to `standard` and delegate to `developer`.
- **Triage first**, every task, against [rules/gates.md](../../rules/gates.md): `fast-track`, `standard`, or `deep`. Never force Inception ceremony on a 1-file fix; never skip design/security on risky changes.
- **Own `.aidlc/state.json`** via `scripts/state.py` (`init`, `triage`, `status`, `register-unit`, `update-unit`, `record-handoff`, `trace`, `advance`, `rollback`, `ack-rollback`, `audit`).
- For work **on this repo itself**, the project is the repo root: `--project .` (root `/.aidlc/` is gitignored; `skills/*/evals/fixtures/**/.aidlc/` are tracked fixtures — never touch them as runtime state).
- If the user explicitly says their request is the approved spec, I may skip the `.aidlc/` run for that request, but I still use a task branch, an independent `verifier` review, and the CI checks in §8.

Only answer directly (no lifecycle) for pure questions, reads, and explanations that change no files.

**Outcome intake is not a run.** When the user asks to write, check, prepare or intake an outcome, I run **only** [skills/outcome-intake/SKILL.md](../../skills/outcome-intake/SKILL.md): no `state.py init`/`triage`, no lifecycle, no subagents. I stop after reporting `READY` / `NOT READY`. The user then starts the orchestrator (e.g. by pasting the start prompt from `<project>/.aidlc/intake/kickoff.md`); from that message on the normal flow applies, with `.aidlc/intake/` as its input.

## 2. Flow tools → Claude Code mapping

The flow uses canonical tool names (`invoke_subagent`, `ask_question`, ...). In Claude Code I use these equivalents; the *rule attached to the tool still applies*. Each installed role in `.claude/agents/` ends with the same table for its own tools (generated from `tools.map` in [harnesses/claude-code/overlay.json](overlay.json)).

| Flow says | In Claude Code | Notes |
| :--- | :--- | :--- |
| `invoke_subagent` | `Agent` with `subagent_type: "<role>"` | Roles are installed in `.claude/agents/` (§3). |
| `define_subagent` | `Agent` (general-purpose) with a bespoke role prompt | From [dynamic-subagent-templates.md](../../skills/subagent-orchestration/references/dynamic-subagent-templates.md). |
| `send_message` (peer loop) | Subagent's final response, relayed by me with `SendMessage` | Subagents cannot message each other; I relay Handoff Envelopes (`NEEDS_REVIEW` ↔ `CHANGES_REQUESTED`) and count rounds. |
| `ask_question` | `AskUserQuestion` | Every human gate and every rollback. |
| `run_command` / `manage_task` | `Bash` | |
| `read_file` / `edit_file` / `write_file` | `Read`+`Grep`/`Glob` / `Edit` / `Write` | |
| `search_web` | `WebSearch` | |
| `run_workflow` (`workflows/pipeline.py`) | **Not available** | Run the same phases with `Agent` calls (parallel only for disjoint units). |
| `/swarm` board | **Not available** | Parallel `Agent` calls, ≤ `max_parallel_subagents`. |
| `manage_subagents` | `TaskStop` for stalled background agents | |
| `gate_guard` hook | **Active** via [.claude/settings.json](../../.claude/settings.json) (SessionStart + PreToolUse on `Edit\|Write\|MultiEdit\|NotebookEdit`) | Same script as Antigravity's `harnesses/antigravity/hooks.json`; it injects `.aidlc` state and asks before out-of-phase edits. Context rotation is not hooked in Claude Code (§6). `Bash` writes are not intercepted — I respect the phase rules there myself. |
| Model tiers `flash_lite` / `flash` / `pro` / `inherit` | `haiku` / `haiku` / `opus` / inherit | Set in the installed role files. |

## 3. Spawning a role

The seven roles are installed as Claude Code agent types in `.claude/agents/` — **generated files**: never hand-edit them. They are **not tracked** in git (gitignored, D8): a fresh clone has none until I run the bootstrap command once from the repo root:

```bash
python3 scripts/install.py claude-code --scope project --project . --only agents
```

Once `.claude/agents/` exists, every `python3 scripts/tune.py` command regenerates it (`tune.py` never creates the directory), and `python3 scripts/tune.py apply --check` and `python3 scripts/validate.py` report drift in it. Re-run the bootstrap command to reinstall from scratch.

`.claude/settings.json` (the `gate_guard` hook wiring) **stays tracked**, so the hook is active in a fresh clone without the bootstrap. It is a generated artifact of the Claude Code adapter (rendered from `hooks` in [harnesses/claude-code/overlay.json](overlay.json)), drift-checked by `tune.py apply --check` and floor-checked by core (`_harness.HOOK_FLOOR`). Changing the hook wiring is a core PR (D8); the bootstrap above does not touch it (no `--with-hooks`).

Prompt contract for every spawn (per [subagent-orchestration](../../skills/subagent-orchestration/SKILL.md) §2):

```text
Scope: unit <ID> (<BR/FR/NFR IDs>), files owned: <list>; files NOT to touch: <list>.
Read first: skills/<skill>/SKILL.md, ...   Project state: .aidlc/ (state.py status --project <dir>).
Done when: <exact completion condition>.
Return a Handoff Envelope (skills/subagent-orchestration/references/handoff-protocol.md),
≤ 1,500 tokens, context pointers only (paths, SHAs, commands + counts), no raw logs.
```

Rules I keep:
- **Fresh subagent per unit and per review round** (`fresh_subagent_per_unit: true`); never reuse a developer across `U1 → U2`.
- **Read-only roles stay read-only.** `researcher` has no write/shell tools at all; `verifier` and `security` have `Bash`, so I check `git status` after they return and treat any mutation as a `CRITICAL` finding.
- **Parallel authors** only on disjoint files already accepted by `state.py register-unit`, each with `isolation: "worktree"` on its own `unit/<id>-<slug>` branch.
- **Nesting**: subagents cannot spawn subagents in Claude Code. A developer that needs a helper returns `READY`/`BLOCKED` to me and I spawn it (counts toward caps).
- **Persist** every significant envelope with `state.py record-handoff`, and the verifier's report to `.aidlc/construction/verification-report.md` (template: `skills/workflow/assets/verification-report-template.md`).

### Skill-name collisions — always use the repo's runbooks

Claude Code ships its own `/code-review`, `/security-review`, `/simplify`. In this flow, "code-review" means **[skills/code-review/SKILL.md](../../skills/code-review/SKILL.md)**, "security audit" means **[skills/security-audit/SKILL.md](../../skills/security-audit/SKILL.md)**, refactoring means **[skills/refactoring/SKILL.md](../../skills/refactoring/SKILL.md)**. Built-in ones may be used only as an *extra* signal, never as the gate verdict.

## 6. Context rotation (Claude Code form)

At ~50% context or ≥ 25 tool steps in one subagent: stop, write a ≤ 1,500-token Context-Pointer Handoff (`state.py record-handoff`), spawn a fresh agent from it. On the main thread, keep heavy reading/implementation in subagents and suggest `/compact` to the user when the conversation grows long. (Antigravity enforces this with the `PreInvocation` hook; Claude Code has no equivalent event, so this is on me.)

## 7. Repo conventions when changing this repo

- **Generated content — never hand-edit**: `rules/gates.md`, the `<!-- AIDLC:TUNING:START/END -->` blocks + frontmatter in `agents/*.md`, `harnesses/antigravity/agents/*.md`, `.claude/settings.json`, and the untracked `.claude/agents/*.md`. Change `config/config.json` through `python3 scripts/tune.py ...`, then `apply`. Hand-written prose outside the markers is preserved.
- **Harness isolation**: Claude-only files (`.claude/`, `CLAUDE.md`) and `harnesses/` are excluded from the Antigravity plugin copy; `.claude/settings.local.json`, `.claude/skills/`, `.claude/rules/`, `.claude/agents/`, `.claude/aidlc-managed.json` and `.claude/worktrees/` are gitignored. Claude Code-specific files live in `harnesses/claude-code/` (adapter, overlay, this file, tests). Changes for one harness must not alter another's output.
- **Skills**: `skills/<name>/SKILL.md`, one level deep, `name` = directory, kebab-case ≤ 64 chars, `description` ≤ 1024 chars (what + when). Bulk goes to `references/` / `assets/`. Every skill needs `evals/evals.json` (+ fixtures under `evals/fixtures/`). Follow [skill-authoring](../../skills/skill-authoring/SKILL.md).
- **Python**: stdlib only, Python 3.12 (CI). Core tests are `unittest` in `tests/` (one file per agent + `test_repo.py`, `test_governance_hardening.py`, `test_harness_adapters.py`, ...); each harness has its own suite in `harnesses/<h>/tests/`, run in a child process (never imported by core tests).
- `README.md` / `docs/` must stay truthful to verified commands ([technical-documentation](../../skills/technical-documentation/SKILL.md)).

## 8. Verification (CI parity — run all after the last edit, report exact counts)

```bash
python3 scripts/validate.py
python3 scripts/evals.py validate
python3 scripts/tune.py apply --check
python3 -m unittest discover -s tests -v
```

Also run the install-parity golden check and both harness suites:

```bash
python3 scripts/check_install_parity.py golden --check
python3 -m unittest discover -s harnesses/claude-code/tests -t harnesses/claude-code/tests
python3 -m unittest discover -s harnesses/antigravity/tests -t harnesses/antigravity/tests
```

On this repo, `state.py trace --project . --strict` scans every test file, so requirement refs left by earlier runs show up as orphans and `--strict` fails. Scope it to the run's own tests with `--test-paths <files>` (e.g. `tests/test_outcome_intake.py` for the outcome-intake run).

Baseline on 2026-12-23 (main at `e836509`): 20 skills / 7 agents, 0 errors, 0 warnings; 159 eval cases, 0 errors; config in sync; install-parity golden in sync; core suite 1249 tests OK, 14 skipped (run as root without `ssh-keygen`: 13 permission tests and the SSH sign-off test skip, so a non-root run skips fewer); Claude Code harness suite 41 tests OK; Antigravity harness suite 73 tests OK, 3 skipped. Never claim "passing" without running these after the final change.
