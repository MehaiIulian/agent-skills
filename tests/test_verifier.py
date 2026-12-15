#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `verifier` agent.

Covers:
1. Frontmatter & config/schema/defaults parity (`agents/verifier.md`, `config/*.json`)
2. Tool permissions & least-privilege read-only verification boundary (non-spawner, no write/edit)
3. Bound skills, checklist, templates, and Markdown path integrity
4. Persona body responsibilities, read-only diagnosis, Handoff Envelope & collaborator wiring
5. Managed tuning block, context-rotation policy, and `scripts/tune.py` CLI lifecycle
6. Construction gate enforcement on unresolved reviewer handoffs (`scripts/state.py`)
7. Cross-platform installer export (`scripts/install.py`) & validator sensitivity (`scripts/validate.py`)
8. `workflows/pipeline.py` AST, `REVIEW_RESULT_SCHEMA`, and Verifier prompt guardrails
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

AGENT_NAME = "verifier"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
# ADR-007: Antigravity runtime fields live in the generated harness file + overlay (D4).
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
SCHEMA_FILE = REPO_ROOT / "config" / "config.schema.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

# Verifier is a strictly read-only, non-spawner Construction quality gate:
# no file writing/editing, no child subagent spawning, no top-level orchestration, swarm, or schedule.
FORBIDDEN_TOOLS = {
    "write_file",
    "edit_file",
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
    "run_command",
    "manage_task",
    "send_message",
}
REQUIRED_SKILLS = (
    "code-review",
    "systematic-debugging",
)
COLLABORATORS = ("developer", "orchestrator", "security")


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


class VerifierTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc()
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.runtime = load_json(AG_OVERLAY_FILE)["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestVerifierFrontmatter(VerifierTestBase):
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

    def test_description_covers_core_verdicts_and_independence(self) -> None:
        desc = self.fm["description"]
        for term in ("Independent", "verifier", "APPROVED", "CHANGES_REQUESTED", "without modifying"):
            self.assertIn(term, desc)

    def test_verifier_is_enabled_construction_subagent_only(self) -> None:
        self.assertTrue(self.spec["enabled"])
        self.assertEqual(self.spec["phase"], "construction")
        self.assertEqual(self.fm["model"], "inherit")
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertFalse(self.fm["mainAgent"], "verifier runs as an independent subagent gate")
        self.assertTrue(self.fm["subagent"])

    def test_defaults_contain_verifier_with_same_contract(self) -> None:
        defaults = load_json(DEFAULTS_FILE)["agents"]
        self.assertIn(AGENT_NAME, defaults)
        d = defaults[AGENT_NAME]
        for key in ("phase", "description", "model", "tools", "skills", "can_spawn_subagents", "max_subagents"):
            self.assertEqual(d[key], self.spec[key], f"defaults.json drift on '{key}'")


class TestVerifierTools(VerifierTestBase):
    def test_all_tools_are_valid_and_unique(self) -> None:
        tools = self.fm["tools"]
        self.assertEqual(len(tools), len(set(tools)), "duplicate tools")
        self.assertFalse(set(tools) - VALID_ANTIGRAVITY_TOOLS_SET)

    def test_required_tools_present_and_read_only(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)

    def test_forbidden_tools_absent(self) -> None:
        self.assertFalse(
            FORBIDDEN_TOOLS & set(self.fm["tools"]),
            "verifier must not have write/edit, subagent-spawning, orchestration, swarm, schedule, or ask_question tools",
        )

    def test_dynamic_spawning_is_disabled(self) -> None:
        self.assertFalse(self.spec["can_spawn_subagents"])
        self.assertEqual(self.spec["max_subagents"], 0)
        for tool in ("define_subagent", "invoke_subagent", "manage_subagents"):
            self.assertNotIn(tool, self.fm["tools"])


class TestVerifierSkillsAndAssets(VerifierTestBase):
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

    def test_code_review_skill_checklist_and_template_align_with_read_only_verifier(self) -> None:
        cr_text = (REPO_ROOT / "skills" / "code-review" / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            "BR-*",
            "FR-*",
            "NFR-*",
            "Never edit files or run mutating commands",
            "git status",
            "skills/subagent-orchestration/references/handoff-protocol.md",
            "orchestration.max_review_rounds",
            "skills/workflow/assets/verification-report-template.md",
            "so `orchestrator` persists `.aidlc/construction/verification-report.md`",
        ):
            self.assertIn(token, cr_text)

        chk_text = (
            REPO_ROOT / "skills" / "code-review" / "references" / "review-checklist.md"
        ).read_text(encoding="utf-8")
        self.assertIn("`BR-*`, `FR-*`, and `NFR-*`", chk_text)
        self.assertIn("`git status` and `git diff` are clean", chk_text)

        tpl_path = REPO_ROOT / "skills" / "workflow" / "assets" / "verification-report-template.md"
        self.assertTrue(tpl_path.is_file())
        tpl_text = tpl_path.read_text(encoding="utf-8")
        for token in (
            "Reviewer**: `verifier`",
            "APPROVED | CHANGES_REQUESTED",
            "CRITICAL",
            "`BR-1`",
            "`FR-1`",
            "`NFR-1`",
        ):
            self.assertIn(token, tpl_text)

    def test_workflow_skill_aligns_with_read_only_verifier_handoff(self) -> None:
        wf_text = (REPO_ROOT / "skills" / "workflow" / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            "code-review",
            "read-only",
            "for `orchestrator` to persist to `<project>/.aidlc/construction/verification-report.md`",
        ):
            self.assertIn(token, wf_text)


class TestVerifierBody(VerifierTestBase):
    def test_read_only_verification_boundary_comes_first(self) -> None:
        resp = self.body.index("## Core Responsibilities")
        first_item = self.body.index("1. ", resp)
        self.assertIn("Read-Only Verification Boundary", self.body[first_item : first_item + 120])
        for token in (
            "no `write_file` or `edit_file` tools",
            "Never mutate workspace files, snapshots, or git state via `run_command`",
            "`--fix`",
            "`--update-snapshots`",
            "skills/workflow/assets/verification-report-template.md",
            "so `orchestrator` persists `.aidlc/construction/verification-report.md`",
        ):
            self.assertIn(token, self.body)

    def test_spec_traceability_and_fresh_check_execution_documented(self) -> None:
        for token in (
            "skills/code-review/SKILL.md",
            "skills/code-review/references/review-checklist.md",
            "`BR-*`, `FR-*`, and `NFR-*`",
            "unit file-ownership boundaries",
            "**after** the author's latest commit",
            "skipped tests, weakened assertions, or tautological mocks",
            "skills/systematic-debugging/SKILL.md",
            "Steps 1–3 only",
        ):
            self.assertIn(token, self.body)

    def test_handoff_envelope_peer_loop_and_escalation_documented(self) -> None:
        for token in (
            "skills/subagent-orchestration/references/handoff-protocol.md",
            "`CHANGES_REQUESTED`",
            "`APPROVED`",
            "`BLOCKED`",
            "orchestration.max_review_rounds",
            "`CRITICAL`/`HIGH`",
            "`file:line`",
        ):
            self.assertIn(token, self.body)

    def test_state_hygiene_and_context_rotation_documented(self) -> None:
        for token in (
            "scripts/state.py record-handoff",
            "never modify `.aidlc/state.json` on isolated `share` branches",
            "Never** run `scripts/state.py advance`",
            "can_spawn_subagents: false",
            "~50%",
            "`>= 25`",
            "`<= 1,500`",
        ):
            self.assertIn(token, self.body)

    def test_collaborators_exist_and_are_enabled(self) -> None:
        for peer in COLLABORATORS:
            with self.subTest(peer=peer):
                self.assertIn(f"`{peer}`", self.body)
                self.assertIn(peer, self.cfg["agents"])
                self.assertTrue(self.cfg["agents"][peer]["enabled"])
                self.assertTrue((REPO_ROOT / "agents" / f"{peer}.md").is_file())


class TestVerifierTuningAndCLI(VerifierTestBase):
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
        spec["custom_instructions"] = ["Require mutation score >= 80% on core units."]
        rendered = _render.render_core_agent_document(AGENT_NAME, spec, cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertEqual(fm["model"], "pro")
        self.assertIn("1. Require mutation score >= 80% on core units.", managed_block(body))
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
            original_ver = (repo / "agents" / "verifier.md").read_text(encoding="utf-8")

            p_tune = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "pro",
                "--instruction",
                "Check all FR/BR traceability rows before APPROVED.",
                cwd=repo,
            )
            self.assertEqual(p_tune.returncode, 0, p_tune.stderr)

            fm, body = split_agent_doc(repo / "agents" / "verifier.md")
            self.assertEqual(fm["model"], "pro")
            self.assertIn(
                "Check all FR/BR traceability rows before APPROVED.",
                managed_block(body),
            )

            report = validate.run_validation(repo)
            self.assertEqual(report.error_count, 0, report.findings)

            # Invalid tool on verifier is rejected cleanly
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
                (repo / "agents" / "verifier.md").read_text(encoding="utf-8"),
                original_ver,
            )


class TestVerifierConstructionGateLifecycle(unittest.TestCase):
    def _boot_to_construction_with_unit(self, proj: Path, mode: str = "balanced") -> None:
        p_init = run_script(
            "scripts/state.py",
            "init",
            "--project",
            str(proj),
            "--title",
            f"Verifier Gate ({mode})",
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
            "Core unit",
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

    def test_unresolved_verifier_and_security_handoffs_block_construction_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Verifier CHANGES_REQUESTED blocks verifier/auto advancement until unit APPROVED clears it
            proj = Path(tmp) / "verifier-loop"
            proj.mkdir()
            self._boot_to_construction_with_unit(proj, mode="balanced")

            p_req = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                "verifier",
                "--to",
                "developer",
                "--phase",
                "construction",
                "--unit",
                "U1",
                "--status",
                "CHANGES_REQUESTED",
                "--skills",
                "code-review",
                "--summary",
                "HIGH: missing BR-1 validation test.",
            )
            self.assertEqual(p_req.returncode, 0, p_req.stderr)

            p_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_blk.returncode, 0)
            self.assertIn("unresolved reviewer handoff", p_blk.stderr.lower())
            self.assertIn("verifier[U1]", p_blk.stderr)

            # Security CHANGES_REQUESTED also blocks until cleared
            p_sec = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                "security",
                "--to",
                "developer",
                "--phase",
                "construction",
                "--unit",
                "U1",
                "--status",
                "CHANGES_REQUESTED",
                "--skills",
                "security-audit",
                "--summary",
                "HIGH: missing path containment check.",
            )
            self.assertEqual(p_sec.returncode, 0, p_sec.stderr)

            # Clearing only verifier still leaves security unresolved
            p_v_ok = run_script(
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
                "All unit checks pass.",
            )
            self.assertEqual(p_v_ok.returncode, 0, p_v_ok.stderr)

            p_still_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_still_blk.returncode, 0)
            self.assertIn("security[U1]", p_still_blk.stderr)
            self.assertNotIn("verifier[U1]", p_still_blk.stderr)

            # Phase-wide security APPROVED (empty --unit) clears security[U1]
            p_sec_ok = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                "security",
                "--to",
                "orchestrator",
                "--phase",
                "construction",
                "--status",
                "APPROVED",
                "--skills",
                "security-audit",
                "--summary",
                "Path containment verified.",
            )
            self.assertEqual(p_sec_ok.returncode, 0, p_sec_ok.stderr)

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
            self.assertEqual(load_json(proj / ".aidlc" / "state.json")["phase"], "operation")

    def test_blocked_verifier_handoff_blocks_autonomous_until_human_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "verifier-blocked"
            proj.mkdir()
            self._boot_to_construction_with_unit(proj, mode="autonomous")

            p_blk = run_script(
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
                "BLOCKED",
                "--skills",
                "code-review",
                "--summary",
                "Exceeded max_review_rounds (3).",
            )
            self.assertEqual(p_blk.returncode, 0, p_blk.stderr)

            p_auto = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_auto.returncode, 0)
            self.assertIn("requires approval by", p_auto.stderr.lower())

            p_fail = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_fail.returncode, 0)
            self.assertIn("unresolved reviewer handoff", p_fail.stderr.lower())

            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "construction_to_operation")
            p_human = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "human",
                "--notes",
                "Explicit human override after review.",
            )
            self.assertEqual(p_human.returncode, 0, p_human.stderr)

    def test_strict_mode_requires_human_approval_for_construction_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "verifier-strict"
            proj.mkdir()
            self._boot_to_construction_with_unit(proj, mode="strict")

            p_fail = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_fail.returncode, 0)
            self.assertIn("requires approval by ['human']", p_fail.stderr)

            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "construction_to_operation")
            p_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "human",
                "--notes",
                "Strict mode human gate approval.",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            self.assertEqual(load_json(proj / ".aidlc" / "state.json")["phase"], "operation")

    def test_multi_unit_and_phase_wide_reviewer_handoff_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "verifier-multi-unit"
            proj.mkdir()
            self._boot_to_construction_with_unit(proj, mode="balanced")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "register-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U2",
                    "--title",
                    "Secondary unit",
                    "--owner",
                    "developer",
                    "--files",
                    "src/extra.py,tests/test_extra.py",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "update-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U2",
                    "--status",
                    "approved",
                ).returncode,
                0,
            )

            for uid in ("U1", "U2"):
                self.assertEqual(
                    run_script(
                        "scripts/state.py",
                        "record-handoff",
                        "--project",
                        str(proj),
                        "--from",
                        "verifier",
                        "--to",
                        "developer",
                        "--phase",
                        "construction",
                        "--unit",
                        uid,
                        "--status",
                        "CHANGES_REQUESTED",
                        "--skills",
                        "code-review",
                        "--summary",
                        f"Missing test coverage for {uid}.",
                    ).returncode,
                    0,
                )

            # Approving U1 only clears U1; U2 must still block
            self.assertEqual(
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
                    "U1 verified.",
                ).returncode,
                0,
            )
            p_u2_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_u2_blk.returncode, 0)
            self.assertIn("verifier[U2]", p_u2_blk.stderr)
            self.assertNotIn("verifier[U1]", p_u2_blk.stderr)

            # Approve U2, then record phase-wide CHANGES_REQUESTED (unit="")
            self.assertEqual(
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
                    "U2",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "code-review",
                    "--summary",
                    "U2 verified.",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "verifier",
                    "--to",
                    "developer",
                    "--phase",
                    "construction",
                    "--status",
                    "CHANGES_REQUESTED",
                    "--skills",
                    "code-review",
                    "--summary",
                    "Cross-unit integration check failed.",
                ).returncode,
                0,
            )
            # Unit-only approval for U1 must NOT clear phase-wide verifier[all]
            self.assertEqual(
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
                    "U1 re-verified.",
                ).returncode,
                0,
            )
            p_all_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_all_blk.returncode, 0)
            self.assertIn("verifier[all]", p_all_blk.stderr)

            # Phase-wide APPROVED clears verifier[all]
            self.assertEqual(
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
                    "--status",
                    "APPROVED",
                    "--skills",
                    "code-review",
                    "--summary",
                    "Full suite verified.",
                ).returncode,
                0,
            )
            p_pass = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertEqual(p_pass.returncode, 0, p_pass.stderr)


class TestVerifierCrossPlatformInstallAndValidation(unittest.TestCase):
    def test_claude_code_export_translates_verifier_as_read_only_non_spawner(self) -> None:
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
            exported = dst / "agents" / "verifier.md"
            self.assertTrue(exported.is_file())
            fm, body = split_agent_doc(exported)
            self.assertEqual(fm["name"], AGENT_NAME)
            self.assertEqual(fm["tools"], ["Bash", "Glob", "Grep", "Read"])
            for forbidden in ("Write", "Edit", "Agent", "AskUserQuestion"):
                self.assertNotIn(forbidden, fm["tools"])
            self.assertIn("## Core Responsibilities", body)
            for skill in REQUIRED_SKILLS:
                self.assertTrue((dst / "skills" / skill / "SKILL.md").is_file())

    def test_antigravity_export_includes_verifier(self) -> None:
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
            self.assertTrue((ag_dst / "agent-skills" / "agents" / "verifier.md").is_file())

    def test_validator_catches_verifier_drift_and_invalid_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            ver_path = repo / "agents" / "verifier.md"
            original = ver_path.read_text(encoding="utf-8")

            # 1. Manual edit to frontmatter causes config drift error
            ver_path.write_text(original.replace("model: inherit", "model: flash", 1), encoding="utf-8")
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
            ver_path.write_text(stripped, encoding="utf-8")
            rep_markers = validate.run_validation(repo)
            self.assertGreater(rep_markers.error_count, 0)
            self.assertTrue(any("tuning markers" in f["message"].lower() for f in rep_markers.findings))

    def test_disabled_verifier_is_skipped_by_enabled_agent_exporters(self) -> None:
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
            self.assertFalse((dst / "agents" / "verifier.md").exists())


class TestVerifierPipelineWiring(unittest.TestCase):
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
        cls.verifier_calls = [
            n
            for n in cls.agent_calls
            if any(
                k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                for k in n.keywords
            )
        ]

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_pipeline_has_dedicated_verifier_call_with_review_schema(self) -> None:
        self.assertEqual(len(self.verifier_calls), 1)
        ver_call = self.verifier_calls[0]
        schema = self._kw(ver_call, "schema")
        self.assertIsInstance(schema, ast.Name)
        self.assertEqual(schema.id, "REVIEW_RESULT_SCHEMA")

        ws = self._kw(ver_call, "workspace")
        self.assertIsInstance(ws, ast.Constant)
        self.assertEqual(ws.value, "inherit")

    def test_review_result_schema_contract(self) -> None:
        rev_schema = self.schemas["REVIEW_RESULT_SCHEMA"]
        self.assertEqual(
            set(rev_schema["required"]),
            {
                "approved",
                "findings",
                "commands_run",
                "verification_evidence",
                "summary",
            },
        )
        self.assertEqual(rev_schema["properties"]["approved"]["type"], "boolean")
        self.assertEqual(rev_schema["properties"]["findings"]["type"], "array")
        self.assertEqual(rev_schema["properties"]["commands_run"]["type"], "array")
        self.assertEqual(rev_schema["properties"]["verification_evidence"]["type"], "string")
        self.assertEqual(rev_schema["properties"]["summary"]["type"], "string")

    def test_verifier_prompt_enforces_read_only_skills_and_evidence(self) -> None:
        ver_call = self.verifier_calls[0]
        prompt_src = ast.unparse(self._kw(ver_call, "prompt"))
        for token in (
            "skills/code-review/SKILL.md",
            "skills/code-review/references/review-checklist.md",
            "skills/systematic-debugging/SKILL.md",
            "business_rules_block",
            "FR-*/NFR-*",
            "read-only",
            "git status",
            "commands_run",
            "verification_evidence",
            "file:line",
        ):
            self.assertIn(token, prompt_src)

    def test_pipeline_review_loop_and_rollback_safeguard_wiring(self) -> None:
        for token in (
            'while any(not r["approved"] for r in reviews) and round_num <= max_review_rounds:',
            'all_approved = (not integration_blockers) and all(r["approved"] for r in reviews)',
            "if not all_approved and rollback_on_failure:",
        ):
            self.assertIn(token, self.source)


if __name__ == "__main__":
    unittest.main()
