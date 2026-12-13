# AI-DLC Architecture Blueprint

This repository separates **portable domain knowledge (`skills/`)**, **tunable specialist personas (`agents/` + `config/`)**, and **hybrid multi-agent orchestration (`scripts/`, `workflows/`, `rules/`, `hooks.json`)** so skills stay reusable across tools while execution remains controllable.

## Three-Layer Design

```mermaid
flowchart TD
    L3["Layer 3: Hybrid Orchestration & Governance\nrules/gates.md · scripts/state.py · workflows/pipeline.py · hooks.json"]
    L2["Layer 2: Tunable Specialist Agents\nconfig/config.json --(scripts/tune.py)--> agents/*.md"]
    L1["Layer 1: Portable Skill Library (agentskills.io + Antigravity)\nskills/<name>/SKILL.md + references/ + assets/ + evals/"]
    L3 --> L2 --> L1
```

1. **Layer 1 — Portable Skills (`skills/`)**: 17 self-contained `SKILL.md` folders placed one level deep under `skills/`, each with behavioral evals in `evals/evals.json`. Using progressive disclosure, only `name` and `description` enter startup context; full procedures and `references/`/`assets/` load on demand. One skill runs *before* any orchestrator run: [`outcome-intake`](../skills/outcome-intake/SKILL.md) turns a strict outcome file into kickoff files under `.aidlc/intake/` and stops; it is user-invoked and bound to no agent in `config/config.json` (as is `skill-authoring`).
2. **Layer 2 — Tunable Agent Personas (`agents/*.md` + `config/config.json`)**: Each specialist defines a tool allowlist (canonical names, translated per harness by `scripts/install.py`), model tier, `mainAgent`/`subagent` visibility, bound `skills/`, and a managed tuning block (`<!-- AIDLC:TUNING:START/END -->`). Hand-written instructions outside the markers are preserved across every `scripts/tune.py apply` sync.
3. **Layer 3 — Hybrid Orchestration & State (`scripts/state.py`, `workflows/`, `rules/`)**:
   - **Direct Delegation (`invoke_subagent`)**: Parent invokes tuned specialists for scoped steps.
   - **Dynamic Subagent Spawning (`define_subagent`)**: Parent or authorized specialist creates bespoke child agents on the fly with explicit `SKILL.md` instructions, bounded by `max_nesting_depth`, `max_parallel_subagents` and each agent's `max_subagents`.
   - **Peer-to-Peer Loops (`send_message` / user `/swarm`)**: Spawned subagents exchange Handoff Envelopes directly via `send_message` up to `max_review_rounds` before escalating; when the user explicitly invokes `/swarm` on the main session, the coordinator can run the same loop on a Swarm board.
   - **Scripted Pipelines (`workflows/pipeline.py`)**: Deterministic `run_workflow` script using `phase`, `agent`, `parallel`, and `pipeline`.
   - **On Claude Code**: no `run_workflow` or `/swarm`, and subagents cannot spawn or message peers, so the main session (`orchestrator`) runs the phases with `Agent` calls and relays Handoff Envelopes. The same `gate_guard` hook is wired through `.claude/settings.json`.
   - **Lifecycle Hook (`hooks.json` → `scripts/hooks/gate_guard.py`)**: Enabled by default for Antigravity and silent in projects without `.aidlc/`; see the [customization guide](customization-guide.md#4-the-lifecycle-hook-hooksjson).

## Harness Adaptation

The agents and skills use canonical tool names (Antigravity's native names). Two harnesses are supported:

| Harness | How | What changes |
| :--- | :--- | :--- |
| Google Antigravity | Plugin install (`scripts/install.py antigravity`) | Nothing: native tools, `run_workflow`, `/swarm`, `gate-guard` hook (enabled by default) |
| Claude Code, inside this repo | [CLAUDE.md](../CLAUDE.md), generated `.claude/agents/`, `.claude/settings.json` | The main session is `orchestrator` and spawns every role with the `Agent` tool; human gates use `AskUserQuestion`; the TTY `signoff` is run by the user in their own terminal; no `run_workflow` or `/swarm`; the `gate_guard` hook runs on `SessionStart` and `PreToolUse` (there is no `PreInvocation`, so the orchestrator enforces context rotation itself) |
| Claude Code, other projects | `scripts/install.py claude-code` | Copies `skills/`, writes `agents/*.md` with tool names and model tiers translated to Claude Code, and writes `rules/aidlc.md` (`rules/AGENTS.md` + `rules/gates.md`) under `.claude/`; hooks with `--with-hooks`; per-project tuning with `--project`; `CLAUDE.md` and `scripts/state.py` are not copied |

The flow itself (gates, roles, skill procedures, `state.py` enforcement) is the same in every harness.

## Adaptive Depth & Governance Gate Matrix

| Dimension | `strict` | `balanced` (Default) | `autonomous` |
| :--- | :--- | :--- | :--- |
| Fast-track skip Inception | No | Yes (<= 2 files, low risk) | Yes |
| `inception -> construction` | `human` | `human` | `auto` |
| `construction -> operation` | `human` | `verifier` (`verifier` or `human`) | `verifier` (`verifier` or `human`) |
| `operation -> completed` | `human` | `human` | `auto` (blocks only on failures) |

A `human` gate also needs an interactive sign-off (`state.py signoff`, read from `/dev/tty`) while `governance.approvals.require_signoff` is on (the default).

## Workspace `.aidlc/` Layout (Per Target Project)

When running AI-DLC on any repository, `scripts/state.py init` creates the workspace and `state.py` owns `state.json`, the audit trail, sign-offs, handoffs, rollbacks and the traceability matrix. The phase documents are written by the agents; `intake/` is written only by `outcome-intake`, never by `state.py`:

```text
<target-project>/.aidlc/
├── state.json                         # Current phase, mode, depth, gate statuses, units, handoff summary
├── profile.json                       # Per-project volume level and change history (`state.py volume`)
├── tuning.json                        # Optional per-project tuning overrides (`tune.py ... --project`)
├── .state.lock                        # Cross-process lock used by state.py
├── audit/
│   └── audit.jsonl                    # Hash-chained append-only audit trail (`state.py audit --verify`)
├── approvals/
│   └── S001-inception_to_construction.json   # Interactive sign-off records (state.py signoff)
├── intake/                            # Optional, written only by outcome-intake before any run
│   ├── outcome.md                     # Byte-identical copy of the authoritative outcome (OC-1, OC-2, ...)
│   ├── intake.json
│   ├── intent.md
│   └── kickoff.md                     # Start prompt per harness + the orchestrator's init command
├── inception/
│   ├── intent.md
│   ├── requirements.md
│   ├── design.md
│   └── units.md
├── construction/
│   ├── verification-report.md
│   └── traceability-matrix.md         # state.py trace --write
├── operation/
│   └── release-checklist.md
├── handoffs/
│   └── H001-developer-to-verifier.{json,md}
└── rollbacks/
    └── R001-construction-to-inception.{json,md}
```

`intake/` is machine-local (absolute paths) and should not be committed. `outcome.py prepare` refuses when `state.json` already exists; `outcome.py verify` reports `INTACT` or `DRIFT` for `outcome.md` and `kickoff.md`.

File-ownership isolation is enforced when calling `state.py register-unit`: overlapping file paths between two non-approved units fail with a non-zero exit unless `--allow-overlap` is explicitly passed.
