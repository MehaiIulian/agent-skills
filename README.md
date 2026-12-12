# AI-DLC Agent Skills (`agent-skills`)

An **Antigravity-first plugin** and **portable Agent Skills (`SKILL.md`) suite** implementing the **AI-Driven Development Life Cycle (AI-DLC)** — complete with tunable specialist agents, automatic dynamic subagent spawning, peer-to-peer handoffs, Swarm & `run_workflow` orchestration, adaptive human verification gates, and cross-tool exporters (Claude Code, Cursor, Codex).

## About This Repository

This repository packages the **AI-DLC** methodology as a reusable plugin. It contains:

- `agents/` – 7 specialist agents, one per role in the lifecycle.
- `skills/` – 17 portable `SKILL.md` runbooks the agents are bound to.
- `rules/` and `hooks.json` – verification gates and a guard hook enforcing them.
- `config/` – a single JSON config (with schema) that drives agent models, skills and gate strictness.
- `scripts/` – CLIs to install, tune, validate, and track workflow state.
- `workflows/pipeline.py` – scripted pipeline for `run_workflow`.
- `tests/` and `docs/` – unit tests plus architecture and customization guides.

## Hybrid AI-DLC Lifecycle

```mermaid
flowchart LR
    Triage["1. Adaptive Triage\n(fast-track | standard | deep)"] --> Inception["2. Inception\nresearcher + architect"]
    Triage -. "fast-track (balanced/auto)" .-> Construction
    Inception --> Gate1{"Gate: Inception -> Construction\n(human in strict/balanced)"}
    Gate1 --> Construction["3. Construction\ndeveloper + dynamic subagents\n(subagents / run_workflow / user /swarm)"]
    Construction --> PeerLoop["Peer Verification Loop\nverifier <-> security"]
    PeerLoop -- "CHANGES_REQUESTED" --> Construction
    PeerLoop -- "APPROVED" --> Gate2{"Gate: Construction -> Operation\n(verifier or human)"}
    Gate2 --> Operation["4. Operation\noperator (docs, release, PR)"]
    Operation --> Gate3{"Gate: Release Sign-Off\n(human in strict/balanced)"}
```

## Quickstart

Clone the repository first:

```bash
git clone https://github.com/MehaiIulian/agent-skills.git
cd agent-skills
```

### 1. General Installation (Other AI Platforms)

#### Built-in Exporters (`scripts/install.py`)

For supported coding agents, use the cross-tool installer to export skills, rules, and agent definitions:

```bash
# Claude Code (skills, translated agents, and rules)
python3 scripts/install.py claude-code --scope user

# Cursor (project skills, .mdc rules, and agent guides)
python3 scripts/install.py cursor --project /path/to/your/repo

# Codex (skills and managed AGENTS.md block)
python3 scripts/install.py codex --scope user
```

#### Manual Setup (Any Other AI Platform)

Because the skills follow the portable `agentskills.io` (`SKILL.md`) specification and the rules/agents are plain Markdown, you can use this repository with any AI coding platform (e.g., Windsurf, GitHub Copilot, Cline, Roo Code, OpenCode, or custom agents):

1. **Skills**: Copy or symlink the directories under `skills/` (each containing a `SKILL.md`) into your platform's skills directory (for example `.agents/skills/` or your tool's configured skills path).
2. **Rules & Gates**: Include `rules/AGENTS.md` and `rules/gates.md` in your platform's global or project-level instructions file (e.g., `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, or system rules).
3. **Specialist Agents (Optional)**: Import or reference the role prompts in `agents/*.md` if your platform supports custom agents or subagents.
4. **State & Tuning CLIs**: The helper scripts in `scripts/` (`state.py`, `tune.py`, `validate.py`, `evals.py`) only require Python 3 and work independently of the AI platform.

> [!NOTE]
> **Compatibility Notice:** This repository has been tested **only in Google Antigravity**. The built-in exporters and manual setup instructions for other AI platforms are provided for portability and may require minor platform-specific adjustments.

### 2. Install into Google Antigravity

Install into your global Antigravity plugins directory (`~/.gemini/config/plugins/agent-skills`) or project scope (`.agents/plugins/agent-skills`):

```bash
# User-wide plugin install (copy or symlink)
python3 scripts/install.py antigravity --scope user --method symlink

# Or project-local plugin install
python3 scripts/install.py antigravity --scope project --project /path/to/your/repo
```

### 3. Start an AI-DLC Workflow in a Project

There are **two ways to start**, and the lifecycle after the start is the same for both. The outcome path is optional and additive: it changes nothing in the existing flow.

**(a) Without an outcome (as before).** Give `orchestrator` the task in chat (or ask for `/workflow`). It triages and initializes the run itself.

**(b) With a strict outcome.** Write down the result you want first, then hand it over with the [outcome-intake](skills/outcome-intake/SKILL.md) skill (supported harnesses: Claude Code and Google Antigravity):

```bash
# 1. Scaffold the outcome file from the template, fill in all 7 sections
#    (rules + examples: skills/outcome-intake/references/outcome-authoring.md)
python3 skills/outcome-intake/scripts/outcome.py new --out /path/to/outcome.md --title "Password reset by email"

# 2. Lint it until it prints READY (exit 0); NOT_READY lists each error with its line
python3 skills/outcome-intake/scripts/outcome.py check /path/to/outcome.md

# 3. Write the intake: <project>/.aidlc/intake/{outcome.md,intake.json,intent.md,kickoff.md}
python3 skills/outcome-intake/scripts/outcome.py prepare /path/to/outcome.md --project /path/to/project --harness both
```

- The skill **stops** after `prepare` and the report: it never runs `scripts/state.py` and never starts the orchestrator. `prepare` refuses a `NOT_READY` outcome and a project that already has a run (`.aidlc/state.json`).
- **You** start the orchestrator by pasting the start prompt from `.aidlc/intake/kickoff.md` (section 1). Claude Code: paste it into the **main** session, which acts as orchestrator. Antigravity: **select the `orchestrator` agent first**, then paste it.
- The orchestrator first runs the scope-drift check (`INTACT` or `DRIFT`), then initializes the run with the `init` command from `kickoff.md` and treats `.aidlc/intake/outcome.md` as the authoritative outcome: every `BR-*`/`FR-*`/`NFR-*` cites at least one `OC-n` (the numbered Success Criteria).

```bash
python3 skills/outcome-intake/scripts/outcome.py verify --project /path/to/project
```

- `.aidlc/intake/` holds absolute, machine-local paths (`kickoff.md`, `intake.json`): do not commit it.
- The paths above are for running from this repo. For installed copies (`.claude/skills/...`, Antigravity plugin dir) see [harness-adapters.md](skills/outcome-intake/references/harness-adapters.md).

Without an outcome, initialize state tracking in a target project directly (or ask `orchestrator` / `/workflow` in chat):

```bash
python3 scripts/state.py init --project /path/to/project --title "Add OAuth device flow" --intent "Support CLI device login"
python3 scripts/state.py triage --project /path/to/project --depth standard --rationale "Touches auth flow and token storage"
python3 scripts/state.py status --project /path/to/project

# Interactive human sign-off (reads directly from /dev/tty with a random challenge code)
python3 scripts/state.py signoff --project /path/to/project --gate inception_to_construction
python3 scripts/state.py advance --project /path/to/project --to construction --approved-by human

# Verify requirements-to-tests traceability and hash-chained audit trail
python3 scripts/state.py trace --project /path/to/project --write --strict
python3 scripts/state.py audit --project /path/to/project --verify
```

### 4. Validate & Run Skill Behavioral Evals

Every skill under `skills/<name>/` ships with trigger and output behavioral eval cases in `skills/<name>/evals/evals.json`:

```bash
python3 scripts/evals.py validate
python3 scripts/evals.py list
python3 scripts/evals.py run --mode dry-run
python3 scripts/evals.py run --runner-cmd "<your-agent-runner-cmd>" --judge-cmd "<optional-judge-cmd>"
```

To execute the scripted pipeline via Antigravity's `run_workflow` tool, pass [workflows/pipeline.py](workflows/pipeline.py) with `{"intent": "...", "depth": "standard"}`.

---

## Specialist Agent Roster (`agents/`)

Every specialist is defined in `agents/<name>.md` and controlled from [config/config.json](config/config.json):

| Agent | Phase | Default Model | Roles | Default Bound Skills |
| :--- | :--- | :--- | :--- | :--- |
| [orchestrator](agents/orchestrator.md) | All | `inherit` | `main` + `sub` | `workflow`, `subagent-orchestration`, `agent-tuning`, `task-decomposition`, `git-pr-workflow` |
| [researcher](agents/researcher.md) | Inception | `flash` | `sub` (read-only) | `requirements-discovery` |
| [architect](agents/architect.md) | Inception | `pro` | `main` + `sub` | `requirements-discovery`, `architecture-ddd`, `task-decomposition`, `subagent-orchestration` |
| [developer](agents/developer.md) | Construction | `inherit` | `main` + `sub` | `tdd-implementation`, `systematic-debugging`, `refactoring`, `git-pr-workflow`, `subagent-orchestration` |
| [verifier](agents/verifier.md) | Construction | `inherit` | `sub` (read + test) | `code-review`, `systematic-debugging` |
| [security](agents/security.md) | Construction | `pro` | `sub` (read + audit) | `security-audit`, `code-review` |
| [operator](agents/operator.md) | Operation | `inherit` | `main` + `sub` | `release-operations`, `technical-documentation`, `git-pr-workflow`, `incident-postmortem` |

### Agents in Short

- **orchestrator** – Entry point. Triages the task, picks the depth, drives the phases and delegates to the others.
- **researcher** – Read-only explorer. Gathers context and produces a structured discovery brief.
- **architect** – Turns requirements into a design: bounded contexts, contracts, ADRs and units of work.
- **developer** – Implements units with TDD, debugging and refactoring; can spawn subagents for parallel work.
- **verifier** – Reviews and tests the code, returning `APPROVED` or `CHANGES_REQUESTED`.
- **security** – Read-only security auditor (threat modeling, OWASP, supply chain).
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
| [outcome-intake](skills/outcome-intake/SKILL.md) | Pre-orchestrator: author and lint a strict outcome file (`READY` / `NOT READY`), write `.aidlc/intake/` kickoff files with a start prompt per harness, then stop (Claude Code + Antigravity) |
| [requirements-discovery](skills/requirements-discovery/SKILL.md) | Problem framing, clarifying questions, NFRs, non-goals, and Given/When/Then acceptance criteria |
| [architecture-ddd](skills/architecture-ddd/SKILL.md) | Bounded contexts, ubiquitous language, invariants, interface contracts, failure modes, and ADRs |
| [task-decomposition](skills/task-decomposition/SKILL.md) | Split designs into disjoint-file Units of Work verified against collisions via `state.py register-unit` |

### Construction & Verification Skills
| Skill | Purpose |
| :--- | :--- |
| [tdd-implementation](skills/tdd-implementation/SKILL.md) | Strict Red -> Green -> Refactor implementation tied to unit acceptance criteria |
| [systematic-debugging](skills/systematic-debugging/SKILL.md) | Reproduce -> Isolate -> Hypothesize -> Regression Test -> Fix & Verify with 2-attempt anti-thrashing guardrail |
| [refactoring](skills/refactoring/SKILL.md) | Behavior-preserving structural refactoring backed by characterization tests |
| [code-review](skills/code-review/SKILL.md) | Adversarial evidence-based review (`CRITICAL`/`HIGH`/`MEDIUM`/`LOW`) returning `APPROVED` or `CHANGES_REQUESTED` |
| [security-audit](skills/security-audit/SKILL.md) | STRIDE-lite threat modeling and OWASP/supply-chain audit |

### Operation & Collaboration Skills
| Skill | Purpose |
| :--- | :--- |
| [git-pr-workflow](skills/git-pr-workflow/SKILL.md) | Safe branching, conventional commits, secret/diff self-audits, and evidence-backed PR summaries |
| [technical-documentation](skills/technical-documentation/SKILL.md) | Keep READMEs, API docs, architecture diagrams, and runbooks truthful to verified code & commands |
| [release-operations](skills/release-operations/SKILL.md) | Pre-release gate verification, migration/rollback safety, observability checks, and release checklists |
| [incident-postmortem](skills/incident-postmortem/SKILL.md) | Mitigation-first incident triage, timeline reconstruction, blameless analysis, and Inception follow-ups |

---

## Manual Tuning (`scripts/tune.py`)

Adjust gate strictness, subagent caps, models, bound skills, tools, or custom instructions from one CLI — changes sync directly to `agents/*.md` and [rules/gates.md](rules/gates.md):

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
python3 scripts/tune.py reset
```

---

## Dynamic Subagents & Peer-to-Peer Prompting

1. **Pre-Defined & Dynamic Creation**: Agents with `can_spawn_subagents: true` (`orchestrator`, `architect`, `developer`) can both invoke pre-defined specialists (`invoke_subagent`) and create new task-specific subagents automatically (`define_subagent`) — assigning explicit `skills/<name>/SKILL.md` runbooks and least-privilege tool grants within `max_nesting_depth` and `max_parallel_subagents`.
2. **Inter-Agent Handoff Envelope**: Peer prompts via `send_message` follow [handoff-protocol.md](skills/subagent-orchestration/references/handoff-protocol.md) (`READY` -> `NEEDS_REVIEW` -> `CHANGES_REQUESTED` <-> `APPROVED` / `BLOCKED`) and are persistently logged to `.aidlc/handoffs/` via `scripts/state.py record-handoff`.
3. **Parallel Isolation**: Concurrent authors run in `workspace: "share"` with disjoint file ownership enforced at registration time (`state.py register-unit`), while `verifier` and `security` run read/test checks on `inherit`.
4. **User-Invoked Swarm (`/swarm`)**: Shared Swarm boards are available when the user explicitly invokes `/swarm` on the main Antigravity session. Spawned plugin subagents (including `orchestrator`) do not receive the `swarm` tool and instead coordinate Construction via `invoke_subagent`, `define_subagent`, `send_message`, and `run_workflow`.

---

## Validation & Tests

```bash
python3 scripts/tune.py apply --check
python3 scripts/validate.py
python3 -m unittest discover -s tests -v
```

See [docs/architecture.md](docs/architecture.md) and [docs/customization-guide.md](docs/customization-guide.md) for deeper design and tuning guides.
