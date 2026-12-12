# AI-DLC Architecture Blueprint

This repository separates **portable domain knowledge (`skills/`)**, **tunable specialist personas (`agents/` + `config/`)**, and **hybrid multi-agent orchestration (`scripts/`, `workflows/`, `rules/`, `hooks.json`)** so skills stay reusable across tools while execution remains controllable.

## Three-Layer Design

```mermaid
flowchart TD
    L3["Layer 3: Hybrid Orchestration & Governance\nrules/gates.md · scripts/state.py · workflows/pipeline.py · hooks.json"]
    L2["Layer 2: Tunable Specialist Agents\nconfig/config.json --(scripts/tune.py)--> agents/*.md"]
    L1["Layer 1: Portable Skill Library (agentskills.io + Antigravity)\nskills/<name>/SKILL.md + references/ + assets/"]
    L3 --> L2 --> L1
```

1. **Layer 1 — Portable Skills (`skills/`)**: Self-contained `SKILL.md` folders placed one level deep under `skills/`. Using progressive disclosure, only `name` and `description` enter startup context; full procedures and `references/`/`assets/` load on demand. One skill runs *before* any orchestrator run: [`outcome-intake`](../skills/outcome-intake/SKILL.md) turns a strict outcome file into kickoff files under `.aidlc/intake/` and stops; it is user-invoked and bound to no agent in `config/config.json`.
2. **Layer 2 — Tunable Agent Personas (`agents/*.md` + `config/config.json`)**: Each specialist defines native Antigravity tool allowlists, model tier, `mainAgent`/`subagent` visibility, bound `skills/`, and a managed tuning block (`<!-- AIDLC:TUNING:START/END -->`). Hand-written instructions outside the markers are preserved across every `scripts/tune.py apply` sync.
3. **Layer 3 — Hybrid Orchestration & State (`scripts/state.py`, `workflows/`, `rules/`)**:
   - **Direct Delegation (`invoke_subagent`)**: Parent invokes tuned specialists for scoped steps.
   - **Dynamic Subagent Spawning (`define_subagent`)**: Parent or authorized specialist creates bespoke child agents on the fly with explicit `SKILL.md` instructions, bounded by `max_nesting_depth` and `max_subagents`.
   - **Peer-to-Peer Loops (`send_message` / user `/swarm`)**: Spawned subagents exchange Handoff Envelopes directly via `send_message` up to `max_review_rounds` before escalating; when the user explicitly invokes `/swarm` on the main session, the coordinator can run the same loop on a Swarm board.
   - **Scripted Pipelines (`workflows/pipeline.py`)**: Deterministic `run_workflow` script using `phase`, `agent`, `parallel`, and `pipeline`.

## Adaptive Depth & Governance Gate Matrix

| Dimension | `strict` | `balanced` (Default) | `autonomous` |
| :--- | :--- | :--- | :--- |
| Fast-track skip Inception | No | Yes (<= 2 files, low risk) | Yes |
| `inception -> construction` | `human` | `human` | `auto` |
| `construction -> operation` | `human` | `verifier` (`verifier` or `human`) | `verifier` (`verifier` or `human`) |
| `operation -> completed` | `human` | `human` | `auto` (blocks only on failures) |

## Workspace `.aidlc/` Layout (Per Target Project)

When running AI-DLC on any repository, `scripts/state.py` manages everything except `intake/`:

```text
<target-project>/.aidlc/
├── state.json                         # Current phase, mode, depth, gate statuses, units, handoff summary
├── intake/                            # Optional, written only by outcome-intake before any run (never by state.py)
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
│   └── verification-report.md
├── operation/
│   └── release-checklist.md
├── handoffs/
│   └── H001-developer-to-verifier.{json,md}
└── rollbacks/
    └── R001-construction-to-inception.{json,md}
```

`intake/` is machine-local (absolute paths) and should not be committed. `outcome.py prepare` refuses when `state.json` already exists; `outcome.py verify` reports `INTACT` or `DRIFT` for `outcome.md` and `kickoff.md`.

File-ownership isolation is enforced when calling `state.py register-unit`: overlapping file paths between two non-approved units fail with a non-zero exit unless `--allow-overlap` is explicitly passed.
