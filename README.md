# AI-DLC Agent Skills (`agent-skills`)

An **Antigravity-first plugin** and **portable Agent Skills (`SKILL.md`) suite** implementing the **AI-Driven Development Life Cycle (AI-DLC)**: tunable specialist agents, dynamic subagent spawning, peer-to-peer handoffs, Swarm & `run_workflow` orchestration, adaptive human verification gates, a Claude Code adaptation ([CLAUDE.md](CLAUDE.md)), and cross-tool exporters (Claude Code, Cursor, Codex).

## About This Repository

This repository packages the **AI-DLC** methodology as a reusable plugin. It contains:

| Path | Contents |
| :--- | :--- |
| `agents/` | 7 specialist agents, one per lifecycle role |
| `skills/` | 17 portable `SKILL.md` runbooks, each with behavioral evals in `evals/evals.json` |
| `rules/` | Core operating principles (`AGENTS.md`) and the generated gate policy (`gates.md`) |
| `hooks.json` | Optional `gate-guard` lifecycle hook for Antigravity (disabled by default) |
| `config/` | One JSON config (with schema and factory defaults) driving agent models, skills and gate strictness |
| `scripts/` | Stdlib-only Python CLIs to install, tune, validate, run evals, and track workflow state |
| `workflows/pipeline.py` | Scripted pipeline for Antigravity's `run_workflow` tool |
| `CLAUDE.md` | How Claude Code runs the same flow inside this repository |
| `tests/`, `docs/` | Unit tests; architecture and customization guides |

## Lifecycle Overview

```mermaid
flowchart LR
    Intake["0. Outcome intake (optional)\noutcome-intake skill, then stop"] -. "human pastes start prompt" .-> Triage
    Triage["1. Adaptive Triage\n(fast-track | standard | deep)"] --> Inception["2. Inception\nresearcher + architect"]
    Triage -. "fast-track (balanced / autonomous)" .-> Construction
    Inception --> Gate1{"Gate: Inception -> Construction\n(human in strict/balanced)"}
    Gate1 --> Construction["3. Construction\ndeveloper + dynamic subagents\n(subagents / run_workflow / user /swarm)"]
    Construction --> PeerLoop["Peer Verification Loop\nverifier <-> security"]
    PeerLoop -- "CHANGES_REQUESTED" --> Construction
    PeerLoop -- "APPROVED" --> Gate2{"Gate: Construction -> Operation\n(verifier or human)"}
    Gate2 --> Operation["4. Operation\noperator (docs, release, PR)"]
    Operation --> Gate3{"Gate: Release Sign-Off\n(human in strict/balanced)"}
```

Step 0 is optional and happens **before** a run exists; from Triage on, the lifecycle is the same whichever way you start (see [Start an AI-DLC workflow](#2-start-an-ai-dlc-workflow)).

## Quickstart

Clone the repository first:

```bash
git clone https://github.com/MehaiIulian/agent-skills.git
cd agent-skills
```

### 1. Install

Every target of [scripts/install.py](scripts/install.py) accepts `--dry-run` (print what would happen), `--uninstall` (remove what it installed), `--method copy|symlink` (default `copy`), and `--target-dir <dir>` (explicit destination, not combinable with `all`). Run it from the repository root.

#### Google Antigravity

Install into your global Antigravity plugins directory (`~/.gemini/config/plugins/agent-skills`) or project scope (`<project>/.agents/plugins/agent-skills`):

```bash
# User-wide plugin install (copy or symlink)
python3 scripts/install.py antigravity --scope user --method symlink

# Or project-local plugin install
python3 scripts/install.py antigravity --scope project --project /path/to/your/repo
```

#### Claude Code

**Inside this repository** nothing needs installing: Claude Code loads [CLAUDE.md](CLAUDE.md), which maps the Antigravity flow onto Claude Code without changing it:

- The **main session acts as `orchestrator`**; every other role is spawned as a subagent with the `Agent` tool (subagents cannot spawn subagents, so the main session spawns them all).
- **Human gates** are asked with `AskUserQuestion`.
- **Interactive sign-off** (`state.py signoff`) needs a real TTY: Claude prints the command and **you run it in your own terminal**; only then does it advance the gate with `--approved-by human`.
- `run_workflow`, `/swarm` and the `gate-guard` hook are not available; the orchestrator runs the phases with `Agent` calls and enforces the hook's rules itself.

**For another project**, export the skills, the agents (tool names translated to Claude Code) and the rules (`rules/AGENTS.md` + `rules/gates.md` as `rules/aidlc.md`):

```bash
# User scope: ~/.claude/{skills,agents,rules}
python3 scripts/install.py claude-code --scope user

# Project scope: <project>/.claude/{skills,agents,rules}
python3 scripts/install.py claude-code --scope project --project /path/to/your/repo
```

`CLAUDE.md` and `scripts/state.py` are not copied: keep this clone and run `scripts/state.py` from it with `--project <dir>`.

#### Cursor, Codex and other platforms

```bash
# Cursor (project skills, .mdc rules, and agent guides)
python3 scripts/install.py cursor --project /path/to/your/repo

# Codex (skills and managed AGENTS.md block)
python3 scripts/install.py codex --scope user
```

For any other AI coding platform (e.g., Windsurf, GitHub Copilot, Cline, Roo Code, OpenCode, or custom agents), set it up manually. The skills follow the portable `agentskills.io` (`SKILL.md`) specification and the rules/agents are plain Markdown:

1. **Skills**: Copy or symlink the directories under `skills/` (each containing a `SKILL.md`) into your platform's skills directory (for example `.agents/skills/` or your tool's configured skills path).
2. **Rules & Gates**: Include `rules/AGENTS.md` and `rules/gates.md` in your platform's global or project-level instructions file (e.g., `AGENTS.md`, `.github/copilot-instructions.md`, or system rules).
3. **Specialist Agents (Optional)**: Import or reference the role prompts in `agents/*.md` if your platform supports custom agents or subagents.
4. **State & Tuning CLIs**: The scripts in `scripts/` (`state.py`, `tune.py`, `validate.py`, `evals.py`) need only Python 3 (stdlib; CI uses 3.12) and work independently of the AI platform.

> [!NOTE]
> **Compatibility:** The flow is built and tested for **Google Antigravity**. **Claude Code** runs it through [CLAUDE.md](CLAUDE.md). The Cursor and Codex exporters and the manual setup are provided for portability and may need platform-specific adjustments; the [outcome-intake](skills/outcome-intake/SKILL.md) skill is copied there too but is supported only in Claude Code and Antigravity.

### 2. Start an AI-DLC workflow

There are **two ways to start**. Both end in the same lifecycle; the outcome path only adds a written, linted outcome in front of it.

| | A. Without an outcome | B. With a strict outcome |
| :--- | :--- | :--- |
| Use when | You can state the task in a chat message | You want the expected result pinned down and checked first |
| You do | Give the task to the orchestrator | Write an outcome file, run the outcome intake, paste the start prompt |
| Who runs `state.py init` | The orchestrator | The orchestrator, with the `init` command from `kickoff.md` |
| Harnesses | All | Claude Code and Google Antigravity |

**Starting the orchestrator**: in Claude Code, talk to the **main** session (it is the orchestrator). In Antigravity, **select the `orchestrator` agent first**: four agents declare `mainAgent: true`, so the default main agent may not be the orchestrator.

#### A. Without an outcome

Give the orchestrator the task in chat. It triages the task (`fast-track`, `standard` or `deep`), initializes `.aidlc/` with `scripts/state.py`, and drives the phases following the [workflow](skills/workflow/SKILL.md) skill.

#### B. With a strict outcome

Ask the agent to follow the [outcome-intake](skills/outcome-intake/SKILL.md) skill, or run its CLI yourself:

```bash
# 1. Scaffold the outcome file from the template, then fill in all 7 sections
#    (rules + examples: skills/outcome-intake/references/outcome-authoring.md)
python3 skills/outcome-intake/scripts/outcome.py new --out /path/to/outcome.md --title "Password reset by email"

# 2. Lint it until it prints READY (exit 0); NOT_READY lists each error with its line
python3 skills/outcome-intake/scripts/outcome.py check /path/to/outcome.md

# 3. Write the intake: <project>/.aidlc/intake/{outcome.md,intake.json,intent.md,kickoff.md}
python3 skills/outcome-intake/scripts/outcome.py prepare /path/to/outcome.md --project /path/to/project --harness both
```

1. The intake **stops** after `prepare` and its report: it never runs `scripts/state.py` and never starts the orchestrator. `prepare` refuses a `NOT_READY` outcome and a project that already has a run (`.aidlc/state.json`).
2. **You** start the orchestrator (see above) by pasting the start prompt for your harness from `<project>/.aidlc/intake/kickoff.md` (section 1).
3. The orchestrator first runs the scope-drift check and continues only on `INTACT` (`DRIFT` or an error stops it):
   ```bash
   python3 skills/outcome-intake/scripts/outcome.py verify --project /path/to/project
   ```
4. It then runs the `init` command from `kickoff.md` and treats `.aidlc/intake/outcome.md` as the authoritative outcome: every `BR-*`/`FR-*`/`NFR-*` cites at least one `OC-n` (the numbered Success Criteria).

`.aidlc/intake/` holds absolute, machine-local paths (`kickoff.md`, `intake.json`): do not commit it. The paths above are for running from this repo; for installed copies see [harness-adapters.md](skills/outcome-intake/references/harness-adapters.md).

#### State CLI (`scripts/state.py`)

The orchestrator runs these for you; you can also run them yourself against any project directory:

```bash
python3 scripts/state.py init --project /path/to/project --title "Add OAuth device flow" --intent "Support CLI device login"
python3 scripts/state.py triage --project /path/to/project --depth standard --rationale "Touches auth flow and token storage"
python3 scripts/state.py status --project /path/to/project

# Human gate: interactive sign-off (reads /dev/tty with a random challenge code), then advance
python3 scripts/state.py signoff --project /path/to/project --gate inception_to_construction
python3 scripts/state.py advance --project /path/to/project --to construction --approved-by human

# Requirements-to-tests traceability and the hash-chained audit trail
python3 scripts/state.py trace --project /path/to/project --write --strict
python3 scripts/state.py audit --project /path/to/project --verify
```

With `governance.approvals.require_signoff` on (the default), `advance` refuses a `human` gate until a valid `signoff` exists. Other subcommands (`register-unit`, `update-unit`, `record-handoff`, `rollback`, `ack-rollback`) are listed by `python3 scripts/state.py --help`.

To execute the scripted pipeline via Antigravity's `run_workflow` tool, pass [workflows/pipeline.py](workflows/pipeline.py) with `{"intent": "...", "depth": "standard"}` (other optional args are documented at the top of the file).

### 3. Validate & run skill evals

Every skill ships trigger and output behavioral eval cases in `skills/<name>/evals/evals.json`. CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the first four commands below:

```bash
python3 scripts/validate.py                    # plugin, skills, evals, agents, rules, hooks, config, scripts
python3 scripts/evals.py validate              # eval file schemas
python3 scripts/tune.py apply --check          # config/config.json in sync with agents/*.md and rules/gates.md
python3 -m unittest discover -s tests -v       # unit tests

python3 scripts/evals.py list
python3 scripts/evals.py run --mode dry-run    # or --mode lexical; --skill / --kind / --case to filter
python3 scripts/evals.py run --runner-cmd "<your-agent-runner-cmd>" --judge-cmd "<optional-judge-cmd>"
```

---

## Specialist Agent Roster (`agents/`)

Every specialist is defined in `agents/<name>.md` and controlled from [config/config.json](config/config.json) (model tiers are Antigravity's; see [CLAUDE.md](CLAUDE.md) for the Claude Code mapping):

| Agent | Phase | Default Model | Roles | Default Bound Skills |
| :--- | :--- | :--- | :--- | :--- |
| [orchestrator](agents/orchestrator.md) | All | `inherit` | `main` + `sub` | `workflow`, `subagent-orchestration`, `agent-tuning`, `task-decomposition`, `git-pr-workflow` |
| [researcher](agents/researcher.md) | Inception | `flash` | `sub` (read-only) | `requirements-discovery` |
| [architect](agents/architect.md) | Inception | `pro` | `main` + `sub` | `requirements-discovery`, `architecture-ddd`, `task-decomposition`, `subagent-orchestration` |
| [developer](agents/developer.md) | Construction | `inherit` | `main` + `sub` | `tdd-implementation`, `systematic-debugging`, `refactoring`, `git-pr-workflow`, `subagent-orchestration` |
| [verifier](agents/verifier.md) | Construction | `inherit` | `sub` (read + test) | `code-review`, `systematic-debugging` |
| [security](agents/security.md) | All | `pro` | `sub` (read + audit) | `security-audit`, `code-review` |
| [operator](agents/operator.md) | Operation | `inherit` | `main` + `sub` | `release-operations`, `technical-documentation`, `git-pr-workflow`, `incident-postmortem` |

`outcome-intake` and `skill-authoring` are bound to no agent: they are invoked on request.

### Agents in Short

- **orchestrator** – Entry point. Triages the task, picks the depth, drives the phases and delegates to the others.
- **researcher** – Read-only explorer. Gathers context and produces a structured discovery brief.
- **architect** – Turns requirements into a design: bounded contexts, contracts, ADRs and units of work.
- **developer** – Implements units with TDD, debugging and refactoring; can spawn subagents for parallel work.
- **verifier** – Reviews and tests the code, returning `APPROVED` or `CHANGES_REQUESTED`.
- **security** – Read-only security auditor (threat modeling, OWASP, supply chain), in any phase.
- **operator** – Handles docs, release checks, PRs and incident postmortems.

---

## 17-Skill Catalog (`skills/`)

### Orchestration & Meta Skills
| Skill | Purpose |
| :--- | :--- |
| [workflow](skills/workflow/SKILL.md) | End-to-end AI-DLC lifecycle driver (`Triage -> Inception -> Construction -> Operation`) + templates & gate matrix |
| [subagent-orchestration](skills/subagent-orchestration/SKILL.md) | Spawn pre-defined or dynamic subagents (`define_subagent`), pass `SKILL.md` paths, peer `send_message` handoffs, Swarm & `run_workflow` |
| [agent-tuning](skills/agent-tuning/SKILL.md) | Manually tune governance modes, orchestration limits, agent models/tools/skills, and custom instructions |
| [skill-authoring](skills/skill-authoring/SKILL.md) | Author and validate portable Antigravity + `agentskills.io` `SKILL.md` skills |

### Inception Skills
| Skill | Purpose |
| :--- | :--- |
| [outcome-intake](skills/outcome-intake/SKILL.md) | Before any run: author and lint a strict outcome file (`READY` / `NOT READY`), write `.aidlc/intake/` kickoff files with a start prompt per harness, then stop (Claude Code + Antigravity only) |
| [requirements-discovery](skills/requirements-discovery/SKILL.md) | Problem framing, clarifying questions, NFRs, non-goals, and Given/When/Then acceptance criteria |
| [architecture-ddd](skills/architecture-ddd/SKILL.md) | Bounded contexts, ubiquitous language, C4 diagrams, interface contracts, failure modes, and ADRs |
| [task-decomposition](skills/task-decomposition/SKILL.md) | Split designs into disjoint-file Units of Work verified against collisions via `state.py register-unit` |

### Construction & Verification Skills
| Skill | Purpose |
| :--- | :--- |
| [tdd-implementation](skills/tdd-implementation/SKILL.md) | Strict Red -> Green -> Refactor implementation tied to unit acceptance criteria |
| [systematic-debugging](skills/systematic-debugging/SKILL.md) | Reproduce -> Isolate -> Hypothesize -> Regression Test -> Fix & Verify with 2-attempt anti-thrashing guardrail |
| [refactoring](skills/refactoring/SKILL.md) | Behavior-preserving structural refactoring backed by characterization tests |
| [code-review](skills/code-review/SKILL.md) | Adversarial evidence-based review (`CRITICAL`/`HIGH`/`MEDIUM`/`LOW`) returning `APPROVED` or `CHANGES_REQUESTED` |
| [security-audit](skills/security-audit/SKILL.md) | STRIDE-lite threat modeling and OWASP/supply-chain audit (deep Inception design review or Construction security gate) |

### Operation & Collaboration Skills
| Skill | Purpose |
| :--- | :--- |
| [git-pr-workflow](skills/git-pr-workflow/SKILL.md) | Safe branching, conventional commits, secret/diff self-audits, and evidence-backed PR summaries |
| [technical-documentation](skills/technical-documentation/SKILL.md) | Keep READMEs, API docs, architecture diagrams, and runbooks truthful to verified code & commands |
| [release-operations](skills/release-operations/SKILL.md) | Pre-release gate verification, migration/rollback safety, observability checks, and release checklists |
| [incident-postmortem](skills/incident-postmortem/SKILL.md) | Mitigation-first incident triage, timeline reconstruction, blameless analysis, and Inception follow-ups |

In Claude Code, the built-in `/code-review`, `/security-review` and `/simplify` commands are not these skills; [CLAUDE.md](CLAUDE.md) keeps the repository runbooks as the gate verdict.

---

## Manual Tuning (`scripts/tune.py`)

Adjust gate strictness, subagent caps, models, bound skills, tools, or custom instructions from one CLI. Changes are written to [config/config.json](config/config.json) and synced to `agents/*.md` and [rules/gates.md](rules/gates.md) (both generated: do not hand-edit them):

```bash
# Inspect active governance mode, orchestration caps, and all agents
python3 scripts/tune.py show

# Switch verification gate mode (strict | balanced | autonomous)
python3 scripts/tune.py set-mode strict

# Tune orchestration limits for dynamic subagents
python3 scripts/tune.py set-orchestration --max-depth 2 --max-parallel 3 --default-model flash

# Tune an individual agent (model, skills, instructions, tools)
python3 scripts/tune.py tune-agent developer \
  --model pro \
  --add-skill security-audit \
  --instruction "Always run typechecks alongside unit tests."

# Create a new persistent specialist agent
python3 scripts/tune.py create-agent perf-auditor \
  --description "Profiles latency and memory regressions." \
  --phase construction --model pro --skills code-review,systematic-debugging

# Verify config and markdown files have zero drift, or reset to defaults
python3 scripts/tune.py apply --check
python3 scripts/tune.py reset                       # also deletes agents/<name>.md of create-agent agents
python3 scripts/tune.py reset --keep-custom-agents  # same reset, but custom agents stay registered
```

More recipes (disabling an agent, the optional hook, adding and binding skills) are in [docs/customization-guide.md](docs/customization-guide.md).

---

## Dynamic Subagents & Peer-to-Peer Prompting

1. **Pre-Defined & Dynamic Creation**: Agents with `can_spawn_subagents: true` (`orchestrator`, `architect`, `developer`) can both invoke pre-defined specialists (`invoke_subagent`) and create new task-specific subagents automatically (`define_subagent`), assigning explicit `skills/<name>/SKILL.md` runbooks and least-privilege tool grants within `max_nesting_depth` and `max_parallel_subagents`. In Claude Code only the main session spawns subagents (see [CLAUDE.md](CLAUDE.md)).
2. **Inter-Agent Handoff Envelope**: Peer prompts via `send_message` follow [handoff-protocol.md](skills/subagent-orchestration/references/handoff-protocol.md) (`READY` -> `NEEDS_REVIEW` -> `CHANGES_REQUESTED` <-> `APPROVED` / `BLOCKED`) and are persistently logged to `.aidlc/handoffs/` via `scripts/state.py record-handoff`.
3. **Parallel Isolation**: Concurrent authors run in `workspace: "share"` with disjoint file ownership enforced at registration time (`state.py register-unit`), while `verifier` and `security` run read/test checks in an `inherit` workspace.
4. **User-Invoked Swarm (`/swarm`)**: Shared Swarm boards are available when the user explicitly invokes `/swarm` on the main Antigravity session. Spawned plugin subagents (including `orchestrator`) do not receive the `swarm` tool and instead coordinate Construction via `invoke_subagent`, `define_subagent`, `send_message`, and `run_workflow`.

---

See [docs/architecture.md](docs/architecture.md) and [docs/customization-guide.md](docs/customization-guide.md) for deeper design and tuning guides.
