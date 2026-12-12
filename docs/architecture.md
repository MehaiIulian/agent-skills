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
2. **Layer 2 — Tunable Agent Personas (`agents/*.md` + `config/config.json`)**: Each of the 7 specialists defines native Antigravity tool allowlists, model tier, `mainAgent`/`subagent` visibility, bound `skills/`, and a managed tuning block (`<!-- AIDLC:TUNING:START/END -->`). Hand-written instructions outside the markers are preserved across every `scripts/tune.py apply` sync.
3. **Layer 3 — Hybrid Orchestration & State (`scripts/state.py`, `workflows/`, `rules/`)**:
   - **Direct Delegation (`invoke_subagent`)**: Parent invokes tuned specialists for scoped steps.
   - **Dynamic Subagent Spawning (`define_subagent`)**: Parent or authorized specialist creates bespoke child agents on the fly with explicit `SKILL.md` instructions, bounded by `max_nesting_depth`, `max_parallel_subagents` and each agent's `max_subagents`.
   - **Peer-to-Peer Loops (`send_message` / user `/swarm`)**: Spawned subagents exchange Handoff Envelopes directly via `send_message` up to `max_review_rounds` before escalating; when the user explicitly invokes `/swarm` on the main session, the coordinator can run the same loop on a Swarm board.
   - **Scripted Pipelines (`workflows/pipeline.py`)**: Deterministic `run_workflow` script using `phase`, `agent`, `parallel`, and `pipeline`.
   - **Optional Hook (`hooks.json` → `scripts/hooks/gate_guard.py`)**: Disabled by default; see the [customization guide](customization-guide.md#2-enabling-the-optional-lifecycle-hook-hooksjson).

## Harness Adaptation

The agents and skills are written against Google Antigravity's tools. Other harnesses reach them in two ways:

| Harness | How | What changes |
| :--- | :--- | :--- |
| Google Antigravity | Plugin install (`scripts/install.py antigravity`) | Nothing: native tools, `run_workflow`, `/swarm`, optional `gate-guard` hook |
| Claude Code, inside this repo | [CLAUDE.md](../CLAUDE.md) | The main session is `orchestrator` and spawns every role with the `Agent` tool; human gates use `AskUserQuestion`; the TTY `signoff` is run by the user in their own terminal; no `run_workflow`, `/swarm` or hook (their rules are enforced by the orchestrator) |
| Claude Code, other projects | `scripts/install.py claude-code` | Copies `skills/`, writes `agents/*.md` with tool names translated to Claude Code, and writes `rules/aidlc.md` (`rules/AGENTS.md` + `rules/gates.md`) under `.claude/`; `CLAUDE.md` and `scripts/state.py` are not copied |
| Cursor, Codex | `scripts/install.py cursor` / `codex` | Skills plus rules as `.mdc` files (Cursor) or a managed `AGENTS.md` block (Codex); provided for portability, not tested |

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
├── .state.lock                        # Cross-process lock used by state.py
├── audit/
│   └── audit.jsonl                    # Hash-chained audit trail (state.py audit --verify)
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
