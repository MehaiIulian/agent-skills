#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `operator` agent.

Covers:
1. Frontmatter & config/schema/defaults parity (`agents/operator.md`, `config/*.json`)
2. Tool permissions & least-privilege Operation boundary (non-spawner specialist)
3. Bound skills, templates, references, and Markdown path integrity
4. Persona body responsibilities, Operation-only boundary, release safety & collaborator wiring
5. Managed tuning block, context-rotation policy, and `scripts/tune.py` CLI lifecycle
6. Operation state lifecycle (`scripts/state.py`) and `gate_guard.py` hook behavior
7. Cross-platform installer export (`scripts/install.py`) & validator sensitivity (`scripts/validate.py`)
8. `workflows/pipeline.py` AST, `OPERATION_RESULT_SCHEMA`, and Operation prompt guardrails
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

AGENT_NAME = "operator"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
# ADR-007: Antigravity runtime fields live in the generated harness file + overlay (D4).
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
SCHEMA_FILE = REPO_ROOT / "config" / "config.schema.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

# Operator is a terminal non-spawner Operation specialist: no child subagent spawning,
# top-level workflow execution, interactive requirements elicitation, swarm, or cron scheduling.
FORBIDDEN_TOOLS = {
    "define_subagent",
    "invoke_subagent",
    "manage_subagents",
    "ask_question",
    "run_workflow",
    "swarm",
    "schedule",
}
REQUIRED_TOOLS = {
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "manage_task",
    "search_web",
    "send_message",
}
REQUIRED_SKILLS = (
    "release-operations",
    "technical-documentation",
    "git-pr-workflow",
    "commit-message",
    "incident-postmortem",
)
COLLABORATORS = ("orchestrator", "developer", "architect", "verifier", "security")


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


class OperatorTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc()
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.runtime = load_json(AG_OVERLAY_FILE)["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestOperatorFrontmatter(OperatorTestBase):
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
        for term in ("Operation", "release readiness", "documentation", "rollback", "PR", "postmortems"):
            self.assertIn(term, desc)

    def test_operator_is_enabled_operation_agent_for_main_and_subagent(self) -> None:
        self.assertTrue(self.spec["enabled"])
        self.assertEqual(self.spec["phase"], "operation")
        self.assertEqual(self.fm["model"], "inherit")
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertTrue(self.fm["mainAgent"], "users can select operator directly")
        self.assertTrue(self.fm["subagent"], "orchestrator/pipeline invoke operator as a subagent")

    def test_defaults_contain_operator_with_same_contract(self) -> None:
        defaults = load_json(DEFAULTS_FILE)["agents"]
        self.assertIn(AGENT_NAME, defaults)
        d = defaults[AGENT_NAME]
        for key in ("phase", "description", "model", "tools", "skills", "can_spawn_subagents", "max_subagents"):
            self.assertEqual(d[key], self.spec[key], f"defaults.json drift on '{key}'")


class TestOperatorTools(OperatorTestBase):
    def test_all_tools_are_valid_and_unique(self) -> None:
        tools = self.fm["tools"]
        self.assertEqual(len(tools), len(set(tools)), "duplicate tools")
        self.assertFalse(set(tools) - VALID_ANTIGRAVITY_TOOLS_SET)

    def test_required_tools_present(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)

    def test_forbidden_tools_absent(self) -> None:
        self.assertFalse(
            FORBIDDEN_TOOLS & set(self.fm["tools"]),
            "operator must not have subagent-spawning, orchestration, swarm, schedule, or ask_question tools",
        )

    def test_dynamic_spawning_is_disabled(self) -> None:
        self.assertFalse(self.spec["can_spawn_subagents"])
        self.assertEqual(self.spec["max_subagents"], 0)
        for tool in ("define_subagent", "invoke_subagent", "manage_subagents"):
            self.assertNotIn(tool, self.fm["tools"])


class TestOperatorSkillsAndAssets(OperatorTestBase):
    def test_required_skills_are_bound(self) -> None:
        self.assertEqual(tuple(self.spec["skills"]), REQUIRED_SKILLS)

    def test_bound_skills_exist_with_valid_operation_metadata(self) -> None:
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
                    self.assertIn(meta["phase"], ("operation", "all"))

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

    def test_release_operations_skill_and_template_enforce_operation_boundary(self) -> None:
        rel_text = (REPO_ROOT / "skills" / "release-operations" / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            ".aidlc/state.json",
            "approved",
            "verifier",
            "scripts/validate.py",
            "Operation-Only Boundary",
            "Never patch production source code",
            "BLOCKED",
            "skills/workflow/assets/release-checklist-template.md",
            "scripts/state.py record-handoff",
            "scripts/state.py advance --to completed",
        ):
            self.assertIn(token, rel_text)

        tpl_path = REPO_ROOT / "skills" / "workflow" / "assets" / "release-checklist-template.md"
        self.assertTrue(tpl_path.is_file())
        tpl_text = tpl_path.read_text(encoding="utf-8")
        self.assertIn("Prepared By**: `operator`", tpl_text)
        self.assertIn("## Rollback Plan", tpl_text)
        self.assertIn("## Summary for Human Sign-Off", tpl_text)

    def test_documentation_git_and_postmortem_skills_support_operator(self) -> None:
        doc_text = (REPO_ROOT / "skills" / "technical-documentation" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Never document an unverified file path", doc_text)
        self.assertIn("operator", doc_text)

        git_text = (REPO_ROOT / "skills" / "git-pr-workflow" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Conventional Commits", git_text)
        self.assertIn("reset --hard", git_text)
        self.assertIn("push --force", git_text)

        pm_text = (REPO_ROOT / "skills" / "incident-postmortem" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(".aidlc/operation/postmortem-<YYYY-MM-DD>.md", pm_text)
        self.assertIn("Mitigation First", pm_text)
        self.assertIn("Blameless Postmortem", pm_text)


class TestOperatorBody(OperatorTestBase):
    def test_operation_only_boundary_comes_first(self) -> None:
        resp = self.body.index("## Core Responsibilities")
        first_item = self.body.index("1. ", resp)
        self.assertIn("Operation-Only Boundary", self.body[first_item : first_item + 120])
        self.assertIn("ONLY inside `.aidlc/operation/`", self.body)
        self.assertIn("Never modify production source code or test files", self.body)
        self.assertIn("`BLOCKED`", self.body)
        self.assertIn("skills/subagent-orchestration/references/handoff-protocol.md", self.body)

    def test_release_readiness_and_governance_gate_hygiene_documented(self) -> None:
        for token in (
            "skills/release-operations/SKILL.md",
            "skills/workflow/assets/release-checklist-template.md",
            ".aidlc/operation/release-checklist.md",
            "scripts/validate.py",
            "scripts/state.py record-handoff",
            "scripts/state.py advance --to completed --approved-by human",
        ):
            self.assertIn(token, self.body)

    def test_truthful_documentation_rule_documented(self) -> None:
        self.assertIn("skills/technical-documentation/SKILL.md", self.body)
        self.assertIn("verified directly against the repository", self.body)
        self.assertIn("Re-run repository validators after every documentation edit", self.body)

    def test_git_pr_and_unauthorized_remote_command_guardrails_documented(self) -> None:
        for token in (
            "skills/git-pr-workflow/SKILL.md",
            "No Unauthorized Remote or Destructive Actions",
            "`git push`",
            "`git tag`",
            "`reset --hard`",
            "`push --force`",
            "`clean -fd`",
        ):
            self.assertIn(token, self.body)

    def test_incident_postmortem_and_context_rotation_documented(self) -> None:
        self.assertIn("skills/incident-postmortem/SKILL.md", self.body)
        self.assertIn(".aidlc/operation/postmortem-<YYYY-MM-DD>.md", self.body)
        self.assertIn("can_spawn_subagents: false", self.body)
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


class TestOperatorTuningAndCLI(OperatorTestBase):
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

    def test_spawn_line_reflects_disabled_spawning(self) -> None:
        block = managed_block(self.body)
        self.assertIn("Dynamic Subagent Spawning**: Disabled", block)

    def test_retune_preserves_hand_written_instructions(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        spec = cfg["agents"][AGENT_NAME]
        spec["model"] = "pro"
        spec["custom_instructions"] = ["Require SBOM attachment in release-checklist.md."]
        rendered = _render.render_core_agent_document(AGENT_NAME, spec, cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertEqual(fm["model"], "pro")
        self.assertIn("1. Require SBOM attachment in release-checklist.md.", managed_block(body))
        self.assertEqual(hand_written_body(body).strip(), hand_written_body(self.body).strip())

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
            original_op = (repo / "agents" / "operator.md").read_text(encoding="utf-8")

            p_tune = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "pro",
                "--add-skill",
                "security-audit",
                "--instruction",
                "Always verify CHANGELOG.md entry before marking release ready.",
                cwd=repo,
            )
            self.assertEqual(p_tune.returncode, 0, p_tune.stderr)

            fm, body = split_agent_doc(repo / "agents" / "operator.md")
            self.assertEqual(fm["model"], "pro")
            self.assertIn("skills/security-audit", fm["skills"])
            self.assertIn(
                "Always verify CHANGELOG.md entry before marking release ready.",
                managed_block(body),
            )

            report = validate.run_validation(repo)
            self.assertEqual(report.error_count, 0, report.findings)

            # Invalid tool on operator is rejected cleanly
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
                (repo / "agents" / "operator.md").read_text(encoding="utf-8"),
                original_op,
            )


class TestOperatorOperationLifecycleAndHooks(unittest.TestCase):
    def _boot_to_operation(self, proj: Path, mode: str) -> None:
        p_init = run_script(
            "scripts/state.py",
            "init",
            "--project",
            str(proj),
            "--title",
            f"Release Gate ({mode})",
            "--depth",
            "standard",
            "--mode",
            mode,
        )
        self.assertEqual(p_init.returncode, 0, p_init.stderr)
        from _signoff_helper import record_test_signoff

        inc_approver = "auto" if mode == "autonomous" else "human"
        if inc_approver == "human":
            record_test_signoff(proj, "inception_to_construction")
        p_inc = run_script(
            "scripts/state.py",
            "advance",
            "--project",
            str(proj),
            "--to",
            "construction",
            "--approved-by",
            inc_approver,
        )
        self.assertEqual(p_inc.returncode, 0, p_inc.stderr)
        p_reg = run_script(
            "scripts/state.py",
            "register-unit",
            "--project",
            str(proj),
            "--id",
            "U1",
            "--title",
            "Core implementation unit",
            "--owner",
            "developer",
            "--files",
            "src/core.py,tests/test_core.py",
        )
        self.assertEqual(p_reg.returncode, 0, p_reg.stderr)
        p_upd = run_script(
            "scripts/state.py",
            "update-unit",
            "--project",
            str(proj),
            "--id",
            "U1",
            "--status",
            "approved",
        )
        self.assertEqual(p_upd.returncode, 0, p_upd.stderr)
        p_ver = run_script(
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
        self.assertEqual(p_ver.returncode, 0, p_ver.stderr)
        con_approver = "human" if mode == "strict" else "verifier"
        if con_approver == "human":
            record_test_signoff(proj, "construction_to_operation")
        p_con = run_script(
            "scripts/state.py",
            "advance",
            "--project",
            str(proj),
            "--to",
            "operation",
            "--approved-by",
            con_approver,
        )
        self.assertEqual(p_con.returncode, 0, p_con.stderr)

    def test_operation_handoffs_and_completion_gates_across_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Balanced mode: operator records READY handoff, auto/verifier cannot complete, human completes
            bal_proj = Path(tmp) / "balanced-app"
            bal_proj.mkdir()
            self._boot_to_operation(bal_proj, "balanced")

            p_ho = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(bal_proj),
                "--from",
                AGENT_NAME,
                "--to",
                "orchestrator",
                "--phase",
                "operation",
                "--status",
                "READY",
                "--skills",
                "release-operations,technical-documentation,git-pr-workflow",
                "--artifacts",
                ".aidlc/operation/release-checklist.md,README.md",
                "--summary",
                "All units approved, 42 tests and validate.py pass, rollback plan verified.",
            )
            self.assertEqual(p_ho.returncode, 0, p_ho.stderr)
            self.assertTrue(
                (bal_proj / ".aidlc" / "handoffs" / "H002-operator-to-orchestrator.md").is_file()
            )

            for bad_approver in ("auto", "verifier"):
                p_reject = run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(bal_proj),
                    "--to",
                    "completed",
                    "--approved-by",
                    bad_approver,
                )
                self.assertNotEqual(p_reject.returncode, 0)
                self.assertIn("operation_to_completed", p_reject.stderr)

            from _signoff_helper import record_test_signoff

            record_test_signoff(bal_proj, "operation_to_completed")
            p_done = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(bal_proj),
                "--to",
                "completed",
                "--approved-by",
                "human",
                "--notes",
                "Release checklist signed off.",
            )
            self.assertEqual(p_done.returncode, 0, p_done.stderr)
            bal_state = load_json(bal_proj / ".aidlc" / "state.json")
            self.assertEqual(bal_state["phase"], "completed")
            self.assertEqual(bal_state["gates"]["operation_to_completed"]["approved_by"], "human")

            # 2. Strict mode: requires human approval for operation -> completed
            strict_proj = Path(tmp) / "strict-app"
            strict_proj.mkdir()
            self._boot_to_operation(strict_proj, "strict")
            p_strict_auto = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(strict_proj),
                "--to",
                "completed",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_strict_auto.returncode, 0)
            record_test_signoff(strict_proj, "operation_to_completed")
            p_strict_human = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(strict_proj),
                "--to",
                "completed",
                "--approved-by",
                "human",
            )
            self.assertEqual(p_strict_human.returncode, 0, p_strict_human.stderr)

            # 3. Autonomous mode: auto can advance operation -> completed when zero blockers
            auto_proj = Path(tmp) / "auto-app"
            auto_proj.mkdir()
            self._boot_to_operation(auto_proj, "autonomous")
            p_auto_done = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(auto_proj),
                "--to",
                "completed",
                "--approved-by",
                "auto",
            )
            self.assertEqual(p_auto_done.returncode, 0, p_auto_done.stderr)
            auto_state = load_json(auto_proj / ".aidlc" / "state.json")
            self.assertEqual(auto_state["phase"], "completed")

    def test_operation_blocked_handoff_and_blocked_unit_prevent_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Autonomous mode: BLOCKED operation handoff blocks auto completion until cleared by READY
            proj = Path(tmp) / "blocked-op-app"
            proj.mkdir()
            self._boot_to_operation(proj, "autonomous")

            p_blk = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                AGENT_NAME,
                "--to",
                "orchestrator",
                "--phase",
                "operation",
                "--status",
                "BLOCKED",
                "--skills",
                "release-operations",
                "--artifacts",
                ".aidlc/operation/release-checklist.md",
                "--summary",
                "Migration down-script missing; returning to Construction.",
            )
            self.assertEqual(p_blk.returncode, 0, p_blk.stderr)

            p_auto_fail = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "completed",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_auto_fail.returncode, 0)
            self.assertIn("BLOCKED", p_auto_fail.stderr)

            # Recording a subsequent READY operation handoff clears the blocker for auto completion
            p_ready = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                AGENT_NAME,
                "--to",
                "orchestrator",
                "--phase",
                "operation",
                "--status",
                "READY",
                "--skills",
                "release-operations",
                "--artifacts",
                ".aidlc/operation/release-checklist.md",
                "--summary",
                "Rollback and down-migration verified.",
            )
            self.assertEqual(p_ready.returncode, 0, p_ready.stderr)
            p_auto_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "completed",
                "--approved-by",
                "auto",
            )
            self.assertEqual(p_auto_ok.returncode, 0, p_auto_ok.stderr)

            # 2. A blocked unit in operation blocks completion even with human approver
            unit_blk_proj = Path(tmp) / "blocked-unit-op"
            unit_blk_proj.mkdir()
            self._boot_to_operation(unit_blk_proj, "balanced")
            run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(unit_blk_proj),
                "--id",
                "U9",
                "--title",
                "Regression fix",
                "--owner",
                "developer",
                "--files",
                "src/app.py",
            )
            run_script(
                "scripts/state.py",
                "update-unit",
                "--project",
                str(unit_blk_proj),
                "--id",
                "U9",
                "--status",
                "blocked",
                "--notes",
                "Failing smoke check",
            )
            p_human_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(unit_blk_proj),
                "--to",
                "completed",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_human_blk.returncode, 0)
            self.assertIn("blocked units", p_human_blk.stderr.lower())

    def test_gate_guard_in_operation_and_completed_phases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "op-hook-app"
            proj.mkdir()
            self._boot_to_operation(proj, "balanced")

            # SessionStart in operation reports Phase: operation
            p_start = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj)}),
            )
            self.assertEqual(p_start.returncode, 0)
            msg = json.loads(p_start.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Phase: operation", msg)

            # PreToolUse allows .aidlc/operation/ and documentation files in operation phase
            for target_rel in (
                ".aidlc/operation/release-checklist.md",
                ".aidlc/operation/postmortem-2026-11-29.md",
                "README.md",
                "docs/architecture.md",
                "CHANGELOG.md",
            ):
                p_edit = run_script(
                    "scripts/hooks/gate_guard.py",
                    stdin_text=json.dumps(
                        {
                            "hookEventName": "PreToolUse",
                            "cwd": str(proj),
                            "toolCall": {
                                "id": "op1",
                                "name": "write_file",
                                "args": {"Path": str(proj / target_rel)},
                            },
                        }
                    ),
                )
                self.assertEqual(p_edit.returncode, 0)
                self.assertEqual(json.loads(p_edit.stdout), {}, target_rel)

            # PreToolUse guards production source and test edits during operation phase
            for forbidden_rel in ("src/app.py", "tests/test_app.py"):
                p_ask = run_script(
                    "scripts/hooks/gate_guard.py",
                    stdin_text=json.dumps(
                        {
                            "hookEventName": "PreToolUse",
                            "cwd": str(proj),
                            "toolCall": {
                                "id": "op2",
                                "name": "edit_file",
                                "args": {"Path": str(proj / forbidden_rel)},
                            },
                        }
                    ),
                )
                self.assertEqual(p_ask.returncode, 0)
                out_ask = json.loads(p_ask.stdout)
                self.assertEqual(out_ask.get("decision"), "ask", forbidden_rel)
                self.assertIn("Operation", out_ask.get("reason", ""))

            # Once completed, SessionStart injects nothing ({})
            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "operation_to_completed")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "completed",
                "--approved-by",
                "human",
            )
            p_after = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj)}),
            )
            self.assertEqual(p_after.returncode, 0)
            self.assertEqual(json.loads(p_after.stdout), {})


class TestOperatorCrossPlatformInstallAndValidation(unittest.TestCase):
    def test_claude_code_export_translates_operator_tools_without_agent_spawner(self) -> None:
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
            exported = dst / "agents" / "operator.md"
            self.assertTrue(exported.is_file())
            fm, body = split_agent_doc(exported)
            self.assertEqual(fm["name"], AGENT_NAME)
            self.assertEqual(
                fm["tools"],
                ["Bash", "Edit", "Glob", "Grep", "Read", "WebSearch", "Write"],
            )
            self.assertNotIn("Agent", fm["tools"], "operator cannot spawn child subagents")
            self.assertNotIn("AskUserQuestion", fm["tools"])
            self.assertIn("## Core Responsibilities", body)
            for skill in REQUIRED_SKILLS:
                self.assertTrue((dst / "skills" / skill / "SKILL.md").is_file())

    def test_antigravity_export_includes_operator(self) -> None:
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
            self.assertTrue((ag_dst / "agent-skills" / "agents" / "operator.md").is_file())

    def test_disabled_operator_is_skipped_by_enabled_agent_exporters(self) -> None:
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
            self.assertFalse((dst / "agents" / "operator.md").exists())

    def test_validator_catches_operator_drift_and_invalid_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            op_path = repo / "agents" / "operator.md"
            original = op_path.read_text(encoding="utf-8")

            # 1. Manual edit to frontmatter causes config drift error
            op_path.write_text(original.replace("model: inherit", "model: flash", 1), encoding="utf-8")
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
            op_path.write_text(stripped, encoding="utf-8")
            rep_markers = validate.run_validation(repo)
            self.assertGreater(rep_markers.error_count, 0)
            self.assertTrue(any("tuning markers" in f["message"].lower() for f in rep_markers.findings))


class TestOperatorPipelineWiring(unittest.TestCase):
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
        cls.operator_calls = [
            n
            for n in cls.agent_calls
            if any(
                k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                for k in n.keywords
            )
        ]

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_pipeline_has_dedicated_operator_call_with_structured_schema(self) -> None:
        self.assertEqual(len(self.operator_calls), 1)
        op_call = self.operator_calls[0]
        schema = self._kw(op_call, "schema")
        self.assertIsInstance(schema, ast.Name)
        self.assertEqual(schema.id, "OPERATION_RESULT_SCHEMA")

        ws = self._kw(op_call, "workspace")
        self.assertIsInstance(ws, ast.Constant)
        self.assertEqual(ws.value, "inherit")

    def test_operation_result_schema_contract(self) -> None:
        op_schema = self.schemas["OPERATION_RESULT_SCHEMA"]
        self.assertEqual(
            set(op_schema["required"]),
            {
                "release_ready",
                "checklist_path",
                "verification_evidence",
                "docs_updated",
                "rollback_plan",
                "pr_summary",
                "blockers",
            },
        )
        self.assertEqual(op_schema["properties"]["release_ready"]["type"], "boolean")
        self.assertEqual(op_schema["properties"]["checklist_path"]["type"], "string")
        self.assertEqual(op_schema["properties"]["docs_updated"]["type"], "array")
        self.assertEqual(op_schema["properties"]["rollback_plan"]["type"], "array")
        self.assertEqual(op_schema["properties"]["blockers"]["type"], "array")

    def test_operator_prompt_enforces_skills_template_and_operation_guardrails(self) -> None:
        op_call = self.operator_calls[0]
        prompt_src = ast.unparse(self._kw(op_call, "prompt"))
        for token in (
            "skills/release-operations/SKILL.md",
            "skills/technical-documentation/SKILL.md",
            "skills/git-pr-workflow/SKILL.md",
            "skills/workflow/assets/release-checklist-template.md",
            ".aidlc/operation/release-checklist.md",
            "business_rules_block",
            "all_approved",
            "dev_results",
            "alignment_ledger",
            "reviews",
            "never modify production source code or tests",
            "release_ready=False",
        ):
            self.assertIn(token, prompt_src)

    def test_pipeline_clamps_release_ready_false_when_reviews_not_approved(self) -> None:
        self.assertIn('if not all_approved and op_report.get("release_ready"):', self.source)
        self.assertIn('op_report["release_ready"] = False', self.source)


if __name__ == "__main__":
    unittest.main()
