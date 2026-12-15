#!/usr/bin/env python3
"""Root `CLAUDE.md` is a core file (unit U8).

It keeps the main-session governance sections §0 (Sources of truth), §4 (Gates and approvals —
never forged) and §5 (Git rules) verbatim from PHASE1_BASE (no moved path occurs in them, so the
pinned text below is unchanged) and imports `@harnesses/claude-code/CLAUDE.md` for the
Claude-Code-specific rest (§1–§3, §6–§8). Text checks only: no harness code is loaded (BR-3).

Covers: FR-14, BR-3 (D8, D13, N8)
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ROOT_MD = REPO_ROOT / "CLAUDE.md"
HARNESS_MD = REPO_ROOT / "harnesses" / "claude-code" / "CLAUDE.md"
IMPORT_LINE = "@harnesses/claude-code/CLAUDE.md"
BOOTSTRAP = "python3 scripts/install.py claude-code --scope project --project . --only agents"

HEADINGS = {
    "0": "## 0. Sources of truth (read before acting, never contradict)",
    "4": "## 4. Gates and approvals — never forged",
    "5": "## 5. Git rules ([git-pr-workflow](skills/git-pr-workflow/SKILL.md))",
}

# Pinned copy of PHASE1_BASE (5e3f338) `CLAUDE.md` §0, §4, §5 (heading through the line before the
# next `## ` heading, trailing blank lines stripped).
PINNED = {
    "0": r"""## 0. Sources of truth (read before acting, never contradict)

| What | File |
| :--- | :--- |
| Core operating principles | [rules/AGENTS.md](rules/AGENTS.md) |
| Active gates, depth triage, subagent caps, context rotation | [rules/gates.md](rules/gates.md) (generated) |
| Lifecycle runbook (Triage → Inception → Construction → Operation, rollback) | [skills/workflow/SKILL.md](skills/workflow/SKILL.md), [phases-and-gates.md](skills/workflow/references/phases-and-gates.md) |
| Role boundaries | `agents/<role>.md` (installed for Claude Code as `.claude/agents/<role>.md`) |
| Handoff Envelope + status transitions | [handoff-protocol.md](skills/subagent-orchestration/references/handoff-protocol.md) |
| All tunables | [config/config.json](config/config.json) (schema: `config/config.schema.json`, factory: `config/defaults.json`) |

**Check the project's volume first** (`python3 scripts/state.py volume --project <dir>`, or the AI-DLC Home path from another project): `0` off means no lifecycle (`state.py init` refuses); `1`–`4` set the mode and default depth of that project's new runs (applied by `init`). The level's subagent cap and security-audit scope are instructions I follow, not enforced by `state.py` or the hook. An active run keeps the settings recorded at its `init`. I change a project's volume only when the user asks; turning it off, lowering it, or going below the global mode needs `--yes`, and every change is kept in `profile.json` `history`.

Active profile today: mode `balanced`, depth `auto`, protocol `hybrid`, max parallel subagents `4`, max review rounds `3`, verifier required for code, security required for sensitive changes, traceability required, interactive sign-off required, fast-track conductor authoring enabled. Re-check with `python3 scripts/tune.py show` — do not trust this line if config changed.

**Do not change the flow.** No edits to gate policy, modes, agent roles, skill procedures, or `state.py` enforcement unless the user explicitly asks for that specific change.
""",
    "4": r"""## 4. Gates and approvals — never forged

- `--approved-by human` only after the user explicitly approves (via `AskUserQuestion` or a direct message), quoting their answer in the audit decision.
- **Interactive sign-off needs a real TTY** (`state.py signoff` reads `/dev/tty` with a random challenge). I cannot and must not complete it. I give the user the exact command to run **in their own terminal**:
  ```bash
  python3 scripts/state.py signoff --project <dir> --gate <inception_to_construction|construction_to_operation|operation_to_completed|rollback_review>
  ```
  then I run `state.py advance ... --approved-by human` after they confirm it succeeded.
- `--approved-by verifier` only with an independent verifier `APPROVED` envelope (+ security `APPROVED` when sensitive) and the persisted verification report; all units `approved`; `state.py trace --write --strict` clean.
- **Rollback safeguard** (review rounds > 3, `CRITICAL` contradiction, integration conflict, `BLOCKED` operation): run `state.py rollback ...`, stop in **every** mode, show the user all changed files/diffs and `.aidlc/rollbacks/<id>.md`, ask with `AskUserQuestion`, unlock only with `ack-rollback --approved-by human`.
""",
    "5": r"""## 5. Git rules ([git-pr-workflow](skills/git-pr-workflow/SKILL.md))

- Never commit to `main`. Branch by depth: fast-track → one `<type>/<slug>` task branch; standard/deep → task branch + `unit/<id>-<slug>` per unit, cut after prior units are integrated.
- Conventional Commits, matching history: `<type>(<scope>): <imperative summary>`. Generated files go in the same commit as the config change that produced them.
- Before staging: `git status` + `git diff`, scan for secrets / absolute user paths / stray `.aidlc/` runtime files.
- I commit only when the user asks. Never `git push`, `git tag`, `reset --hard`, `push --force`, `clean -fd`, `branch -D` without explicit authorization. Reverts are non-destructive (`git revert --no-edit` via `state.py rollback --git-revert`).
- Integration: record the task-branch SHA before merging each unit, verify the developer's **Alignment Line** against `.aidlc/inception/` and file ownership.
""",
}

# Claude-Code-specific content that must live only in the harness file.
HARNESS_ONLY_HEADINGS = (
    "## 1. My role: the main Claude Code session is `orchestrator`",
    "## 2. Flow tools → Claude Code mapping",
    "## 3. Spawning a role",
    "## 6. Context rotation (Claude Code form)",
    "## 7. Repo conventions when changing this repo",
    "## 8. Verification (CI parity — run all after the last edit, report exact counts)",
)


def _sections(text: str) -> dict[str, str]:
    """`## ` heading line -> section text (heading through the line before the next `## `)."""
    out: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if line.startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            if current is not None:
                out[current] = "".join(buf).rstrip("\n") + "\n"
            current, buf = line.rstrip("\n"), []
        if current is not None:
            buf.append(line)
    if current is not None:
        out[current] = "".join(buf).rstrip("\n") + "\n"
    return out


def _outside_fences(text: str) -> list[str]:
    lines, in_fence = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return lines


class TestRootClaudeMdCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = ROOT_MD.read_text(encoding="utf-8")
        cls.harness = HARNESS_MD.read_text(encoding="utf-8")

    def test_core_sections_pinned_verbatim(self) -> None:
        sections = _sections(self.root)
        for key, heading in HEADINGS.items():
            self.assertTrue(PINNED[key].startswith(heading + "\n"), msg=key)
            self.assertIn(heading, sections, msg=f"root CLAUDE.md lacks §{key}")
            self.assertEqual(sections[heading], PINNED[key], msg=f"§{key} differs from the pinned text")

    def test_core_sections_in_order(self) -> None:
        positions = [self.root.index(HEADINGS[k]) for k in ("0", "4", "5")]
        self.assertEqual(positions, sorted(positions))

    def test_import_line_is_live(self) -> None:
        # A bare line outside code fences/spans (Claude Code ignores imports inside code).
        self.assertIn(IMPORT_LINE, [line.strip() for line in _outside_fences(self.root)])
        self.assertTrue(HARNESS_MD.is_file())

    def test_no_claude_specific_sections_in_root(self) -> None:
        for heading in HARNESS_ONLY_HEADINGS:
            self.assertNotIn(heading, self.root, msg=heading)
        self.assertNotIn("| Flow says | In Claude Code | Notes |", self.root)
        self.assertNotIn("`invoke_subagent` | `Agent`", self.root)
        self.assertEqual(re.findall(r"^## [1-3678]\. ", self.root, flags=re.M), [])

    def test_harness_file_holds_the_rest(self) -> None:
        for heading in HEADINGS.values():
            self.assertNotIn(heading, self.harness, msg=heading)
        for heading in HARNESS_ONLY_HEADINGS:
            self.assertIn(heading, self.harness, msg=heading)
        self.assertIn("| Flow says | In Claude Code | Notes |", self.harness)
        self.assertIn(BOOTSTRAP, self.harness)
        self.assertNotIn(IMPORT_LINE, [line.strip() for line in _outside_fences(self.harness)])

    def test_relative_links_resolve(self) -> None:
        for path, text in ((ROOT_MD, self.root), (HARNESS_MD, self.harness)):
            body = re.sub(r"```.*?```", "", text, flags=re.S)
            for target in re.findall(r"\]\(([^)\s]+)\)", body):
                if target.startswith(("http://", "https://", "#", "mailto:")):
                    continue
                resolved = (path.parent / target.split("#", 1)[0]).resolve()
                self.assertTrue(resolved.exists(), msg=f"{path.relative_to(REPO_ROOT)}: {target}")


if __name__ == "__main__":
    unittest.main()
