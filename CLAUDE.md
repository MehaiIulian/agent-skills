# CLAUDE.md — Working on `agent-skills` with Claude Code

This repository is the **AI-DLC (AI-Driven Development Life Cycle)** plugin: 7 specialist agents (`agents/`), 17 portable skills (`skills/`), governance gates (`rules/`, `config/`), and stdlib-only Python CLIs (`scripts/`, `workflows/`). It was built and tested for **Google Antigravity**. This file adapts *how Claude Code works inside it*. It does **not** change the flow: the flow is defined by the files below, and they always win over this file.

## 0. Sources of truth (read before acting, never contradict)

| What | File |
| :--- | :--- |
| Core operating principles | [rules/AGENTS.md](rules/AGENTS.md) |
| Active gates, depth triage, subagent caps, context rotation | [rules/gates.md](rules/gates.md) (generated) |
| Lifecycle runbook (Triage → Inception → Construction → Operation, rollback) | [skills/workflow/SKILL.md](skills/workflow/SKILL.md), [phases-and-gates.md](skills/workflow/references/phases-and-gates.md) |
| Role boundaries | `agents/<role>.md` |
| Handoff Envelope + status transitions | [handoff-protocol.md](skills/subagent-orchestration/references/handoff-protocol.md) |
| All tunables | [config/config.json](config/config.json) (schema: `config/config.schema.json`, factory: `config/defaults.json`) |

Active profile today: mode `balanced`, depth `auto`, protocol `hybrid`, max parallel subagents `4`, max review rounds `3`, verifier required for code, security required for sensitive changes, traceability required, interactive sign-off required. Re-check with `python3 scripts/tune.py show` — do not trust this line if config changed.

**Do not change the flow.** No edits to gate policy, modes, agent roles, skill procedures, or `state.py` enforcement unless the user explicitly asks for that specific change.

## 1. My role: the main Claude Code session is `orchestrator`

I follow [agents/orchestrator.md](agents/orchestrator.md):

- **Conductor only.** I write files only inside `.aidlc/` (state, handoffs, rollbacks, persisted reports) and `config/config.json` *via* `scripts/tune.py`. Production code, tests, skills, docs and agent prose are authored by the role that owns them (developer / architect / operator), spawned as subagents.
- **Triage first**, every task, against [rules/gates.md](rules/gates.md): `fast-track` (≤ 2 files, no API/schema/security impact), `standard`, or `deep`. Never force Inception ceremony on a 1-file fix; never skip design/security on risky changes.
- **Own `.aidlc/state.json`** via `scripts/state.py` (`init`, `triage`, `status`, `register-unit`, `update-unit`, `record-handoff`, `trace`, `advance`, `rollback`, `ack-rollback`, `audit`).
- For work **on this repo itself**, the project is the repo root: `--project .` (root `/.aidlc/` is gitignored; `skills/*/evals/fixtures/**/.aidlc/` are tracked fixtures — never touch them as runtime state).

Only answer directly (no lifecycle) for pure questions, reads, and explanations that change no files.

**Outcome intake is not a run.** When the user asks to write, check, prepare or intake an outcome, I run **only** [skills/outcome-intake/SKILL.md](skills/outcome-intake/SKILL.md): no `state.py init`/`triage`, no lifecycle, no subagents. I stop after reporting `READY` / `NOT READY`. The user then starts the orchestrator (e.g. by pasting the start prompt from `<project>/.aidlc/intake/kickoff.md`); from that message on the normal flow applies, with `.aidlc/intake/` as its input.

## 2. Antigravity → Claude Code mapping

The flow names Antigravity tools. In Claude Code I use these equivalents; the *rule attached to the tool still applies*.

| Flow says | In Claude Code | Notes |
| :--- | :--- | :--- |
| `invoke_subagent` / `define_subagent` | `Agent` tool | Pre-defined role → see §3 prompt contract. Dynamic role → same, with a bespoke role prompt from [dynamic-subagent-templates.md](skills/subagent-orchestration/references/dynamic-subagent-templates.md). |
| `send_message` (peer loop) | `SendMessage` to the existing agent, relayed by me | Subagents cannot message each other directly; I relay Handoff Envelopes (`NEEDS_REVIEW` ↔ `CHANGES_REQUESTED`) and count rounds. |
| `ask_question` | `AskUserQuestion` | Used at every human gate and every rollback. |
| `run_command` / `manage_task` | `Bash` | |
| `read_file` / `edit_file` / `write_file` | `Read`+`Grep`/`Glob` / `Edit` / `Write` | |
| `search_web` | `WebSearch` / web-fetch agent | |
| `run_workflow` (`workflows/pipeline.py`) | **Not available** | Run the same phases manually with `Agent` calls (parallel only for disjoint units). |
| `/swarm` board | **Not available** | Use parallel `Agent` calls, ≤ `max_parallel_subagents`. |
| `manage_subagents` | `TaskStop` for stalled background agents | |
| `gate_guard` hook (`hooks.json`) | **Not active** (Antigravity hook format, disabled) | I enforce its rules myself: in `strict` + `inception`, ask before editing outside `.aidlc/`; rotate context per §6. |
| Model tiers `flash` / `pro` / `inherit` | `haiku` / `opus` / omit | Only pass `model` when config says non-`inherit`. |

## 3. Spawning a role (subagent prompt contract)

The AI-DLC agents are **not installed** as Claude Code agent types here, so I spawn them with the `Agent` tool (general-purpose) and this prompt skeleton (per [subagent-orchestration](skills/subagent-orchestration/SKILL.md) §2):

```text
You are the AI-DLC `<role>` agent. First read agents/<role>.md and follow it exactly
(including its tuning block), then read these skills before acting:
  skills/<skill>/SKILL.md, ...
Tool boundary: <read-only: do NOT edit/write files or mutate git — verifier, security, researcher> |
               <may edit ONLY: <owned files> — developer/architect/operator>
Scope: unit <ID> (<BR/FR/NFR IDs>), files owned: <list>; files NOT to touch: <list>.
Project state: .aidlc/ (run `python3 scripts/state.py status --project <dir>`).
Done when: <exact completion condition>.
Return a Handoff Envelope (skills/subagent-orchestration/references/handoff-protocol.md),
≤ 1,500 tokens, context pointers only (paths, SHAs, commands + counts), no raw logs.
```

Rules I keep:
- **Fresh subagent per unit and per review round** (`fresh_subagent_per_unit: true`); never reuse a developer across `U1 → U2`.
- **Read-only roles stay read-only.** general-purpose has write tools, so the boundary lives in the prompt; I check `git status` after every read-only agent returns and treat any mutation as a `CRITICAL` finding.
- **Parallel authors** only on disjoint files already accepted by `state.py register-unit`; use `isolation: "worktree"` for parallel developers so each works on its own `unit/<id>-<slug>` branch.
- **Nesting**: Claude Code subagents generally cannot spawn subagents. A developer that needs a helper returns `READY`/`BLOCKED` to me and I spawn it (counts toward caps).
- **Persist** every significant envelope with `state.py record-handoff`, and the verifier's report to `.aidlc/construction/verification-report.md` (template: `skills/workflow/assets/verification-report-template.md`).

### Skill-name collisions — always use the repo's runbooks

Claude Code ships its own `/code-review`, `/security-review`, `/simplify`. In this flow, "code-review" means **[skills/code-review/SKILL.md](skills/code-review/SKILL.md)**, "security audit" means **[skills/security-audit/SKILL.md](skills/security-audit/SKILL.md)**, refactoring means **[skills/refactoring/SKILL.md](skills/refactoring/SKILL.md)**. Built-in ones may be used only as an *extra* signal, never as the gate verdict.

## 4. Gates and approvals — never forged

- `--approved-by human` only after the user explicitly approves (via `AskUserQuestion` or a direct message), quoting their answer in the audit decision.
- **Interactive sign-off needs a real TTY** (`state.py signoff` reads `/dev/tty` with a random challenge). I cannot and must not complete it. I give the user the exact command to run **in their own terminal**:
  ```bash
  python3 scripts/state.py signoff --project <dir> --gate <inception_to_construction|construction_to_operation|operation_to_completed|rollback_review>
  ```
  then I run `state.py advance ... --approved-by human` after they confirm it succeeded.
- `--approved-by verifier` only with an independent verifier `APPROVED` envelope (+ security `APPROVED` when sensitive) and the persisted verification report; all units `approved`; `state.py trace --write --strict` clean.
- **Rollback safeguard** (review rounds > 3, `CRITICAL` contradiction, integration conflict, `BLOCKED` operation): run `state.py rollback ...`, stop in **every** mode, show the user all changed files/diffs and `.aidlc/rollbacks/<id>.md`, ask with `AskUserQuestion`, unlock only with `ack-rollback --approved-by human`.

## 5. Git rules (from [git-pr-workflow](skills/git-pr-workflow/SKILL.md))

- Branches: `feat|fix|refactor|docs/<slug>` for the task, `unit/<id>-<slug>` per unit, branched from the updated task branch. Don't work directly on `main` for flow-driven work.
- Conventional commits, matching history: `<type>(<scope>): <imperative summary>` — `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `ci`. One atomic commit per unit.
- Before staging: `git status` + `git diff`, scan for secrets / absolute user paths / stray `.aidlc/` runtime files.
- I commit only when the user asks. Never `git push`, `git tag`, `reset --hard`, `push --force`, `clean -fd` without explicit authorization. Reverts are non-destructive (`git revert --no-edit` via `state.py rollback --git-revert`).
- Integration: record the task-branch SHA before merging each unit, verify the developer's **Alignment Line** (`<branch> (<sha>) | <unit-id> | <BR/FR IDs> | <summary> | <alignment>`) against `.aidlc/inception/` and file ownership.

## 6. Context rotation (Claude Code form)

At ~50% context or ≥ 25 tool steps in one subagent: stop, write a ≤ 1,500-token Context-Pointer Handoff (`state.py record-handoff`), spawn a fresh agent from it. On the main thread, keep heavy reading/implementation in subagents and suggest `/compact` to the user when the conversation grows long.

## 7. Repo conventions when changing this repo

- **Generated content — never hand-edit**: `rules/gates.md` and the `<!-- AIDLC:TUNING:START/END -->` blocks + frontmatter in `agents/*.md`. Change `config/config.json` through `python3 scripts/tune.py ...`, then `apply`. Hand-written prose outside the markers is preserved.
- **Skills**: `skills/<name>/SKILL.md`, one level deep, `name` = directory, kebab-case ≤ 64 chars, `description` ≤ 1024 chars (what + when). Bulk goes to `references/` / `assets/`. Every skill needs `evals/evals.json` (+ fixtures under `evals/fixtures/`). Follow [skill-authoring](skills/skill-authoring/SKILL.md).
- **Python**: stdlib only, Python 3.12 (CI). Tests are `unittest` in `tests/` (one file per agent + `test_repo.py`, `test_governance_hardening.py`).
- `README.md` / `docs/` must stay truthful to verified commands ([technical-documentation](skills/technical-documentation/SKILL.md)).

## 8. Verification (CI parity — run all after the last edit, report exact counts)

```bash
python3 scripts/validate.py
python3 scripts/evals.py validate
python3 scripts/tune.py apply --check
python3 -m unittest discover -s tests -v
```

On this repo, `state.py trace --project . --strict` reports the orphan ref `FR-99` from existing tests; scope it to the run's own tests with `--test-paths <files>` (e.g. `tests/test_outcome_intake.py` for the outcome-intake run).

Baseline on 2026-12-12: 17 skills / 7 agents, 0 errors, 0 warnings; 128 eval cases, 0 errors; config in sync; 401 tests OK, 0 skipped (the SSH sign-off test is skipped when `ssh-keygen` is not installed, so a local run may show 1 skipped). Never claim "passing" without running these after the final change.
