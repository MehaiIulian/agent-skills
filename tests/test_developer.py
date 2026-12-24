#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `developer` agent.

Covers:
1. Frontmatter & config/schema/defaults parity (`agents/developer.md`, `config/*.json`)
2. Tool permissions & least-privilege Construction boundary
3. Bound skills, references, and Markdown path integrity
4. Persona body responsibilities, workspace hygiene, review loop & collaborator wiring
5. Managed tuning block, context-rotation policy, and `scripts/tune.py` CLI lifecycle
6. Construction state lifecycle (`scripts/state.py`) and `gate_guard.py` hook behavior
7. Cross-platform installer export (`scripts/install.py`) & validator sensitivity (`scripts/validate.py`)
8. `workflows/pipeline.py` AST, schema, skill formatting & fix-loop integration
"""

from __future__ import annotations

import ast
import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402
import _render  # noqa: E402
import tune  # noqa: E402
import validate  # noqa: E402
from _frontmatter import (  # noqa: E402
    RESERVED_AGENT_NAMES,
    TUNING_END_MARKER,
    TUNING_START_MARKER,
    VALID_ANTIGRAVITY_TOOLS_SET,
    VALID_EXEC_POLICIES_SET,
    VALID_MODELS_SET,
    parse_frontmatter,
)

AGENT_NAME = "developer"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
# ADR-007: Antigravity runtime fields live in the generated harness file + overlay (D4).
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
SCHEMA_FILE = REPO_ROOT / "config" / "config.schema.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

# Developer owns Construction implementation, not top-level orchestration,
# interactive requirements elicitation, swarm coordination, or cron scheduling.
FORBIDDEN_TOOLS = {"ask_question", "run_workflow", "swarm", "schedule"}
REQUIRED_TOOLS = {
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "manage_task",
    "search_web",
    "define_subagent",
    "invoke_subagent",
    "send_message",
    "manage_subagents",
}
REQUIRED_SKILLS = (
    "tdd-implementation",
    "systematic-debugging",
    "refactoring",
    "git-pr-workflow",
    "commit-message",
    "subagent-orchestration",
    "dependency-upgrade",
)
COLLABORATORS = ("orchestrator", "architect", "designer", "verifier", "security")


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def run_script(
    script_rel: str,
    *args: str,
    cwd: Path = REPO_ROOT,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(cwd / script_rel), *args],
        cwd=str(cwd),
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )


def copy_repo_to_temp(tmp_dir: str) -> Path:
    dst = Path(tmp_dir) / "repo"
    shutil.copytree(
        REPO_ROOT,
        dst,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".aidlc"),
    )
    return dst


def split_agent_doc(path: Path = AGENT_FILE) -> tuple[dict[str, Any], str]:
    fm, body = parse_frontmatter(path.read_text(encoding="utf-8"))
    assert fm is not None, f"{path.name} must start with YAML frontmatter"
    return fm, body


def managed_block(body: str) -> str:
    start = body.index(TUNING_START_MARKER) + len(TUNING_START_MARKER)
    end = body.index(TUNING_END_MARKER)
    return body[start:end].strip()


def hand_written_body(body: str) -> str:
    """Body text outside the managed tuning block."""
    start = body.index(TUNING_START_MARKER)
    end = body.index(TUNING_END_MARKER) + len(TUNING_END_MARKER)
    return body[:start] + body[end:]


class DeveloperTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc()
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.runtime = load_json(AG_OVERLAY_FILE)["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestDeveloperFrontmatter(DeveloperTestBase):
    def test_agent_file_exists_and_name_is_valid(self) -> None:
        self.assertTrue(AGENT_FILE.is_file())
        self.assertEqual(self.fm["name"], AGENT_NAME)
        self.assertEqual(self.fm["name"], AGENT_FILE.stem)
        self.assertNotIn(self.fm["name"], RESERVED_AGENT_NAMES)

    def test_frontmatter_values_are_valid_enums(self) -> None:
        self.assertIn(self.fm["model"], VALID_MODELS_SET)
        for key in _render.RUNTIME_AGENT_KEYS:  # ADR-007: the root role file is core-neutral
            self.assertNotIn(key, self.fm)
        for key in ("mainAgent", "subagent"):
            self.assertIsInstance(self.fm[key], bool, key)
        self.assertIn(self.ag_fm["model"], VALID_MODELS_SET)
        self.assertIn(self.ag_fm["commandExecutionPolicy"], VALID_EXEC_POLICIES_SET)
        for key in ("mainAgent", "subagent", "inheritMcp", "inheritCustomizations"):
            self.assertIsInstance(self.ag_fm[key], bool, key)

    def test_config_spec_conforms_to_agent_schema(self) -> None:
        schema = load_json(SCHEMA_FILE)
        agent_schema = schema["$defs"]["agentSpec"]
        required_keys = set(agent_schema["required"])
        allowed_keys = set(agent_schema["properties"].keys())
        self.assertEqual(set(self.spec.keys()), required_keys)
        self.assertFalse(set(self.spec.keys()) - allowed_keys)
        runtime_keys = {"commandExecutionPolicy", "inheritMcp", "inheritCustomizations"}
        self.assertFalse(runtime_keys & (set(self.spec) | allowed_keys), "D4: runtime fields live in the overlay")
        self.assertIn(
            self.spec["phase"],
            agent_schema["properties"]["phase"]["enum"],
        )

    def test_frontmatter_mirrors_config(self) -> None:
        self.assertEqual(self.fm["description"], self.spec["description"])
        self.assertEqual(self.fm["model"], self.spec["model"])
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], self.runtime["commandExecutionPolicy"])
        self.assertEqual(self.fm["mainAgent"], bool(self.spec["mainAgent"]) and self.spec["enabled"])
        self.assertEqual(self.fm["subagent"], bool(self.spec["subagent"]) and self.spec["enabled"])
        self.assertEqual(self.ag_fm["inheritMcp"], bool(self.runtime["inheritMcp"]))
        self.assertEqual(self.ag_fm["inheritCustomizations"], bool(self.runtime["inheritCustomizations"]))
        self.assertEqual(list(self.fm), list(_render.CORE_AGENT_KEYS))
        for key in _render.CORE_AGENT_KEYS:  # the Antigravity file carries the same core fields
            self.assertEqual(self.ag_fm[key], self.fm[key], key)
        self.assertEqual(self.fm["tools"], self.spec["tools"])
        self.assertEqual(self.fm["skills"], [f"skills/{s}" for s in self.spec["skills"]])

    def test_description_covers_core_deliverables(self) -> None:
        desc = self.fm["description"]
        for term in ("Construction", "TDD", "peer review", "security", "subagents"):
            self.assertIn(term, desc)

    def test_developer_is_enabled_construction_agent_for_main_and_subagent(self) -> None:
        self.assertTrue(self.spec["enabled"])
        self.assertEqual(self.spec["phase"], "construction")
        self.assertEqual(self.fm["model"], "inherit")
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertTrue(self.fm["mainAgent"], "users can select developer directly")
        self.assertTrue(self.fm["subagent"], "orchestrator/pipeline invoke developer as a subagent")

    def test_defaults_contain_developer_with_same_contract(self) -> None:
        defaults = load_json(DEFAULTS_FILE)["agents"]
        self.assertIn(AGENT_NAME, defaults)
        d = defaults[AGENT_NAME]
        for key in ("phase", "description", "model", "tools", "skills", "can_spawn_subagents", "max_subagents"):
            self.assertEqual(d[key], self.spec[key], f"defaults.json drift on '{key}'")


class TestDeveloperTools(DeveloperTestBase):
    def test_all_tools_are_valid_and_unique(self) -> None:
        tools = self.fm["tools"]
        self.assertEqual(len(tools), len(set(tools)), "duplicate tools")
        self.assertFalse(set(tools) - VALID_ANTIGRAVITY_TOOLS_SET)

    def test_required_tools_present(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)

    def test_forbidden_tools_absent(self) -> None:
        self.assertFalse(
            FORBIDDEN_TOOLS & set(self.fm["tools"]),
            "developer must not have orchestration/swarm/schedule/ask_question tools",
        )

    def test_dynamic_spawning_is_bounded(self) -> None:
        orch = self.cfg["orchestration"]
        self.assertTrue(self.spec["can_spawn_subagents"])
        self.assertGreater(self.spec["max_subagents"], 0)
        self.assertLessEqual(self.spec["max_subagents"], orch["max_parallel_subagents"])
        self.assertIn("manage_subagents", self.fm["tools"], "spawners must be able to clean up children")


class TestDeveloperSkillsAndAssets(DeveloperTestBase):
    def test_required_skills_are_bound(self) -> None:
        self.assertEqual(tuple(self.spec["skills"]), REQUIRED_SKILLS)

    def test_bound_skills_exist_with_valid_construction_metadata(self) -> None:
        for skill in self.spec["skills"]:
            skill_md = REPO_ROOT / "skills" / skill / "SKILL.md"
            with self.subTest(skill=skill):
                self.assertTrue(skill_md.is_file(), skill_md)
                sfm, sbody = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
                self.assertIsNotNone(sfm)
                self.assertEqual(sfm["name"], skill)
                self.assertTrue(str(sfm.get("description", "")).strip())
                self.assertTrue(sbody.strip())
                meta = sfm.get("metadata") or {}
                if isinstance(meta, dict) and "phase" in meta:
                    self.assertIn(meta["phase"], ("construction", "all"))

    def test_every_repo_path_referenced_in_body_exists(self) -> None:
        refs = set(re.findall(r"`((?:skills|scripts|config|agents|rules|workflows)/[^`\s<>]+)`", self.body))
        self.assertTrue(refs, "expected the body to reference repo files")
        for ref in sorted(refs):
            with self.subTest(ref=ref):
                self.assertTrue((REPO_ROOT / ref).exists(), f"dangling reference: {ref}")

    def test_all_bound_skills_referenced_in_hand_written_body(self) -> None:
        prose = hand_written_body(self.body)
        for skill in REQUIRED_SKILLS:
            with self.subTest(skill=skill):
                self.assertIn(f"skills/{skill}/SKILL.md", prose)

    def test_tdd_skill_covers_business_rules_and_share_workspace_hygiene(self) -> None:
        tdd_text = (REPO_ROOT / "skills" / "tdd-implementation" / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            "BR-*",
            "FR-*",
            "NFR-*",
            "Red",
            "Green",
            "Refactor",
            "unit/<id>-<slug>",
            "alignment line",
            "share",
            ".aidlc/state.json",
            "NEEDS_REVIEW",
        ):
            self.assertIn(token, tdd_text)

        git_text = (REPO_ROOT / "skills" / "git-pr-workflow" / "SKILL.md").read_text(encoding="utf-8")
        for token in ("unit/<id>-<slug>", "alignment line", "one by one"):
            self.assertIn(token, git_text)

    def test_debugging_refactoring_and_orchestration_references_support_developer(self) -> None:
        dbg_text = (REPO_ROOT / "skills" / "systematic-debugging" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("2 consecutive fix attempts", dbg_text)
        self.assertIn("BLOCKED", dbg_text)

        ref_text = (REPO_ROOT / "skills" / "refactoring" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("characterization tests", ref_text)
        self.assertIn("NEEDS_REVIEW", ref_text)

        refs_dir = REPO_ROOT / "skills" / "subagent-orchestration" / "references"
        handoff_doc = (refs_dir / "handoff-protocol.md").read_text(encoding="utf-8")
        dyn_doc = (refs_dir / "dynamic-subagent-templates.md").read_text(encoding="utf-8")
        self.assertIn("developer", handoff_doc)
        self.assertIn("NEEDS_REVIEW", handoff_doc)
        self.assertIn("CHANGES_REQUESTED", handoff_doc)
        self.assertIn("test-hardener", dyn_doc)


class TestDeveloperBody(DeveloperTestBase):
    def test_unit_boundary_and_workspace_state_hygiene_come_first(self) -> None:
        resp = self.body.index("## Core Responsibilities")
        first_item = self.body.index("1. ", resp)
        self.assertIn("Unit Boundary", self.body[first_item : first_item + 120])
        self.assertIn("unit/<id>-<slug>", self.body)
        self.assertIn("Alignment Line to `orchestrator`", self.body)
        self.assertIn("never modify `.aidlc/state.json`", self.body)
        self.assertIn("scripts/state.py update-unit", self.body)
        self.assertIn("scripts/state.py record-handoff", self.body)

    def test_tdd_and_no_weakened_assertions_documented(self) -> None:
        for token in ("Red", "Green", "Refactor", "BR-*", "FR-*", "NFR-*", "Never delete/skip tests"):
            self.assertIn(token, self.body)

    def test_scientific_debugging_anti_thrashing_rule_documented(self) -> None:
        self.assertIn("2 failed fix hypotheses", self.body)
        self.assertIn("`BLOCKED`", self.body)

    def test_peer_review_loop_uses_needs_review_cap_and_no_self_approval(self) -> None:
        self.assertIn("`NEEDS_REVIEW`", self.body)
        self.assertIn("`CHANGES_REQUESTED`", self.body)
        self.assertIn("max_review_rounds", self.body)
        self.assertIn("Never self-approve", self.body)
        self.assertIn("skills/subagent-orchestration/references/handoff-protocol.md", self.body)

    def test_helper_subagent_and_context_rotation_guardrails_documented(self) -> None:
        self.assertIn("enable_subagent_tools: false", self.body)
        self.assertIn("unit's file boundary", self.body)
        self.assertIn("~50%", self.body)
        self.assertIn("`>= 25`", self.body)
        self.assertIn("`<= 1,500`", self.body)

    def test_collaborators_exist_and_are_enabled(self) -> None:
        for peer in COLLABORATORS:
            with self.subTest(peer=peer):
                self.assertIn(f"`{peer}`", self.body)
                self.assertIn(peer, self.cfg["agents"])
                self.assertTrue(self.cfg["agents"][peer]["enabled"])
                self.assertTrue((REPO_ROOT / "agents" / f"{peer}.md").is_file())


class TestDeveloperTuningAndCLI(DeveloperTestBase):
    def test_exactly_one_managed_block(self) -> None:
        self.assertEqual(self.raw.count(TUNING_START_MARKER), 1)
        self.assertEqual(self.raw.count(TUNING_END_MARKER), 1)
        self.assertLess(self.raw.index(TUNING_START_MARKER), self.raw.index(TUNING_END_MARKER))

    def test_managed_block_in_sync_with_config(self) -> None:
        expected = _render.render_tuning_block(AGENT_NAME, self.spec, self.cfg).strip()
        self.assertEqual(managed_block(self.body), expected)
        ag_expected = _render.render_tuning_block(
            AGENT_NAME, self.spec, self.cfg,
            runtime_lines=[_render.execution_policy_line(self.runtime["commandExecutionPolicy"])],
        ).strip()
        self.assertEqual(managed_block(self.ag_body), ag_expected)

    def test_context_rotation_policy_synced_into_tuning_block(self) -> None:
        orch = self.cfg["orchestration"]
        block = managed_block(self.body)
        self.assertIn("Context Rotation Policy", block)
        self.assertIn(f"`{orch['context_rotation_threshold_pct']}%`", block)
        self.assertIn(f"`>= {orch['max_steps_before_handoff']}`", block)
        self.assertIn(f"`<= {orch['handoff_max_tokens']}`", block)

    def test_document_is_idempotent_under_apply(self) -> None:
        rendered = _render.render_core_agent_document(AGENT_NAME, self.spec, self.cfg, existing_text=self.raw)
        self.assertEqual(rendered, self.raw, "run `python3 scripts/tune.py apply`")
        again = _render.render_core_agent_document(AGENT_NAME, self.spec, self.cfg, existing_text=rendered)
        self.assertEqual(again, rendered)

    def test_spawn_line_reflects_limits(self) -> None:
        block = managed_block(self.body)
        orch = self.cfg["orchestration"]
        self.assertIn(f"max {self.spec['max_subagents']} child subagents", block)
        self.assertIn(f"global nesting cap {orch['max_nesting_depth']}", block)

    def test_retune_preserves_hand_written_instructions(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        spec = cfg["agents"][AGENT_NAME]
        spec["model"] = "pro"
        spec["custom_instructions"] = ["Run mypy before opening review."]
        rendered = _render.render_core_agent_document(AGENT_NAME, spec, cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertEqual(fm["model"], "pro")
        self.assertIn("1. Run mypy before opening review.", managed_block(body))
        self.assertEqual(hand_written_body(body).strip(), hand_written_body(self.body).strip())

    def test_disabling_spawning_updates_block(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"][AGENT_NAME]["can_spawn_subagents"] = False
        block = _render.render_tuning_block(AGENT_NAME, cfg["agents"][AGENT_NAME], cfg)
        self.assertIn("Dynamic Subagent Spawning**: Disabled", block)

    def test_disabled_agent_is_hidden(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"][AGENT_NAME]["enabled"] = False
        rendered = _render.render_core_agent_document(AGENT_NAME, cfg["agents"][AGENT_NAME], cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertFalse(fm["mainAgent"])
        self.assertFalse(fm["subagent"])
        self.assertIn("DISABLED", managed_block(body))

    def test_tune_cli_roundtrip_on_isolated_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            original_dev = (repo / "agents" / "developer.md").read_text(encoding="utf-8")

            p_tune = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "pro",
                "--max-subagents",
                "1",
                "--add-skill",
                "code-review",
                "--instruction",
                "Always include coverage summary in NEEDS_REVIEW handoffs.",
                cwd=repo,
            )
            self.assertEqual(p_tune.returncode, 0, p_tune.stderr)

            fm, body = split_agent_doc(repo / "agents" / "developer.md")
            self.assertEqual(fm["model"], "pro")
            self.assertIn("skills/code-review", fm["skills"])
            self.assertIn("max 1 child subagents", managed_block(body))
            self.assertIn("Always include coverage summary in NEEDS_REVIEW handoffs.", managed_block(body))

            report = validate.run_validation(repo)
            self.assertEqual(report.error_count, 0, report.findings)

            # Invalid tool on developer is rejected cleanly
            p_bad = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--add-tool",
                "not_a_real_tool",
                cwd=repo,
            )
            self.assertNotEqual(p_bad.returncode, 0)

            # Reset restores exact baseline
            p_reset = run_script("scripts/tune.py", "reset", cwd=repo)
            self.assertEqual(p_reset.returncode, 0, p_reset.stderr)
            self.assertEqual(
                (repo / "agents" / "developer.md").read_text(encoding="utf-8"),
                original_dev,
            )


class TestDeveloperConstructionLifecycleAndHooks(unittest.TestCase):
    def test_construction_unit_lifecycle_review_handoffs_and_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "sample-app"
            proj.mkdir()

            p_init = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj),
                "--title",
                "Token Rotation",
                "--depth",
                "fast-track",
                "--mode",
                "balanced",
            )
            self.assertEqual(p_init.returncode, 0, p_init.stderr)

            p_reg = run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Refresh token rotation (BR-1)",
                "--owner",
                AGENT_NAME,
                "--files",
                "src/auth/tokens.py,tests/test_tokens.py",
                "--skills",
                "tdd-implementation,systematic-debugging",
            )
            self.assertEqual(p_reg.returncode, 0, p_reg.stderr)

            # Developer transitions U1: pending -> in_progress -> in_review
            for st in ("in_progress", "in_review"):
                p_upd = run_script(
                    "scripts/state.py",
                    "update-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--status",
                    st,
                )
                self.assertEqual(p_upd.returncode, 0, p_upd.stderr)

            # Developer records NEEDS_REVIEW handoff to verifier
            p_ho1 = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                AGENT_NAME,
                "--to",
                "verifier",
                "--phase",
                "construction",
                "--unit",
                "U1",
                "--status",
                "NEEDS_REVIEW",
                "--skills",
                "tdd-implementation",
                "--artifacts",
                "src/auth/tokens.py,tests/test_tokens.py",
                "--summary",
                "Implemented BR-1 token rotation with 12 passing unit tests.",
            )
            self.assertEqual(p_ho1.returncode, 0, p_ho1.stderr)
            self.assertTrue((proj / ".aidlc" / "handoffs" / "H001-developer-to-verifier.md").is_file())

            # Advancing construction -> operation fails while U1 is only in_review (even by verifier)
            p_block_unapproved = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_block_unapproved.returncode, 0)
            self.assertIn("not yet approved", p_block_unapproved.stderr.lower())

            # Auto approver is always rejected for construction -> operation in balanced mode
            p_block_auto = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_block_auto.returncode, 0)

            # Blocked unit blocks even human override on construction -> operation
            run_script(
                "scripts/state.py",
                "update-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--status",
                "blocked",
                "--notes",
                "Exceeded max_review_rounds",
            )
            p_block_human = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_block_human.returncode, 0)
            self.assertIn("blocked units", p_block_human.stderr.lower())

            # Once verifier approves U1, construction -> operation succeeds with verifier sign-off
            run_script(
                "scripts/state.py",
                "update-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--status",
                "approved",
            )
            run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                "verifier",
                "--to",
                "orchestrator",
                "--phase",
                "construction",
                "--unit",
                "U1",
                "--status",
                "APPROVED",
                "--skills",
                "code-review",
                "--summary",
                "Verifier approved U1.",
            )
            p_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            state = load_json(proj / ".aidlc" / "state.json")
            self.assertEqual(state["phase"], "operation")
            self.assertEqual(state["gates"]["construction_to_operation"]["approved_by"], "verifier")

    def test_gate_guard_allows_construction_code_edits_and_injects_active_units(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "construction-app"
            proj.mkdir()
            run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj),
                "--title",
                "Construction Run",
                "--depth",
                "fast-track",
                "--mode",
                "balanced",
            )
            run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Core logic",
                "--owner",
                AGENT_NAME,
                "--files",
                "src/core.py",
            )
            run_script(
                "scripts/state.py",
                "update-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--status",
                "in_progress",
            )

            # SessionStart injects active unit status
            p_start = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj)}),
            )
            self.assertEqual(p_start.returncode, 0)
            msg = json.loads(p_start.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Phase: construction", msg)
            self.assertIn("U1:in_progress", msg)

            # PreToolUse allows source edits once in construction phase
            p_edit = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "e1",
                            "name": "edit_file",
                            "args": {"Path": str(proj / "src" / "core.py")},
                        },
                    }
                ),
            )
            self.assertEqual(p_edit.returncode, 0)
            self.assertEqual(json.loads(p_edit.stdout), {})


class TestDeveloperCrossPlatformInstallAndValidation(unittest.TestCase):
    def test_claude_code_export_translates_developer_tools_with_bash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "claude"
            H.install_claude_code(
                repo_root=REPO_ROOT,
                scope="user",
                project=None,
                target_dir=dst,
                method="copy",
                dry_run=False,
                uninstall=False,
                force=True,
            )
            exported = dst / "agents" / "developer.md"
            self.assertTrue(exported.is_file())
            fm, body = split_agent_doc(exported)
            self.assertEqual(fm["name"], AGENT_NAME)
            self.assertEqual(
                fm["tools"],
                ["Agent", "Bash", "Edit", "Glob", "Grep", "Read", "WebSearch", "Write"],
            )
            self.assertNotIn("AskUserQuestion", fm["tools"])
            self.assertIn("## Core Responsibilities", body)
            for skill in REQUIRED_SKILLS:
                self.assertTrue((dst / "skills" / skill / "SKILL.md").is_file())

    def test_antigravity_export_includes_developer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ag_dst = Path(tmp) / "ag"
            H.install_antigravity(
                repo_root=REPO_ROOT,
                scope="user",
                project=None,
                target_dir=ag_dst,
                method="copy",
                dry_run=False,
                uninstall=False,
                force=True,
            )
            self.assertTrue((ag_dst / "agent-skills" / "agents" / "developer.md").is_file())

    def test_disabled_developer_is_skipped_by_enabled_agent_exporters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            p_dis = run_script("scripts/tune.py", "tune-agent", AGENT_NAME, "--disable", cwd=repo)
            self.assertEqual(p_dis.returncode, 0, p_dis.stderr)
            dst = Path(tmp) / "claude-disabled"
            H.install_claude_code(
                repo_root=repo,
                scope="user",
                project=None,
                target_dir=dst,
                method="copy",
                dry_run=False,
                uninstall=False,
                force=True,
            )
            self.assertFalse((dst / "agents" / "developer.md").exists())

    def test_validator_catches_developer_drift_and_invalid_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            dev_path = repo / "agents" / "developer.md"
            original = dev_path.read_text(encoding="utf-8")

            # 1. Manual edit to frontmatter causes config drift error
            dev_path.write_text(original.replace("model: inherit", "model: flash", 1), encoding="utf-8")
            rep_drift = validate.run_validation(repo)
            self.assertGreater(rep_drift.error_count, 0)
            self.assertTrue(any("drift" in f["message"].lower() for f in rep_drift.findings))

            # 2. Removing tuning markers is flagged
            stripped = re.sub(
                r"<!-- AIDLC:TUNING:START -->.*?<!-- AIDLC:TUNING:END -->",
                "",
                original,
                flags=re.DOTALL,
            )
            dev_path.write_text(stripped, encoding="utf-8")
            rep_markers = validate.run_validation(repo)
            self.assertGreater(rep_markers.error_count, 0)
            self.assertTrue(any("tuning markers" in f["message"].lower() for f in rep_markers.findings))


class TestDeveloperPipelineWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = PIPELINE_FILE.read_text(encoding="utf-8")
        cls.tree = compile(
            cls.source,
            str(PIPELINE_FILE),
            "exec",
            flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
        cls.schemas: dict[str, Any] = {}
        for node in cls.tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.endswith("_SCHEMA")
            ):
                expr = ast.Expression(node.value)
                cls.schemas[node.targets[0].id] = eval(  # noqa: S307 - literals only
                    compile(expr, str(PIPELINE_FILE), "eval"),
                    {"__builtins__": {}},
                    dict(cls.schemas),
                )
        cls.agent_calls = [
            n
            for n in ast.walk(cls.tree)
            if isinstance(n, ast.Call)
            and any(k.arg == "type_name" and isinstance(k.value, ast.Constant) for k in n.keywords)
        ]
        cls.developer_calls = [
            n
            for n in cls.agent_calls
            if any(
                k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                for k in n.keywords
            )
        ]

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_pipeline_has_unit_implementation_and_review_fix_developer_calls(self) -> None:
        self.assertEqual(len(self.developer_calls), 2)
        for call in self.developer_calls:
            schema = self._kw(call, "schema")
            self.assertIsInstance(schema, ast.Name)
            self.assertEqual(schema.id, "DEV_RESULT_SCHEMA")

    def test_dev_result_schema_contract(self) -> None:
        dev = self.schemas["DEV_RESULT_SCHEMA"]
        self.assertEqual(
            set(dev["required"]),
            {"unit_id", "branch", "commit_ref", "alignment_line", "summary", "files_changed", "test_results"},
        )
        self.assertEqual(dev["properties"]["files_changed"]["type"], "array")
        self.assertEqual(dev["properties"]["branch"]["type"], "string")
        self.assertEqual(dev["properties"]["commit_ref"]["type"], "string")
        self.assertEqual(dev["properties"]["alignment_line"]["type"], "string")

    def test_format_unit_skills_and_unit_branch_name_helpers(self) -> None:
        helper_names = {"_format_unit_skills", "_unit_branch_name"}
        fn_nodes = [
            node
            for node in self.tree.body
            if isinstance(node, ast.FunctionDef) and node.name in helper_names
        ]
        self.assertEqual({n.name for n in fn_nodes}, helper_names)
        mod = ast.Module(body=fn_nodes, type_ignores=[])
        ns: dict[str, Any] = {}
        exec(compile(mod, str(PIPELINE_FILE), "exec"), ns)  # noqa: S102 - pure helpers
        fmt = ns["_format_unit_skills"]
        branch_fn = ns["_unit_branch_name"]

        self.assertEqual(fmt([]), "skills/tdd-implementation/SKILL.md, skills/git-pr-workflow/SKILL.md")
        self.assertEqual(
            fmt(["tdd-implementation", "refactoring", "git-pr-workflow", "tdd-implementation"]),
            "skills/tdd-implementation/SKILL.md, skills/git-pr-workflow/SKILL.md, skills/refactoring/SKILL.md",
        )
        self.assertEqual(
            fmt(["skills/systematic-debugging/SKILL.md", "refactoring"]),
            "skills/tdd-implementation/SKILL.md, skills/git-pr-workflow/SKILL.md, "
            "skills/systematic-debugging/SKILL.md, skills/refactoring/SKILL.md",
        )
        self.assertEqual(
            branch_fn({"id": "U1", "title": "Order Cancellation (BR-1)"}),
            "unit/u1-order-cancellation-br-1",
        )
        self.assertEqual(branch_fn({"id": "U2", "title": ""}), "unit/u2-work")

    def test_unit_call_defaults_to_ordered_unit_branches_with_alignment_ledger(self) -> None:
        self.assertIn('args.get("parallel_units", False)', self.source)
        unit_call = self.developer_calls[0]
        ws_src = ast.unparse(self._kw(unit_call, "workspace"))
        self.assertIn("share", ws_src)
        self.assertIn("inherit", ws_src)
        self.assertIn("never modify .aidlc/state.json", self.source)
        self.assertIn("alignment_ledger", self.source)
        self.assertIn("Integrate Unit", self.source)

    def test_fix_round_call_preserves_business_rules_and_design_context(self) -> None:
        fix_call = self.developer_calls[1]
        ws = self._kw(fix_call, "workspace")
        self.assertIsInstance(ws, ast.Constant)
        self.assertEqual(ws.value, "inherit")

        prompt_src = ast.unparse(self._kw(fix_call, "prompt"))
        for token in (
            "skills/systematic-debugging/SKILL.md",
            "skills/tdd-implementation/SKILL.md",
            "business_rules_block",
            "plan['design_doc']",
            "combined_findings",
            "weaken assertions",
        ):
            self.assertIn(token, prompt_src)

    def test_pipeline_default_max_review_rounds_matches_config(self) -> None:
        cfg_rounds = load_json(CONFIG_FILE)["orchestration"]["max_review_rounds"]
        self.assertIn(f'args.get("max_review_rounds", {cfg_rounds})', self.source)


if __name__ == "__main__":
    unittest.main()
