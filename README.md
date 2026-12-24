# AI-DLC Agent Skills (`agent-skills`)

**A ready-made team of AI helpers that builds software the careful way.** Instead of one AI assistant doing everything at once, this plugin gives your coding agent eight specialists (a researcher, an architect, a designer, a developer, a reviewer, a security auditor, an operator and a coordinator) and a clear process they all follow: understand the problem, design it, build it with tests, check it, and only then release it. You stay in charge: with the default settings it stops for your approval at the key moments.

It works with **Claude Code** and **Google Antigravity**, and its skills are plain Markdown files that you can also copy into other AI coding tools. The method behind it is called **AI-DLC (AI-Driven Development Life Cycle)**.

## What Is This, in Plain Words?

AI coding assistants are fast, but left alone they tend to skip steps: they start coding before the problem is clear, forget to test, and mark their own homework as correct. This repository adds the missing structure:

- **A team, not a lone assistant.** Each specialist has one job and only the tools it needs. The reviewer can read code and run checks but is not allowed to edit it; the security auditor can only look.
- **A process that scales with the task.** A one-line bug fix does not need a design document; a payment feature does. The coordinator decides how much ceremony each task gets.
- **Checkpoints you control.** With the default settings the work stops and waits for you after the design (small fixes skip that step) and again before the task is closed, and you sign off by typing a code in a terminal. Autonomous mode (which includes the "light" volume below) and headless mode, which the AI is told to use when it has no local terminal (such as cloud or phone sessions), skip these two stops; unlocking after a rollback still needs your sign-off. In headless mode, review the pull request yourself: the tool does not force one. These checks are guard rails, not a lock: an AI that can edit files and run commands can get around them. For a stronger barrier, protect your main branch on GitHub and do not give the AI permission to merge or to change that protection.
- **A paper trail.** Decisions, handoffs and approvals are written to a `.aidlc/` folder inside your project. The log links each entry to the one before it, so checking it reveals an entry that was edited or removed. It does not protect the other files in that folder, and anyone who can edit these files can also hide a change.
- **Skills it can lean on.** 23 short how-to guides (test-driven development, UI/UX design, frontend implementation, accessibility reviews, code review, debugging, dependency upgrades, security audits, release checks, commit messages and more) that the specialists read before they act.

## Meet the Team

| Who | What they do, in one sentence |
| :--- | :--- |
| **Orchestrator** | The coordinator you talk to. Sizes up the task, picks how careful to be, and hands work to the others. |
| **Researcher** | Reads your codebase and reports what is already there. Never changes anything. |
| **Architect** | Turns your request into a clear design and splits the work into separate pieces. |
| **Designer** | Designs user flows, wireframes, design tokens and responsive UI components, and audits visual polish & accessibility alongside the developer. |
| **Developer** | Writes the code, test first, one piece at a time. |
| **Verifier** | Reviews and tests the result like a skeptical colleague, then says approved or "please fix". |
| **Security** | Looks for vulnerabilities and risky dependencies. Read-only. |
| **Operator** | Handles the last mile: documentation, release checklist, pull request. |

## How a Task Flows

1. **Size it up (Triage).** The orchestrator labels the task *fast-track* (tiny and low-risk), *standard*, or *deep* (risky, touches security or data).
2. **Understand and design (Inception).** The researcher and architect work out what is needed and how to build it (with the designer adding user flows, wireframes, design tokens, and responsive specs for UI/frontend tasks). For standard and deep tasks you review and approve this before any code is written.
3. **Build and check (Construction).** The developer builds each piece with tests (while the designer builds responsive UI/CSS components on separate units); the verifier (plus security for risky changes, and designer for visual/accessibility review on UI work) reviews it. If something is wrong, it goes back for fixes. If it keeps going wrong, everything stops and asks you.
4. **Release (Operation).** The operator prepares docs and the pull request, and you give the final sign-off.

```text
Task -> Size it up -> Design (you approve) -> Build + review -> Release (you approve)
```

A tiny fix skips the design step. A risky change adds security reviews. The detailed diagram is in [Lifecycle Overview](#lifecycle-overview).

## How Much Process Do You Want?

Each project has a **volume dial** from 0 to 4, like a volume knob for process:

| Dial | Name | In everyday terms |
| :--- | :--- | :--- |
| `0` | off | AI-DLC stays out of the way. |
| `1` | light | Small tasks, minimal ceremony; checkpoints pass automatically, but code is still independently reviewed. |
| `2` | balanced | A sensible middle: you approve the design and the release. |
| `3` | strict | You approve at every checkpoint, and the design step is never skipped. |
| `4` | max | Strict, plus a security audit on every change. |

Projects with no setting keep the repository's global default (`balanced`). See [Per-Project Volume](#per-project-volume-statepy-volume) for the details.

## Get Started in Four Steps

1. **Get the code.**
   ```bash
   git clone https://github.com/MehaiIulian/agent-skills.git
   cd agent-skills
   ```
2. **Install it once for your machine** (pick your tool; both can be installed):
   ```bash
   # Claude Code
   python3 scripts/install.py claude-code --scope user --method symlink --with-hooks

   # Antigravity
   python3 scripts/install.py antigravity --scope user --method symlink
   ```
3. **Turn it on in a project** by choosing a volume:
   ```bash
   python3 scripts/state.py volume --project /path/to/your/project 2
   ```
4. **Give the task to the orchestrator** in plain language, for example "add password reset by email". In Claude Code, just talk to the main session. In Antigravity, select the `orchestrator` agent first.

You only need Python 3 (the standard library is enough). Prefer not to install anything yet? Add `--dry-run` to any install command to see what it would do. More options, including a project-only install and a manual setup for other AI tools, are in [Quickstart](#quickstart).

## A Few Words You Will See

| Word | Meaning |
| :--- | :--- |
| **Harness** | The AI coding tool you use (Claude Code or Antigravity). |
| **Agent** | One of the eight specialists. |
| **Skill** | A short how-to guide (`SKILL.md`) an agent reads before doing a kind of work. |
| **Gate** | A checkpoint where the work stops until it is approved. |
| **Handoff** | The short report one specialist passes to the next. |
| **Unit** | One separate piece of work, owned by one author (`developer` or `designer`) so pieces never collide. |
| **`.aidlc/`** | The folder in your project where the run's state, handoffs and audit log live. |

## Where to Go Next

- **Just want to try it?** Follow [Get Started](#get-started-in-four-steps), then read [End-to-End Workflow Guide](#end-to-end-workflow-guide).
- **Want to adjust it?** See [Manual Tuning](#manual-tuning-scriptstunepy) and [Per-Project Tuning](#per-project-tuning-tunepy---project).
- **Want to know how it is built?** See [Core and Harness Adapters](#core-and-harness-adapters) and [docs/architecture.md](docs/architecture.md).
- **Curious about the specialists and skills?** See the [Specialist Agent Roster](#specialist-agent-roster-agents) and the [23-Skill Catalog](#23-skill-catalog-skills).

---

# Technical Reference

Everything below is the detailed reference: exact commands, enforced rules and design notes.

## Technical Highlights

- **Install once, use everywhere**: a user-wide install puts the skills, roles and rules in your home directory, so every project on the machine can use them; the `gate_guard` hook is always on for Antigravity (`"enabled": true` is part of the core hook floor in [harnesses/antigravity/hooks.json](harnesses/antigravity/hooks.json)) and opt-in for Claude Code (`--with-hooks`); it stays silent in projects with no `.aidlc/` (no state, volume profile or project tuning), emits a `SessionStart` system message reporting the run, volume and project tuning (`.aidlc/tuning.json`) plus an unconditional hash-chain integrity check of `.aidlc/audit.jsonl`, shows only a one-line "off" notice (and any tuning line) at volume 0 with no active run, and emits debounced `PreInvocation` context-rotation reminders (per conversation and threshold bucket) only for an active run or a volume of 1 or more ([Workspace-Wide Install](#workspace-wide-install-every-project-on-this-machine)).
- **Turn it up or down per project**: a volume from `0` (off) to `4` (max) sets how much process each project gets ([Per-Project Volume](#per-project-volume-statepy-volume)).
- **Same flow on both harnesses**: canonical tool names are translated for Claude Code (Antigravity uses them natively), and the same guard hook runs in Antigravity and Claude Code once enabled. One shared core holds the flow; each harness is a small adapter under `harnesses/` ([Core and Harness Adapters](#core-and-harness-adapters)).

### Key Strengths

- **Enforced, tamper-evident governance**: Phase transitions and approvals are backed by [scripts/state.py](scripts/state.py), not just prompt conventions. Human gates require an interactive `/dev/tty` random challenge-code `signoff` (or SSH/FIDO signature), with policy (`require_signoff`, `signing`, `ssh_allowed_signers`) read exclusively from [config/config.json](config/config.json) rather than project-writable state. `audit.jsonl` is hash-chained and verified unconditionally at `SessionStart`, `signoff`, `advance`, and `ack-rollback`. Construction commits are protected by disjoint file-ownership registration (`register-unit`), strict requirements-to-tests traceability (`trace --strict`), mandatory post-rollback `verifier` `APPROVED` handoffs on `construction_to_operation` (when `require_verifier_for_code_changes` is enabled), a Rollback Safeguard (`rollback` + `--git-revert` and human `ack-rollback` lock), and the cross-harness [gate_guard](scripts/hooks/gate_guard.py) hook.
- **Core / adapter isolation and safe installs**: One shared core defines the lifecycle and security policy floors while thin harness adapters handle tool and frontmatter differences ([docs/architecture.md](docs/architecture.md)). Read-only roles (`researcher`, `verifier`, `security`) cannot receive write/spawn tools, are restricted to `sandbox`/`off` execution policies, and default to `inheritMcp: false` with `inheritCustomizations: true` in Antigravity. State writes are atomic and `fsync`-backed while preserving file modes, `tune.py` rolls back failed multi-file writes, [scripts/install.py](scripts/install.py) rejects symlink/git-path hazards, golden install parity is verified (`scripts/check_install_parity.py`), and governance-critical paths are protected by [.github/CODEOWNERS](.github/CODEOWNERS).
- **Zero-dependency portability**: Scripts use only the Python 3.12 standard library, and every skill follows the portable `agentskills.io` `SKILL.md` format — ready out of the box in Antigravity and Claude Code or portable to any Markdown-capable coding agent.
- **Adaptive rigor**: Match ceremony to risk using per-task triage (`fast-track`, `standard`, `deep`), governance modes (`strict`, `balanced`, `autonomous`), per-project volume (`0`–`4`), and sparse `.aidlc/tuning.json` overrides.
- **23 skills with 186 behavioral evals**: Full SDLC coverage backed by trigger and output cases in `skills/*/evals/evals.json`, offline lexical trigger scoring (`scripts/evals.py`), and core + harness isolation tests.

## About This Repository

This repository packages the **AI-DLC** methodology as a reusable plugin. It contains:

| Path | Contents |
| :--- | :--- |
| `agents/` | 8 specialist agents, one per lifecycle role |
| `skills/` | 23 portable `SKILL.md` runbooks, each with behavioral evals in `evals/evals.json` |
| `rules/` | Core operating principles (`AGENTS.md`) and the generated gate policy (`gates.md`) |
| `scripts/hooks/gate_guard.py` | The `gate-guard` lifecycle hook (core): always on for Antigravity (`harnesses/antigravity/hooks.json`), wired for Claude Code in `.claude/settings.json` |
| `config/` | One JSON config (with schema and factory defaults) driving agent models, skills, gate strictness and per-project volume levels |
| `scripts/` | Stdlib-only Python CLIs to install, tune (globally or per project), validate, run evals, and track workflow state and volume |
| `workflows/pipeline.py` | Scripted pipeline for Antigravity's `run_workflow` tool |
| `harnesses/claude-code/` | Claude Code adapter: `adapter.py`, overlay (models, tool map, hook wiring), install golden, its own tests and the Claude-Code-specific [CLAUDE.md](harnesses/claude-code/CLAUDE.md) ([README](harnesses/claude-code/README.md)) |
| `harnesses/antigravity/` | Antigravity adapter: `adapter.py`, overlay, the plugin manifest `plugin.json`, the hook wiring `hooks.json`, the generated roles in `agents/`, install golden and its own tests ([README](harnesses/antigravity/README.md)) |
| `CLAUDE.md`, `.claude/settings.json` | Core working rules for Claude Code in this repo (they import `harnesses/claude-code/CLAUDE.md`) and the tracked `gate_guard` hook wiring; `.claude/agents/` (the 8 roles as Claude Code agents) is a gitignored bootstrap output ([Working on This Repository with Claude Code](#working-on-this-repository-with-claude-code)) |
| `assets/` | Plugin logo |
| `tests/`, `docs/` | Unit tests; [architecture](docs/architecture.md) and [customization](docs/customization-guide.md) guides |

## Lifecycle Overview

```mermaid
flowchart LR
    Intake["0. Outcome intake (optional)\noutcome-intake skill, then stop"] -. "human pastes start prompt" .-> Triage
    Triage["1. Adaptive Triage\n(fast-track | standard | deep)"] --> Inception["2. Inception\nresearcher + architect\n(+ designer for UI)"]
    Triage -. "fast-track (balanced / autonomous)\norchestrator may author" .-> Construction
    Inception --> Gate1{"Gate: Inception -> Construction\n(human in strict/balanced)"}
    Gate1 --> Construction["3. Construction\ndeveloper + designer + dynamic subagents\n(subagents / run_workflow / user /swarm)"]
    Construction --> PeerLoop["Peer Verification Loop\nverifier <-> security\n(+ designer visual/a11y)"]
    PeerLoop -- "CHANGES_REQUESTED" --> Construction
    PeerLoop -- "APPROVED" --> Gate2{"Gate: Construction -> Operation\n(verifier or human)"}
    Gate2 --> Operation["4. Operation\noperator (docs, release, PR)"]
    Operation --> Gate3{"Gate: Release Sign-Off\n(human in strict/balanced)"}
```

Step 0 is optional and happens **before** a run exists; from Triage on, the lifecycle is the same whichever way you start (see [Start an AI-DLC workflow](#2-start-an-ai-dlc-workflow)).

## End-to-End Workflow Guide

In normal day-to-day use, the `orchestrator` drives [scripts/state.py](scripts/state.py) and delegates to the specialist agents for you; your role is to set the project's [volume](#per-project-volume-statepy-volume), answer discovery questions, and approve human gates over an interactive `/dev/tty` prompt.

### Step-by-Step Walkthrough

1. **Step 0 — Outcome Intake (Optional)**: When requirements are crisp and you want a formal contract before kicking off a run, author and lint an outcome specification with [outcome-intake](skills/outcome-intake/SKILL.md) (`outcome.py new` -> `check` -> `prepare`). The intake tool stops after generating `.aidlc/intake/kickoff.md` so you can review it and paste the start prompt into the orchestrator.
2. **Step 1 — Initialize & Adaptive Triage**: The orchestrator runs `state.py init` (recording active mode, depth, volume profile, and any `.aidlc/tuning.json` snapshot in `.aidlc/state.json`) followed by `state.py triage` (`--depth fast-track|standard|deep --rationale ...`). `triage` is enforced only during the `triage` phase when no rollback lock is active. Passing `init --force` archives any previous `.aidlc/state.json` and non-empty run directories under `.aidlc/archive/<YYYYMMDDTHHMMSSZ>/` while keeping `profile.json`, `tuning.json`, and `intake/`.
   - **`fast-track`**: Skips deep planning and moves straight to Construction for tiny, low-risk changes (`≤ 2` files, no API/schema/security impact; under default settings `orchestrator` may author, while an independent `verifier` still must approve).
   - **`standard`**: Runs Inception (`researcher` + `architect`), one human gate in `balanced` mode, Construction + verification, and Operation.
   - **`deep`**: Adds `security` threat modeling in Inception and security audits during Construction before Operation.
3. **Step 2 — Inception & Human Gate 1**: `researcher` gathers read-only codebase evidence, and `architect` authors requirements (`BR-*`/`FR-*`/`NFR-*`), bounded contexts/ADRs, and disjoint implementation units. For UI/frontend tasks, `designer` pairs with `architect` to author `.aidlc/inception/ui-spec.md` (user flows, wireframes/prototypes, design tokens, mobile-first breakpoints `320px`–`1440px+`, and component contracts). Before entering Construction in `strict` or `balanced` mode, the human approves Gate 1 via `state.py signoff --gate inception_to_construction` (or `state.py advance --to construction --approved-by human --interactive`), which verifies `/dev/tty` challenge input (and SSH/FIDO signature when enabled) against `config/config.json` and checks `.aidlc/audit.jsonl` hash-chain integrity.
4. **Step 3 — Construction, Verification & Rollback Safeguard**:
   - **Unit isolation**: Each unit is registered via `state.py register-unit` on its own task/unit branch (`<type>/<slug>`, `unit/<id>-<slug>`), rejecting overlapping owned `--files` unless `--allow-overlap` is passed.
   - **TDD & wave execution**: `developer` (or spawned dynamic subagents within `max_parallel_subagents`) follows Red -> Green -> Refactor, while for UI/frontend tasks `designer` implements disjoint UI/CSS/token/component units tightly coupled with `developer`. In Antigravity, [workflows/pipeline.py](workflows/pipeline.py) batches unit waves by `max_parallel_subagents` (and accepts `"run_design": true` to run `designer`).
   - **Peer review & traceability gate**: `verifier` (plus `security` for `deep`/security-sensitive changes) runs adversarial review and tests, recording `record-handoff --from verifier --status APPROVED` (or `CHANGES_REQUESTED`); on UI/frontend tasks, `designer` also runs read-only WCAG 2.2 AA and visual responsive reviews (`ui-visual-a11y-review`) that supplement the mandatory `verifier` `APPROVED` gate. `state.py trace --write --strict` checks that every requirement maps to approved tests. Transitioning `construction_to_operation` requires an active `verifier` `APPROVED` handoff (when `require_verifier_for_code_changes` is true) plus human sign-off in `strict` mode.
   - **Rollback Safeguard**: If verification uncovers a serious regression, `state.py rollback --to inception|construction --reason ... --triggered-by ...` (optionally `--git-revert <ref>`) sets a pending rollback lock that halts further transitions—and stops `workflows/pipeline.py` before Operation—until a human unlocks it with `state.py ack-rollback --approved-by human --decision ... --interactive`.
5. **Step 4 — Operation & Release Sign-Off**: `operator` verifies the release checklist, documentation accuracy, and PR summary, recording a `READY` handoff. In `strict` or `balanced` mode, the human completes Gate 3 (`state.py signoff --gate operation_to_completed` + `state.py advance --to completed --approved-by human`), and `state.py audit --verify` confirms the full hash-chained audit trail is intact.

### Headless VM Mode (No Local `/dev/tty`)

When working inside a headless/cloud VM (such as phone, tablet, or CI sessions without a local `/dev/tty` for interactive `signoff`), pass `--headless` to `state.py init` (or `outcome.py prepare --headless` / `"headless": true` in [workflows/pipeline.py](workflows/pipeline.py)):

```bash
python3 scripts/state.py init --project /path/to/repo --title "Add feature" --intent "..." --headless --depth standard
```

- **Phase gates without TTY**: Enables `autonomous` phase transitions (`auto` after Inception and Operation) so the run does not stall waiting for `/dev/tty`, while keeping your requested depth (`standard` or `deep`) and project volume caps.
- **Full verification intact**: Disjoint unit registration (`register-unit`), independent `verifier` `APPROVED` handoffs on `construction_to_operation`, `trace --strict`, hash-chained `audit.jsonl`, and mandatory Rollback Safeguard locks remain enforced (`human_gate: "github_pr"`).
- **PR as human gate**: The `orchestrator` pushes the feature branch and opens a Pull Request for your review and merge on GitHub — never push or merge directly to `main`.

### Day-to-Day Usage Recipes

| Scenario | Recommended Setup / Command |
| :--- | :--- |
| **Quick low-risk bug fix** | State the task in chat or initialize with `--depth fast-track`: `python3 scripts/state.py init --project /path/to/repo --title "Fix token bug" --intent "..." --depth fast-track` |
| **Headless / cloud VM (no local `/dev/tty`)** | Full depth + `verifier` gate with GitHub PR review as the human gate: `python3 scripts/state.py init --project /path/to/repo --title "Add feature" --intent "..." --headless --depth standard` |
| **Standard feature work** | Install user-wide once, set volume `2` (`balanced`), and give the task to `orchestrator`: `python3 scripts/state.py volume --project /path/to/repo 2` |
| **Frontend / UI feature (responsive + a11y)** | Pair `designer` with `architect` and `developer` (`ui-ux-design`, `frontend-ui-implementation`, `ui-visual-a11y-review`); in Antigravity `run_workflow`, pass `{"intent": "...", "depth": "standard", "run_design": true}` |
| **High-risk or security-critical change** | Set project volume to `3` (`strict`) or `4` (`max` — deep depth + mandatory `security` audit): `python3 scripts/state.py volume --project /path/to/repo 4` |
| **Disable AI-DLC on a scratch repo** | Set volume to `0` (`off`; confirms lowering with `--yes`): `python3 scripts/state.py volume --project /path/to/repo 0 --yes` |
| **Customize one agent for a repo** | Override per project in `.aidlc/tuning.json` without editing global defaults: `python3 scripts/tune.py tune-agent developer --project /path/to/repo --model pro` |
| **Run scripted pipeline (Antigravity)** | Invoke `run_workflow` on [workflows/pipeline.py](workflows/pipeline.py) with `{"intent": "...", "depth": "standard"}` (add `"run_design": true` for UI/frontend work; respects `max_parallel_subagents`, rollback lock, and volume `0`) |
| **Recover from a broken unit / restart fresh** | Roll back cleanly (`--git-revert HEAD`) and acknowledge as human, or archive & restart via `init --force`: `python3 scripts/state.py rollback --project /path/to/repo --to construction --reason "Unit regression" --triggered-by human --git-revert HEAD` then `python3 scripts/state.py ack-rollback --project /path/to/repo --approved-by human --decision "resume construction" --interactive` |

## Quickstart

Clone the repository first:

```bash
git clone https://github.com/MehaiIulian/agent-skills.git
cd agent-skills
```

### 1. Install

Fastest start: install once for every project on this machine with the [Workspace-Wide Install](#workspace-wide-install-every-project-on-this-machine) commands, then set a [volume](#per-project-volume-statepy-volume) in the projects where you want AI-DLC.

Every target of [scripts/install.py](scripts/install.py) accepts `--dry-run` (print what would happen), `--uninstall` (remove what it installed), `--method copy|symlink` (default `copy`), and `--target-dir <dir>` (explicit destination, not combinable with `all`). Run it from the repository root.

Use the installer to export skills, rules, and agent definitions to Antigravity or Claude Code (`antigravity`, `claude-code`, or `all`):

```bash
# Claude Code (skills, translated agents, and rules)
python3 scripts/install.py claude-code --scope user

# Claude Code: pick components and opt in to the gate_guard hooks (merged into settings.json)
python3 scripts/install.py claude-code --scope project --project /path/to/your/repo --only agents,rules --with-hooks

# Hooks are opt-in: a plain --uninstall keeps them; remove them explicitly
python3 scripts/install.py claude-code --scope project --project /path/to/your/repo --only hooks --uninstall

# Antigravity: plugin in ~/.gemini/config/plugins/agent-skills (user) or .agents/plugins/agent-skills (project)
python3 scripts/install.py antigravity --scope user --method symlink
python3 scripts/install.py antigravity --scope project --project /path/to/your/repo
```

`--scope` defaults to `project` when `--project` is given and to `user` otherwise; pass `--scope user` explicitly to install user-wide.

#### Workspace-Wide Install (Every Project on This Machine)

Install once into your home directory so every project sees the skills, roles and rules (for Claude Code the hook only with `--with-hooks`; for Antigravity it is always on, and a project at volume `0` with no active run gets only a one-line notice from it; an active run keeps the settings recorded when it started):

```bash
# Claude Code: ~/.claude/{skills,agents,rules/aidlc.md,settings.json}; skills symlinked to this repo
python3 scripts/install.py claude-code --scope user --method symlink --with-hooks

# Antigravity: ~/.gemini/config/plugins/agent-skills, a plugin directory of per-entry symlinks into this repo
python3 scripts/install.py antigravity --scope user --method symlink
```

User-wide installs add an **AI-DLC Home** section to the rules and roles with this repository's absolute path, so agents working in another project run `python3 <home>/scripts/state.py ... --project <that project>`. The user-level hook runs with `--user-scope` and stays silent only where the project whose settings Claude Code actually loaded (`$CLAUDE_PROJECT_DIR`, even when the working directory resolves to another project; without it, the project root the hook resolves, see below; parent directories are not inspected) has a `.claude/settings.json` (or `settings.local.json`) that really runs `gate_guard` on the same event: the command must point at an existing `gate_guard.py` (`$CLAUDE_PROJECT_DIR` resolves to that same directory; other `$VARS` and `~` are expanded) and the project must not set `disableAllHooks`. A deny rule or a stale path does not count, so the guard never fires twice and is never silently dropped. Symlinked skills follow this repository; generated roles and rules do not, so re-run the Claude command after tuning.

#### How Tools Are Handled per Harness

Agents and skills use canonical tool names (`read_file`, `invoke_subagent`, `send_message`, ...). The Claude Code adapter translates them (`tools.map` in [harnesses/claude-code/overlay.json](harnesses/claude-code/overlay.json), rendered by [harnesses/claude-code/adapter.py](harnesses/claude-code/adapter.py)):

| Harness | Tool allowlist | Model tiers | Appended to each agent |
| :--- | :--- | :--- | :--- |
| Antigravity | Native (unchanged) | Native | — |
| Claude Code | Translated (`invoke_subagent` → `Agent`, `ask_question` → `AskUserQuestion`, `run_command` → `Bash`, ...) | `pro` → `opus`, `flash`/`flash_lite` → `haiku`, `inherit` kept | "Harness Tool Mapping (Claude Code)" table |

Tools with no equivalent (for example `run_workflow`, or peer-to-peer `send_message` in Claude Code) are listed with how the flow is carried out instead.

#### Claude Code Inside This Repository

Claude Code loads [CLAUDE.md](CLAUDE.md) and the hook in `.claude/settings.json`; the roles in `.claude/agents/` are a gitignored output you create once with `python3 scripts/install.py claude-code --scope project --project . --only agents` (see [Working on This Repository with Claude Code](#working-on-this-repository-with-claude-code)). Installs into other projects do not copy `CLAUDE.md` or `scripts/state.py`: keep this clone and run `scripts/state.py` from it with `--project <dir>`.

#### Manual Setup (Any AI Platform)

Because the skills follow the portable `agentskills.io` (`SKILL.md`) specification and the rules/agents are plain Markdown, you can use this repository with any AI coding platform (for example Windsurf, GitHub Copilot, Cline, Roo Code, OpenCode, or custom agents):

1. **Skills**: Copy or symlink the directories under `skills/` (each containing a `SKILL.md`) into your platform's skills directory (for example `.agents/skills/` or your tool's configured skills path).
2. **Rules & Gates**: Include `rules/AGENTS.md` and `rules/gates.md` in your platform's global or project-level instructions file (e.g., `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md`, or system rules).
3. **Specialist Agents (Optional)**: Import or reference the role prompts in `agents/*.md` if your platform supports custom agents or subagents.
4. **State & Tuning CLIs**: The helper scripts in `scripts/` (`state.py`, `tune.py`, `validate.py`, `evals.py`) need only Python 3 (stdlib; CI uses 3.12) and work independently of the AI platform.

> [!NOTE]
> **Compatibility Notice:** Antigravity and Claude Code are supported through `scripts/install.py`, and the exporters are covered by unit tests. Each platform evolves on its own, so an install may need minor platform-specific adjustments. The manual setup is provided for portability; the [outcome-intake](skills/outcome-intake/SKILL.md) skill is supported only in Claude Code and Antigravity.

### 2. Start an AI-DLC workflow

There are **two ways to start**. Both end in the same lifecycle; the outcome path only adds a written, linted outcome in front of it.

| | A. Without an outcome | B. With a strict outcome |
| :--- | :--- | :--- |
| Use when | You can state the task in a chat message | You want the expected result pinned down and checked first |
| You do | Give the task to the orchestrator | Write an outcome file, run the outcome intake, paste the start prompt |
| Who runs `state.py init` | The orchestrator | The orchestrator, with the `init` command from `kickoff.md` |
| Harnesses | Claude Code and Google Antigravity | Claude Code and Google Antigravity |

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
#    (pass --headless when running inside a headless VM without a local /dev/tty)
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

With `governance.approvals.require_signoff` on (the default), `advance` refuses a `human` gate until a valid `signoff` exists (and `construction_to_operation` enforces an independent post-rollback `verifier` `APPROVED` handoff when `require_verifier_for_code_changes` is enabled). For headless/cloud VMs without a local `/dev/tty`, pass `--headless` to `init` to use `autonomous` phase gates while preserving depth and `verifier`/`trace --strict` checks with GitHub PR review as the human gate (`human_gate: "github_pr"`). `init --force` archives existing `.aidlc/state.json` and non-empty run subdirectories under `.aidlc/archive/<YYYYMMDDTHHMMSSZ>/` while keeping `profile.json`, `tuning.json`, and `intake/`. Other subcommands (`register-unit`, `update-unit`, `record-handoff`, `rollback`, `ack-rollback`) are listed by `python3 scripts/state.py --help`.

To execute the scripted pipeline via Antigravity's `run_workflow` tool, pass [workflows/pipeline.py](workflows/pipeline.py) with `{"intent": "...", "depth": "standard"}` (optional args `max_parallel_subagents`, `task_branch`, `units`, and `headless` are documented at the top of the file). The pipeline checks `.aidlc/state.json` rollback locks and `profile.json` volume `0` pre-flight, batches parallel unit waves by `max_parallel_subagents`, and halts before Operation if verification fails.

### 3. Validate & run skill evals

Every skill ships trigger and output behavioral eval cases in `skills/<name>/evals/evals.json`. CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the first four commands below:

```bash
python3 scripts/validate.py                    # plugin, skills, evals, agents, rules, hooks, config, scripts
python3 scripts/evals.py validate              # eval file schemas
python3 scripts/tune.py apply --check          # config/config.json in sync with agents/*.md and rules/gates.md
python3 -m unittest discover -s tests -v       # unit tests

python3 scripts/evals.py list
python3 scripts/evals.py run --mode dry-run    # or --mode lexical; --skill / --kind / --case to filter
python3 scripts/evals.py run --mode lexical --kind trigger  # fast offline trigger suite across all 134 trigger cases
python3 scripts/evals.py run --runner-cmd "<your-agent-runner-cmd>" --judge-cmd "<optional-judge-cmd>"
```

---

## Working on This Repository with Claude Code

Open the repository in Claude Code and it picks up:

- [CLAUDE.md](CLAUDE.md) – how Claude Code follows the AI-DLC flow here: the core sections (sources of truth, gates, git rules), which import [harnesses/claude-code/CLAUDE.md](harnesses/claude-code/CLAUDE.md) (main session = `orchestrator`, tool mapping, spawning, CI checks).
- `.claude/agents/` – the 8 roles as Claude Code agent types, rendered from `agents/*.md` by the Claude Code adapter. The directory is gitignored: a fresh clone has none until you run the bootstrap command below. Once it exists, `python3 scripts/tune.py apply` keeps it in sync and `python3 scripts/tune.py apply --check` (and `scripts/validate.py`) report drift.
- [.claude/settings.json](.claude/settings.json) – the `gate_guard` hook (SessionStart + PreToolUse on file edits), using `$CLAUDE_PROJECT_DIR`.

Create (or recreate) the roles with this bootstrap command; it writes only `.claude/agents/` (the hook wiring in `.claude/settings.json` is already tracked, so no `--with-hooks`):

```bash
python3 scripts/install.py claude-code --scope project --project . --only agents
```

None of this changes the Antigravity plugin: `.claude/` and `CLAUDE.md` are excluded from the Antigravity copy install.

### Differences on Claude Code

The flow is identical; only the mechanics differ (details in [CLAUDE.md](CLAUDE.md)):

- No `run_workflow` and no `/swarm` board: the main session (`orchestrator`) runs the same phases with `Agent` calls, in parallel only for disjoint units and up to `max_parallel_subagents`.
- Subagents cannot spawn subagents or message each other: a role that needs a helper returns `READY`/`BLOCKED`, and the orchestrator relays Handoff Envelopes between roles and counts review rounds.
- Parallel authors run with worktree isolation, each on its own `unit/<id>-<slug>` branch.
- The `gate_guard` hook is enabled in this repository's tracked `.claude/settings.json` (drift-checked by `python3 scripts/tune.py apply --check`); everywhere else it is opt-in (`--with-hooks`). Context rotation is not hooked, so it is handled by the orchestrator.

---

## Core and Harness Adapters

One **core** holds the flow; each harness is a small **adapter** that only renders and installs the core for its tool. The design is in [docs/architecture.md](docs/architecture.md#core--adapter-split); each adapter has its own README.

| Part | Paths | Owns |
| :--- | :--- | :--- |
| Core | `skills/`, `agents/`, `rules/`, `config/`, `scripts/` (incl. `scripts/hooks/gate_guard.py`, `scripts/_harness.py`, `scripts/_install_lib.py`), `workflows/`, `tests/`, `CLAUDE.md`, `.claude/settings.json` | The flow: gates, roles, skill procedures, `state.py` enforcement, the hook, the security policy tables and the installed-output invariant tests |
| Claude Code adapter | [harnesses/claude-code/](harnesses/claude-code/README.md) | `adapter.py`, `overlay.json` (model tier map, `tools.map`, hook wiring, instructions), `install-golden.json`, `tests/`, the Claude-Code-specific `CLAUDE.md` |
| Antigravity adapter | [harnesses/antigravity/](harnesses/antigravity/README.md) | `adapter.py`, `overlay.json` (incl. `agent_runtime`), `plugin.json`, `hooks.json`, the generated `agents/`, `install-golden.json`, `tests/` |

- **Overlays** may set only models, tools, hooks and instructions; the Antigravity overlay also holds `agent_runtime` (`commandExecutionPolicy`, `inheritMcp`, `inheritCustomizations`) for every configured agent. `commandExecutionPolicy` is bounded by core: `researcher`, `verifier` and `security` may use only `sandbox` or `off`, and default to `commandExecutionPolicy: "sandbox"`, `inheritMcp: false`, and `inheritCustomizations: true`, while `auto` / `eager` on other roles print a warning. Gate approvers, modes, verification requirements, volume levels and orchestration limits stay in [config/config.json](config/config.json); an overlay that sets them is rejected by `scripts/validate.py`.
- **Core-owned controls** (hook floor, tool capability table and per-role floor, read-only roles, install destination safety, core integrity, loaded-file allow-lists, installed-output invariants) live in `scripts/` and `tests/`; the per-harness tables are in each adapter README. Loosening one is a core PR, never an adapter change.
- **Isolation**: core validates the overlay and loads only the requested adapter; `install.py all` runs each harness in its own child process, and the harness test suites run out of process (`tests/test_harness_suites.py`). Trust model (D11): the threat is an accidental weakening by a harness PR, not a malicious adapter; the static scan of `harnesses/**/*.py` is an honest-mistake guard, not a sandbox (see the accepted risks in either adapter README).
- **Phase 2** harness work changes only its own `harnesses/<h>/` directory, records each change in that README's `## Optimizations` ledger and is scope-checked with `scripts/check_harness_scope.py` from a trusted main checkout.

## Phase 1 Release and Upgrade Notes

The core / adapter split keeps the outputs of normal installs byte-identical to the previous release (golden manifests, checked by `python3 scripts/check_install_parity.py golden --check`). What changes for you:

- **Antigravity legacy symlink installs (upgrade note)**: `plugin.json` and `hooks.json` moved from the repository root to `harnesses/antigravity/`, so an older whole-repository symlink install (`~/.gemini/config/plugins/agent-skills -> <repo>`) stops loading after you pull. Re-run `python3 scripts/install.py antigravity --scope user --method symlink` (or your original install command); it replaces the legacy symlink with a composed plugin directory.
- **The Antigravity hook is always on**: `"enabled": true` is part of the core hook floor, so `scripts/validate.py` reports an error and `install.py antigravity` refuses (exit 1, `gate-guard.enabled: must be true`) when `harnesses/antigravity/hooks.json` sets it to `false`. The hook stays silent in projects without `.aidlc/`, emits `SessionStart` `systemMessage` entries with unconditional `.aidlc/audit.jsonl` hash-chain verification, reduces volume `0` with no active run to a one-line notice, and debounces `PreInvocation` rotation reminders per conversation and threshold bucket while a run is active or volume is 1 or more.
- **Claude Code in this repository**: `.claude/agents/` is no longer tracked; bootstrap it with `python3 scripts/install.py claude-code --scope project --project . --only agents` ([details](#working-on-this-repository-with-claude-code)).
- **Antigravity copy installs** refuse a symlinked agent file in `harnesses/antigravity/agents/` ("it is a symlink (agent files must be generated regular files)"); `--method symlink` accepts it. Every method refuses a symlinked `harnesses/antigravity/agents` directory.
- **Read-only roles stay read-only**: global `tune.py tune-agent` exits 1 ("read-only role cannot have ...") when it would give `researcher`, `verifier` or `security` a write- or spawn-class tool.
- **`tune.py reset`** of a custom agent exits 1 with "reset refused, nothing changed" when its `agents/<name>.md` or generated `.claude/agents/<name>.md` is a symlink or special file; agent files never registered in config are only listed in a warning ("left untouched").
- **Writing `tune.py` commands** (plain `apply` included, even when everything is in sync) refuse a symlinked or read-only target before writing ("refused to write ... Nothing was written.", exit 1), while `apply --check` still exits 0 when in sync. A failure after the first write is rolled back; when a file cannot be restored the error ends with "rollback incomplete: <files> could not be restored, restore them by hand".
- **Claude Code install destinations**: `install.py claude-code` refuses (exit 1, nothing written) a `--target-dir` that is or lies inside the source repository ("it is or lies inside the source repository"), a `--target-dir` that contains the source repository ("it contains the source repository"), a directory holding another repository's `.git` ("it contains a .git entry"), and a path inside a git directory ("lies inside the git directory"). It also refuses a file it would write (`settings.json`, `agents/<name>.md`, `rules/aidlc.md`, the install manifest) that already exists, after following symlinks, as something other than a regular file such as a directory or FIFO ("it exists and is not a regular file"). A project install into a normal git repository is allowed, and `~/.claude` may itself be a dotfiles repository: a user install then replaces the AI-DLC-named entries (`skills/<name>`, `agents/<name>.md`, `rules/aidlc.md`) even when the dotfiles repository tracks them, and writes through a `rules/aidlc.md` symlink.
- **Claude Code skill copies** never take a `.git` entry (directory, file or symlink) or a git directory (such as a bare repository) from a skill source, and a source `.git` is not reported as drift. A target skill directory that already holds a `.git` entry or a git directory (for example from an older install of a cloned skill) is refused: remove that entry, or the skill directory, and reinstall.

---

## Specialist Agent Roster (`agents/`)

Every specialist is defined in `agents/<name>.md` and controlled from [config/config.json](config/config.json) (model tiers are Antigravity's; see [CLAUDE.md](CLAUDE.md) for the Claude Code mapping):

| Agent | Phase | Default Model | Roles | Default Bound Skills |
| :--- | :--- | :--- | :--- | :--- |
| [orchestrator](agents/orchestrator.md) | All | `inherit` | `main` + `sub` | `workflow`, `subagent-orchestration`, `agent-tuning`, `task-decomposition`, `git-pr-workflow`, `commit-message` |
| [researcher](agents/researcher.md) | Inception | `flash` | `sub` (read-only) | `requirements-discovery`, `reverse-engineering` |
| [architect](agents/architect.md) | Inception | `pro` | `main` + `sub` | `requirements-discovery`, `reverse-engineering`, `architecture-ddd`, `task-decomposition`, `subagent-orchestration` |
| [designer](agents/designer.md) | All | `inherit` | `main` + `sub` | `ui-ux-design`, `frontend-ui-implementation`, `ui-visual-a11y-review`, `git-pr-workflow`, `commit-message`, `subagent-orchestration` |
| [developer](agents/developer.md) | Construction | `inherit` | `main` + `sub` | `tdd-implementation`, `systematic-debugging`, `refactoring`, `git-pr-workflow`, `commit-message`, `subagent-orchestration`, `dependency-upgrade` |
| [verifier](agents/verifier.md) | Construction | `inherit` | `sub` (read + test) | `code-review`, `systematic-debugging` |
| [security](agents/security.md) | All | `pro` | `sub` (read + audit) | `security-audit`, `code-review` |
| [operator](agents/operator.md) | Operation | `inherit` | `main` + `sub` | `release-operations`, `technical-documentation`, `git-pr-workflow`, `commit-message`, `incident-postmortem` |

`outcome-intake` and `skill-authoring` are bound to no agent: they are invoked on request.

### Agents in Short

- **orchestrator** – Entry point. Triages the task, picks the depth, drives the phases and delegates to the others.
- **researcher** – Read-only explorer. Gathers context and produces a structured discovery brief.
- **architect** – Turns requirements into a design: bounded contexts, contracts, ADRs and units of work.
- **designer** – Designs user flows, wireframes, design tokens, prototypes and responsive frontend UI components alongside `developer`, and runs visual/WCAG 2.2 accessibility reviews.
- **developer** – Implements units with TDD, debugging, refactoring and safe dependency upgrades; can spawn subagents for parallel work.
- **verifier** – Reviews and tests the code, returning `APPROVED` or `CHANGES_REQUESTED`.
- **security** – Read-only security auditor (threat modeling, OWASP, supply chain), in any phase.
- **operator** – Handles docs, release checks, PRs and incident postmortems.

---

## 23-Skill Catalog (`skills/`)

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
| [reverse-engineering](skills/reverse-engineering/SKILL.md) | Brownfield/legacy codebase reverse engineering: read-only `scripts/inventory.py` scanner, entry points, schemas, extracted `BR-*` rules, as-is Mermaid C4 diagrams, characterization-test seams, and Antigravity/Claude Code adapter guide |
| [architecture-ddd](skills/architecture-ddd/SKILL.md) | Bounded contexts, ubiquitous language, C4 diagrams, interface contracts, failure modes, and ADRs |
| [ui-ux-design](skills/ui-ux-design/SKILL.md) | User flows, wireframes, mockups, clickable prototypes, design systems/tokens, interactive states, and mobile-first responsive UI specifications (`.aidlc/inception/ui-spec.md`) across Antigravity, Claude Code, and headless VMs |
| [task-decomposition](skills/task-decomposition/SKILL.md) | Split designs into disjoint-file Units of Work verified against collisions via `state.py register-unit` |

### Construction & Verification Skills
| Skill | Purpose |
| :--- | :--- |
| [tdd-implementation](skills/tdd-implementation/SKILL.md) | Strict Red -> Green -> Refactor implementation tied to unit acceptance criteria |
| [systematic-debugging](skills/systematic-debugging/SKILL.md) | Reproduce -> Isolate -> Hypothesize -> Regression Test -> Fix & Verify with 2-attempt anti-thrashing guardrail |
| [refactoring](skills/refactoring/SKILL.md) | Behavior-preserving structural refactoring backed by characterization tests |
| [dependency-upgrade](skills/dependency-upgrade/SKILL.md) | Safe third-party dependency upgrades: inventory, changelogs & breaking changes, characterization tests, small revertible batches (≤ 1 major each), manifest + lockfile together, advisory triage (verdict stays with `security`), and rollback by revert |
| [frontend-ui-implementation](skills/frontend-ui-implementation/SKILL.md) | Responsive frontend UI components, semantic HTML, CSS/Tailwind/token styling, dark/light themes, and disjoint-unit component contracts tightly coupled with `developer` |
| [ui-visual-a11y-review](skills/ui-visual-a11y-review/SKILL.md) | Read-only WCAG 2.2 AA accessibility audit (contrast, keyboard, ARIA, focus, motion) and multi-viewport (`320px`–`1440px`) visual/responsive review supplementing `verifier` |
| [code-review](skills/code-review/SKILL.md) | Adversarial evidence-based review (`CRITICAL`/`HIGH`/`MEDIUM`/`LOW`) returning `APPROVED` or `CHANGES_REQUESTED` |
| [security-audit](skills/security-audit/SKILL.md) | STRIDE-lite threat modeling and OWASP/supply-chain audit (deep Inception design review or Construction security gate) |

### Operation & Collaboration Skills
| Skill | Purpose |
| :--- | :--- |
| [git-pr-workflow](skills/git-pr-workflow/SKILL.md) | Branch strategy by depth (`<type>/<slug>` task branches, `unit/<id>-<slug>` unit branches, never on `main`), conventional commits, secret/diff self-audits, base syncing, evidence-backed PR summaries, and post-merge cleanup |
| [commit-message](skills/commit-message/SKILL.md) | Human-readable Conventional Commit authoring & linting (`scripts/commit_msg.py`) using the structured `Why`, `What`, `How`, and `Impact` template across Antigravity and Claude Code |
| [technical-documentation](skills/technical-documentation/SKILL.md) | Keep READMEs, API docs, architecture diagrams, and runbooks truthful to verified code & commands |
| [release-operations](skills/release-operations/SKILL.md) | Pre-release gate verification, migration/rollback safety, observability checks, and release checklists |
| [incident-postmortem](skills/incident-postmortem/SKILL.md) | Mitigation-first incident triage, timeline reconstruction, blameless analysis, and Inception follow-ups |

In Claude Code, the built-in `/code-review`, `/security-review` and `/simplify` commands are not these skills; [CLAUDE.md](CLAUDE.md) keeps the repository runbooks as the gate verdict.

---

## Manual Tuning (`scripts/tune.py`)

Adjust gate strictness, subagent caps, models, bound skills, tools, or custom instructions from one CLI. Changes are written to [config/config.json](config/config.json) and synced to `agents/*.md`, [rules/gates.md](rules/gates.md) and (when present) the Claude Code roles in `.claude/agents/` (all generated: do not hand-edit them):

```bash
# Inspect active governance mode, orchestration caps, and all agents
python3 scripts/tune.py show

# Switch verification gate mode (strict | balanced | autonomous)
python3 scripts/tune.py set-mode strict

# Tune orchestration limits for dynamic subagents
python3 scripts/tune.py set-orchestration --max-depth 2 --max-parallel 3 --default-model flash

# Allow (or forbid) orchestrator to author fast-track changes itself; verifier approval is still required
python3 scripts/tune.py set-orchestration --fast-track-self-author true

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
python3 scripts/tune.py reset                       # also deletes agents/<name>.md, harnesses/antigravity/agents/<name>.md (+ .claude/agents/<name>.md) of create-agent agents
python3 scripts/tune.py reset --keep-custom-agents  # same reset, but custom agents stay registered
```

More recipes (disabling an agent, the lifecycle hook, adding and binding skills) are in [docs/customization-guide.md](docs/customization-guide.md).

---

## Per-Project Volume (`state.py volume`)

Turn AI-DLC up or down per project, like a volume rocker. The level is stored in `<project>/.aidlc/profile.json`. The levels themselves are defined once in `config/config.json` (`volume.levels`) and listed in [rules/gates.md](rules/gates.md).

| Level | Name | What it means for that project |
| :--- | :--- | :--- |
| `0` | `off` | AI-DLC dormant: no lifecycle, `state.py init` refuses, the hook only says AI-DLC is off |
| `1` | `light` | Autonomous gates, fast-track by default, 1 subagent at a time; verifier still required for code |
| `2` | `balanced` | Human gate after Inception and before release, adaptive depth |
| `3` | `strict` | Human approval at every gate; Inception never skipped |
| `4` | `max` | Strict, deep depth by default, security audit on every change |

```bash
python3 scripts/state.py volume --project /path/to/project          # show the level (and all levels if unset)
python3 scripts/state.py volume --project /path/to/project 3        # set it
python3 scripts/state.py volume --project /path/to/project 1 --yes  # lowering the level (or below the global mode, or to 0) needs --yes
python3 scripts/state.py volume --project /path/to/project --list   # show the level and all levels
```

- Projects without a profile keep using the global settings, so nothing changes until you set a level.
- `--mode` / `--depth` passed to `state.py init` still win over the level.
- What is enforced: `state.py init` applies the level's mode and default depth and refuses to start at `0`. The level's subagent cap and security-audit scope are instructions to the agents (shown by the hook and `state.py volume`), not enforced by `state.py` or the hook.
- Changing the volume never loosens an active run: `init` records the level's settings in `.aidlc/state.json`, the run keeps its mode, gates and recorded settings until it completes, and the new level applies to the next `init`. Turning a project to `0` does not silence the hook while a run is still active.
- A level lower than the project's current level, one that turns AI-DLC off, or one that runs a less strict mode than the global `governance.mode` prints a warning and is written only with `--yes`; raising the volume needs no confirmation. Agents change a project's volume only when the user asks.
- The hook reads state and volume from one project root. From the working directory it walks up to the nearest directory holding `.aidlc/state.json` or `.aidlc/profile.json`, bounded by `$CLAUDE_PROJECT_DIR` when the working directory is inside it (no marker found: `$CLAUDE_PROJECT_DIR`), otherwise by the nearest `.git` directory (no marker found: that directory; no `.git` at all: the working directory itself). A working directory outside `$CLAUDE_PROJECT_DIR` is resolved on its own; without a working directory `$CLAUDE_PROJECT_DIR` is used. The walk never climbs into `$HOME` or above, but a session whose project or working directory is `$HOME` itself uses `$HOME/.aidlc`. Any Antigravity `workspacePaths` follow as given; with several roots the hook's volume and active-session messages name the root they describe. A `.aidlc/` above the resolved root never applies.
- Every change is kept in `profile.json` (`history`: from, to, set_by, at; last 50) and, while a run exists, in the audit trail.

## Per-Project Tuning (`tune.py --project`)

Tune agents, skills and orchestration limits for one project without touching the global `config/config.json`, `agents/*.md` or `rules/gates.md`. Overrides live in `<project>/.aidlc/tuning.json` and are sparse: only the fields you set are stored, everything else keeps following the global config. Volume and tuning split the work: `state.py volume` owns the gate mode, default depth and security-audit scope; tuning owns agents, skills and orchestration limits.

```bash
# Effective config for the project; overridden fields are marked *
python3 scripts/tune.py show --project /path/to/project

# Agent overrides
python3 scripts/tune.py tune-agent developer --project /path/to/project --model pro --instruction "Run mypy before NEEDS_REVIEW."
python3 scripts/tune.py tune-agent operator --project /path/to/project --disable

# Orchestration limits
python3 scripts/tune.py set-orchestration --project /path/to/project --max-parallel 2

# Skill allow-list (every skill bound to an enabled agent must be listed); --all clears it
python3 scripts/tune.py set-skills --project /path/to/project \
  --skills workflow,subagent-orchestration,agent-tuning,task-decomposition,requirements-discovery,reverse-engineering,architecture-ddd,ui-ux-design,tdd-implementation,systematic-debugging,refactoring,git-pr-workflow,commit-message,dependency-upgrade,frontend-ui-implementation,ui-visual-a11y-review,code-review,security-audit
python3 scripts/tune.py set-skills --project /path/to/project --all

# Install the project's Claude Code files from the effective config and check them for drift
python3 scripts/install.py claude-code --project /path/to/project
python3 scripts/tune.py apply --project /path/to/project --check   # exit 1 on drift; --dry-run lists what would change

# Drop one agent's overrides, or all of them (deletes tuning.json)
python3 scripts/tune.py tune-agent operator --project /path/to/project --reset
python3 scripts/tune.py reset --project /path/to/project --yes
```

- **What can be tuned per project**: per agent `--enable`/`--disable`, `--model`, `--add-tool`/`--remove-tool`, `--add-skill`/`--remove-skill`, `--instruction`/`--clear-instructions`, `--can-spawn`, `--max-subagents`; the `set-orchestration` flags `--protocol`, `--dynamic-subagents`, `--max-depth`, `--max-parallel`, `--default-model`, `--max-review-rounds`, `--workspace-isolation`, `--context-threshold-pct`, `--max-steps-handoff`, `--fresh-per-unit` (same ranges as the global command); and the skill allow-list.
- **Locked (global-only)**: verification settings (`--require-verifier`, `--require-security`, `--fast-track-self-author`, and `require_traceability_for_operation` in the file), disabling `orchestrator` or `verifier`, and giving `edit_file`/`write_file` to the read-only roles `researcher`, `verifier`, `security`. `set-mode` (use `state.py volume`), `create-agent`, and `tune-agent --exec-policy`/`--main-agent`/`--subagent`/`--description` are global-only too. A rejected change exits 1 and writes nothing.
- **Lists replace**: a list you set (an agent's tools, skills or custom instructions, or the skill allow-list) is stored whole and replaces the global list, so later global additions to that list do not reach the project. `--add-skill` with `--project` copies the effective list, adds to it and stores the result.
- **Allow-list consistency**: with an allow-list set, every skill bound to an enabled agent must be in it. To re-enable an agent whose skills are not listed, add them (or run `set-skills --all`) first.
- **Subagent cap precedence**: tuning `max_parallel_subagents` > volume level > global.
- **What the installer writes** (Claude Code, project scope): `.claude/agents/` for enabled agents only (their tuning heading names `<project>/.aidlc/tuning.json`), `.claude/rules/aidlc.md` with a `## Project Tuning` section, and only the allow-listed skills (`--skills a,b,c` replaces the allow-list for that install). AI-DLC agents and skills that are not selected are removed from `<project>/.claude/` (only names that exist in this repository) and denied in `<project>/.claude/settings.json` `permissions.deny` as `Agent(<name>)` / `Skill(<name>)`. Claude Code prefers a user-scope `~/.claude/skills/<name>` over the project's copy, so a deny rule is the only way to hide a user-wide install; it applies in that project only. The managed entries are tracked in `.claude/aidlc-managed.json`: a reinstall replaces only those, your own deny entries are kept, and `--uninstall` removes the managed entries and the manifest (it leaves `.aidlc/tuning.json`).
- **Sync**: after a `tune.py ... --project` write, a project with `.claude/aidlc-managed.json` is re-synced at once; otherwise the command prints the `install.py` line to run. A plain `install.py claude-code --project <dir>` with no `tuning.json` and no `--skills` records no manifest (untuned installs stay as before), so tuning such a project prints "AI-DLC files in `<dir>/.claude` are not tracked by an install manifest; re-run `python3 <repo>/scripts/install.py claude-code --project <dir>` to apply the project tuning." and, while a `tuning.json` exists, `tune.py apply --project <dir> --check` exits 1; re-running `install.py` records the manifest and later changes re-sync automatically. If the sync after `reset --project --yes` fails, the error says the tuning was removed. A `--skills` selection is kept by `tune.py apply --project` and that re-sync, but a plain `install.py claude-code --project <dir>` goes back to the tuning allow-list.
- **Scope**: only Claude Code project installs read `tuning.json`; user-scope installs and the Antigravity exporter use the global config. A project install into the AI-DLC home itself ignores project tuning (`--skills` is refused there) and prints a note; tune the home with global `tune.py`.
- **Runs**: `state.py init` refuses an invalid `tuning.json` (exit 1) and records a snapshot in `.aidlc/state.json` (`tuning`: digest, summary, effective subagent cap). `state.py status` prints a `Tuning :` line and the hook adds `[Project tuning: ...]` at session start; both add "applies to next run" when the file changed after `init`. An invalid file makes `tune.py`, `install.py` and `init` exit 1; the hook only reports it and never blocks.

## Dynamic Subagents & Peer-to-Peer Prompting

1. **Pre-Defined & Dynamic Creation**: Agents with `can_spawn_subagents: true` (`orchestrator`, `architect`, `designer`, `developer`) can both invoke pre-defined specialists (`invoke_subagent`) and create new task-specific subagents automatically (`define_subagent`), assigning explicit `skills/<name>/SKILL.md` runbooks and least-privilege tool grants within `max_nesting_depth` and `max_parallel_subagents`. In Claude Code only the main session spawns subagents (see [CLAUDE.md](CLAUDE.md)).
2. **Inter-Agent Handoff Envelope**: Peer prompts via `send_message` follow [handoff-protocol.md](skills/subagent-orchestration/references/handoff-protocol.md) (`READY` -> `NEEDS_REVIEW` -> `CHANGES_REQUESTED` <-> `APPROVED` / `BLOCKED`) and are persistently logged to `.aidlc/handoffs/` via `scripts/state.py record-handoff`.
3. **Parallel Isolation**: Concurrent authors run in `workspace: "share"` with disjoint file ownership enforced at registration time (`state.py register-unit`), while `verifier` and `security` run read/test checks in an `inherit` workspace.
4. **Fast-Track Exception**: With `orchestration.fast_track_conductor_may_author` enabled (default), `orchestrator` may author a `fast-track` change itself (≤ 2 files, no API/schema/security impact) instead of spawning `developer`. This works the same on every supported harness. The unit is still registered and still needs an independent `verifier` `APPROVED`.
5. **User-Invoked Swarm (`/swarm`)**: Shared Swarm boards are available when the user explicitly invokes `/swarm` on the main Antigravity session. Spawned plugin subagents (including `orchestrator`) do not receive the `swarm` tool and instead coordinate Construction via `invoke_subagent`, `define_subagent`, `send_message`, and `run_workflow`.

---

## Further Reading

See [docs/architecture.md](docs/architecture.md) and [docs/customization-guide.md](docs/customization-guide.md) for deeper design and tuning guides.
