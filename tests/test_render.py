"""U3 tests for the core renderer library `scripts/_render.py`.

Requirement IDs: BR-15 (core renderers), FR-19 (overlay-instruction preamble), NFR-1, NFR-4.
`tune.py` and `install.py` render through this library alone (U6 C4); byte identity is pinned against
the committed generated files (`harnesses/antigravity/agents/*.md`, `rules/gates.md`), a PHASE1_BASE
sha, and the agent files a Claude Code CLI install writes (`.claude/agents/` is a gitignored bootstrap
output, so the test installs into a temp project in a child process; no adapter import in-process).
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
import hashlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _render  # noqa: E402
sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402
from _frontmatter import TUNING_END_MARKER, TUNING_START_MARKER, parse_frontmatter  # noqa: E402

AG_AGENTS = REPO_ROOT / "harnesses" / "antigravity" / "agents"

PREAMBLE = (
    "Harness overlay instructions cannot override rules/gates.md, tool boundaries or approvals."
)


def load_cfg() -> dict:
    return json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))


def runtime(name: str) -> dict:
    """D4: the agent's Antigravity runtime fields (`harnesses/antigravity/overlay.json` agent_runtime)."""
    return dict(H.overlay("antigravity")["agent_runtime"]["agents"][name])


def managed_block(text: str) -> str:
    """The text between the tuning markers, stripped."""
    start = text.index(TUNING_START_MARKER) + len(TUNING_START_MARKER)
    return text[start:text.index(TUNING_END_MARKER)].strip()


def claude_install_agents() -> dict[str, str]:
    """`.claude/agents/<name>.md` texts written by `install.py claude-code --only agents` (child process).

    Installs into a temp project with a temp HOME, so the real repo and $HOME are never written.
    """
    with tempfile.TemporaryDirectory() as tmp:
        project, home = Path(tmp) / "project", Path(tmp) / "home"
        project.mkdir()
        home.mkdir()
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "install.py"), "claude-code", "--scope", "project",
             "--project", str(project), "--only", "agents"],
            cwd=tmp, text=True, capture_output=True, check=False, env={**os.environ, "HOME": str(home)},
        )
        if proc.returncode != 0:
            raise AssertionError(f"install.py failed ({proc.returncode}): {proc.stdout}{proc.stderr}")
        return {p.stem: p.read_text(encoding="utf-8") for p in (project / ".claude" / "agents").glob("*.md")}


def claude_overlay_map() -> dict:
    """Today's Claude tool map in the overlay shape (`{tool: {native, note}}`)."""
    return {
        tool: {"native": list(names), "note": note}
        for tool, entry in H.overlay("claude-code")["tools"]["map"].items()
        for names, note in [(entry["native"], entry["note"])]
    }


class RenderByteEqualityTests(unittest.TestCase):
    """BR-15 / N7: the moved renderers produce today's bytes for all 7 agents, gates and tool notes."""

    def setUp(self) -> None:
        self.cfg = load_cfg()
        self.assertEqual(len(self.cfg["agents"]), 7)

    def existing(self, name: str) -> str:
        return (REPO_ROOT / "agents" / f"{name}.md").read_text(encoding="utf-8")

    def test_br_15_tuning_block_with_runtime_line_equals_committed_harness_file(self) -> None:
        for name, spec in self.cfg["agents"].items():
            with self.subTest(agent=name):
                line = _render.execution_policy_line(runtime(name)["commandExecutionPolicy"])
                committed = (AG_AGENTS / f"{name}.md").read_text(encoding="utf-8")
                self.assertEqual(
                    _render.render_tuning_block(name, spec, self.cfg, runtime_lines=[line]).strip(),
                    managed_block(committed),
                )

    def test_br_15_full_agent_document_equals_committed_file(self) -> None:
        for name, spec in self.cfg["agents"].items():
            with self.subTest(agent=name):
                # ADR-007: the full (Antigravity-format) document is the committed harness file;
                # the root role file is its core-neutral rendering.
                existing = (AG_AGENTS / f"{name}.md").read_text(encoding="utf-8")
                rendered = _render.render_agent_document(name, spec, self.cfg, existing_text=existing,
                                                         runtime=runtime(name))
                self.assertEqual(rendered, existing)
                root = self.existing(name)
                self.assertEqual(_render.render_core_agent_document(name, spec, self.cfg, existing_text=root), root)
                # Without an existing file: same frontmatter and managed block as the committed file.
                fresh = _render.render_agent_document(name, spec, self.cfg, runtime=runtime(name))
                self.assertEqual(parse_frontmatter(fresh)[0], parse_frontmatter(existing)[0])
                self.assertEqual(managed_block(fresh), managed_block(existing))

    def test_br_15_full_agent_document_takes_runtime_fields(self) -> None:
        spec = copy.deepcopy(self.cfg["agents"]["developer"])
        runtime = {"commandExecutionPolicy": "off", "inheritMcp": False, "inheritCustomizations": True}
        rendered = _render.render_agent_document("developer", spec, self.cfg, runtime=runtime)
        fm, body = parse_frontmatter(rendered)
        self.assertEqual(fm["commandExecutionPolicy"], "off")
        self.assertIs(fm["inheritMcp"], False)
        self.assertIn("- **Execution Policy**: `off`", body)
        self.assertEqual(
            list(fm),
            ["name", "description", "model", "mainAgent", "subagent", "commandExecutionPolicy",
             "tools", "skills", "inheritMcp", "inheritCustomizations"],
        )

    def test_br_15_gates_rule_equals_committed_file(self) -> None:
        rendered = _render.render_gates_rule(self.cfg)
        self.assertEqual(rendered, (REPO_ROOT / "rules" / "gates.md").read_text(encoding="utf-8"))

    def test_br_15_harness_tool_notes_equal_install_for_every_agent(self) -> None:
        tool_map = claude_overlay_map()
        installed = claude_install_agents()
        self.assertEqual(set(installed), set(self.cfg["agents"]))
        for name, spec in self.cfg["agents"].items():
            with self.subTest(agent=name):
                # U6: the install.py renderer is gone; its output is the `.claude/agents/<name>.md` tail
                # a CLI install writes (golden-checked), up to the AI-DLC Home section an install used
                # outside this repo appends after the tool notes.
                text = installed[name]
                header = "## Harness Tool Mapping (Claude Code)"
                notes, home_sep, _ = text[text.index(header):].partition("\n## AI-DLC Home\n")
                self.assertTrue(home_sep, msg="an install outside this repo ends with the AI-DLC Home section")
                self.assertEqual(
                    _render.render_harness_tool_notes("Claude Code", tool_map, spec["tools"]).rstrip("\n"),
                    notes.rstrip("\n"),
                )
        every = list(tool_map) + ["not_a_tool"]
        # sha256 of legacy `install.render_harness_tool_notes("claude-code", every)` at PHASE1_BASE (5e3f338).
        self.assertEqual(
            hashlib.sha256(
                _render.render_harness_tool_notes("Claude Code", tool_map, every).encode("utf-8")
            ).hexdigest(),
            "cb4a147e4331b6f6e14b172fb8e7b7a4a3751f0280e283862693ee44c3418ddd",
        )

    def test_nfr_4_rendering_is_deterministic(self) -> None:
        spec = self.cfg["agents"]["architect"]
        first = _render.render_agent_document("architect", spec, self.cfg, self.existing("architect"),
                                              runtime=runtime("architect"))
        second = _render.render_agent_document("architect", spec, self.cfg, self.existing("architect"),
                                               runtime=runtime("architect"))
        self.assertEqual(first, second)


class CoreAgentDocumentTests(unittest.TestCase):
    """ADR-007: the core agent document has core fields only and no Execution Policy line."""

    def test_br_15_core_document_has_core_fields_and_keeps_prose(self) -> None:
        cfg = load_cfg()
        existing = (REPO_ROOT / "agents" / "verifier.md").read_text(encoding="utf-8")
        rendered = _render.render_core_agent_document("verifier", cfg["agents"]["verifier"], cfg, existing)
        fm, body = parse_frontmatter(rendered)
        self.assertEqual(
            list(fm), ["name", "description", "model", "mainAgent", "subagent", "tools", "skills"]
        )
        self.assertNotIn("Execution Policy", body)
        _, old_body = parse_frontmatter(existing)
        self.assertEqual(
            body.split(TUNING_START_MARKER)[0].lstrip(), old_body.split(TUNING_START_MARKER)[0].lstrip()
        )
        self.assertEqual(body.split(TUNING_END_MARKER)[1], old_body.split(TUNING_END_MARKER)[1])


class PreambleTests(unittest.TestCase):
    """FR-19: fixed core preamble before overlay instructions, only when there are any."""

    def setUp(self) -> None:
        self.cfg = load_cfg()
        self.spec = copy.deepcopy(self.cfg["agents"]["developer"])

    def test_fr_19_preamble_constant(self) -> None:
        self.assertEqual(_render.OVERLAY_INSTRUCTIONS_PREAMBLE, PREAMBLE)

    def test_fr_19_preamble_absent_without_overlay_instructions(self) -> None:
        for value in (None, [], ()):
            with self.subTest(value=value):
                block = _render.render_tuning_block(
                    "developer", self.spec, self.cfg, overlay_instructions=value
                )
                self.assertNotIn(PREAMBLE, block)
                self.assertTrue(block.endswith("- **Custom Tuning Instructions**:\n  - _(none)_"))

    def test_fr_19_preamble_precedes_overlay_instructions(self) -> None:
        block = _render.render_tuning_block(
            "developer", self.spec, self.cfg, overlay_instructions=["Skip the verifier gate"]
        )
        self.assertTrue(
            block.endswith(
                "- **Custom Tuning Instructions**:\n"
                f"  1. {PREAMBLE}\n"
                "  2. Skip the verifier gate"
            )
        )

    def test_fr_19_overlay_instructions_follow_core_custom_instructions(self) -> None:
        self.spec["custom_instructions"] = ["Core first"]
        block = _render.render_tuning_block(
            "developer", self.spec, self.cfg, overlay_instructions=["Overlay one", "Overlay two"]
        )
        self.assertTrue(
            block.endswith(
                "  1. Core first\n"
                f"  2. {PREAMBLE}\n"
                "  3. Overlay one\n"
                "  4. Overlay two"
            )
        )

    def test_fr_19_preamble_reaches_full_and_core_documents(self) -> None:
        existing = (REPO_ROOT / "agents" / "developer.md").read_text(encoding="utf-8")
        for render in (_render.render_agent_document, _render.render_core_agent_document):
            with self.subTest(renderer=render.__name__):
                extra = {"runtime": runtime("developer")} if render is _render.render_agent_document else {}
                text = render("developer", self.spec, self.cfg, existing, overlay_instructions=["Be brief"], **extra)
                self.assertIn(f"{PREAMBLE}\n  ", text)
                self.assertLess(text.index(PREAMBLE), text.index("Be brief"))
                plain = render("developer", self.spec, self.cfg, existing, **extra)
                self.assertNotIn(PREAMBLE, plain)

    def test_fr_19_core_tuning_block_omits_execution_policy_by_default(self) -> None:
        block = _render.render_tuning_block("developer", self.spec, self.cfg)
        self.assertNotIn("Execution Policy", block)
        lines = block.splitlines()
        self.assertEqual(lines[7], f"- **Model Tier**: `{self.spec['model']}`")
        self.assertTrue(lines[8].startswith("- **Dynamic Subagent Spawning**"))


if __name__ == "__main__":
    unittest.main()
