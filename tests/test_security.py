#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `security` agent.

Covers:
1. Frontmatter & config/schema/defaults parity (`agents/security.md`, `config/*.json`)
2. Tool permissions & least-privilege read-only audit boundary (non-spawner, no write/edit)
3. Bound skills (`security-audit`, `code-review`), OWASP checklist, and Markdown path integrity
4. Persona body responsibilities, read-only/secret-redaction, multi-phase workflows & escalation
5. Managed tuning block, context-rotation policy, and `scripts/tune.py` CLI lifecycle
6. Multi-phase `scripts/state.py` gate enforcement (Inception, Construction, Operation)
7. Cross-platform installer export (`scripts/install.py`) & validator sensitivity (`scripts/validate.py`)
8. `workflows/pipeline.py` AST, `REVIEW_RESULT_SCHEMA`, `run_security`, and prompt guardrails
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

AGENT_NAME = "security"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
# ADR-007: Antigravity runtime fields live in the generated harness file + overlay (D4).
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
SCHEMA_FILE = REPO_ROOT / "config" / "config.schema.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

# Security is a strictly read-only, non-spawner specialist spanning all phases:
# it may search web advisories and run read-only scanners, but must never edit files or spawn subagents.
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
    "search_web",
    "send_message",
}
REQUIRED_SKILLS = (
    "security-audit",
    "code-review",
)
COLLABORATORS = ("architect", "developer", "verifier", "operator", "orchestrator")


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


class SecurityTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc()
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.runtime = load_json(AG_OVERLAY_FILE)["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestSecurityFrontmatter(SecurityTestBase):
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

    def test_description_covers_threat_modeling_and_audits(self) -> None:
        desc = self.fm["description"]
        for term in ("threat modeling", "security audit", "architecture", "vulnerabilities", "findings"):
            self.assertIn(term, desc)

    def test_security_is_enabled_pro_phase_all_subagent(self) -> None:
        self.assertTrue(self.spec["enabled"])
        self.assertEqual(self.spec["phase"], "all")
        self.assertEqual(self.fm["model"], "pro")
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertFalse(self.fm["mainAgent"], "security runs as an independent subagent specialist")
        self.assertTrue(self.fm["subagent"])

    def test_defaults_contain_security_with_same_contract(self) -> None:
        defaults = load_json(DEFAULTS_FILE)["agents"]
        self.assertIn(AGENT_NAME, defaults)
        d = defaults[AGENT_NAME]
        for key in ("phase", "description", "model", "tools", "skills", "can_spawn_subagents", "max_subagents"):
            self.assertEqual(d[key], self.spec[key], f"defaults.json drift on '{key}'")


class TestSecurityTools(SecurityTestBase):
    def test_all_tools_are_valid_and_unique(self) -> None:
        tools = self.fm["tools"]
        self.assertEqual(len(tools), len(set(tools)), "duplicate tools")
        self.assertFalse(set(tools) - VALID_ANTIGRAVITY_TOOLS_SET)

    def test_required_tools_present_and_read_only(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)

    def test_forbidden_tools_absent(self) -> None:
        self.assertFalse(
            FORBIDDEN_TOOLS & set(self.fm["tools"]),
            "security must not have write/edit, subagent-spawning, orchestration, swarm, schedule, or ask_question tools",
        )

    def test_dynamic_spawning_is_disabled(self) -> None:
        self.assertFalse(self.spec["can_spawn_subagents"])
        self.assertEqual(self.spec["max_subagents"], 0)
        for tool in ("define_subagent", "invoke_subagent", "manage_subagents"):
            self.assertNotIn(tool, self.fm["tools"])


class TestSecuritySkillsAndAssets(SecurityTestBase):
    def test_required_skills_are_bound(self) -> None:
        self.assertEqual(tuple(self.spec["skills"]), REQUIRED_SKILLS)

    def test_bound_skills_exist_with_valid_metadata(self) -> None:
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
                if skill == "security-audit":
                    self.assertEqual(meta.get("phase"), "all")
                elif isinstance(meta, dict) and "phase" in meta:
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

    def test_security_audit_skill_and_owasp_checklist_aligned(self) -> None:
        sa_text = (REPO_ROOT / "skills" / "security-audit" / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            "phase: all",
            "read-only and non-destructive",
            "never edit files",
            "live exploit payloads",
            "redact discovered secrets",
            "BR-*",
            "references/owasp-checklist.md",
            "skills/subagent-orchestration/references/handoff-protocol.md",
            "orchestration.max_review_rounds",
            "BLOCKED",
        ):
            self.assertIn(token, sa_text)

        owasp_path = REPO_ROOT / "skills" / "security-audit" / "references" / "owasp-checklist.md"
        self.assertTrue(owasp_path.is_file())
        owasp_text = owasp_path.read_text(encoding="utf-8")
        for token in (
            "Input Validation & Injection",
            "Authentication, Authorization & Sessions",
            "Secrets, Cryptography & Deserialization",
            "Supply Chain & Least Privilege",
            "resolve().relative_to",
        ):
            self.assertIn(token, owasp_text)


class TestSecurityBody(SecurityTestBase):
    def test_read_only_and_secret_redaction_boundary_comes_first(self) -> None:
        resp = self.body.index("## Core Responsibilities")
        first_item = self.body.index("1. ", resp)
        self.assertIn("Read-Only, Non-Destructive & Secret-Redaction Boundary", self.body[first_item : first_item + 120])
        for token in (
            "no `write_file` or `edit_file` tools",
            "Never mutate workspace files, git state, or dependencies via `run_command`",
            "live exploit payloads",
            "Redact Secrets",
            "never** copy raw secrets, tokens, private keys, or PII",
        ):
            self.assertIn(token, self.body)

    def test_all_three_phases_covered_in_body(self) -> None:
        for token in (
            "phase: all",
            "**Inception (`architect`)**",
            ".aidlc/inception/design.md",
            "STRIDE-lite",
            "**Construction (`developer` + `verifier`)**",
            "`BR-*`/`FR-*`/`NFR-*`",
            "**Operation (`operator`)**",
            "zero secret leakage",
        ):
            self.assertIn(token, self.body)

    def test_scanners_manual_verification_and_escalation_documented(self) -> None:
        for token in (
            "Manually verify every scanner alert",
            "`commands_run`",
            "`search_web`",
            "skills/subagent-orchestration/references/handoff-protocol.md",
            "`CHANGES_REQUESTED`",
            "`APPROVED`",
            "`BLOCKED`",
            "orchestration.max_review_rounds",
            "invalidates `.aidlc/inception/design.md`",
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


class TestSecurityTuningAndCLI(SecurityTestBase):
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
        spec["model"] = "inherit"
        spec["custom_instructions"] = ["Require SBOM vulnerability scan on every release."]
        rendered = _render.render_core_agent_document(AGENT_NAME, spec, cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertEqual(fm["model"], "inherit")
        self.assertIn("1. Require SBOM vulnerability scan on every release.", managed_block(body))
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
            original_sec = (repo / "agents" / "security.md").read_text(encoding="utf-8")

            p_tune = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "inherit",
                "--instruction",
                "Check all lockfiles for unpinned dependencies.",
                cwd=repo,
            )
            self.assertEqual(p_tune.returncode, 0, p_tune.stderr)

            fm, body = split_agent_doc(repo / "agents" / "security.md")
            self.assertEqual(fm["model"], "inherit")
            self.assertIn(
                "Check all lockfiles for unpinned dependencies.",
                managed_block(body),
            )

            report = validate.run_validation(repo)
            self.assertEqual(report.error_count, 0, report.findings)

            # Invalid tool on security is rejected cleanly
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
                (repo / "agents" / "security.md").read_text(encoding="utf-8"),
                original_sec,
            )


class TestSecurityMultiPhaseGateLifecycle(unittest.TestCase):
    def _init_in_inception(self, proj: Path, mode: str = "autonomous") -> None:
        p_init = run_script(
            "scripts/state.py",
            "init",
            "--project",
            str(proj),
            "--title",
            f"Security Multi-Phase ({mode})",
            "--depth",
            "deep",
            "--mode",
            mode,
        )
        self.assertEqual(p_init.returncode, 0, p_init.stderr)

    def test_inception_security_handoff_blocks_auto_until_approved_or_human(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "sec-inception"
            proj.mkdir()
            self._init_in_inception(proj, mode="autonomous")

            # Unresolved security CHANGES_REQUESTED in inception blocks auto advancement
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "security",
                    "--to",
                    "architect",
                    "--phase",
                    "inception",
                    "--status",
                    "CHANGES_REQUESTED",
                    "--skills",
                    "security-audit",
                    "--summary",
                    "HIGH: missing authz boundary in design.md.",
                ).returncode,
                0,
            )
            p_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_blk.returncode, 0)
            self.assertIn("inception_to_construction", p_blk.stderr)
            self.assertIn("security[all]", p_blk.stderr)

            # Clearing with security APPROVED allows auto advancement
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "security",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "inception",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "security-audit",
                    "--summary",
                    "Threat model signed off.",
                ).returncode,
                0,
            )
            p_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            self.assertEqual(load_json(proj / ".aidlc" / "state.json")["phase"], "construction")

            # Human override can advance an unresolved inception security BLOCKED finding
            proj_h = Path(tmp) / "sec-inception-human"
            proj_h.mkdir()
            self._init_in_inception(proj_h, mode="autonomous")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj_h),
                    "--from",
                    "security",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "inception",
                    "--status",
                    "BLOCKED",
                    "--skills",
                    "security-audit",
                    "--summary",
                    "CRITICAL: accepted risk requires human waiver.",
                ).returncode,
                0,
            )
            from _signoff_helper import record_test_signoff

            record_test_signoff(proj_h, "inception_to_construction")
            p_human = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj_h),
                "--to",
                "construction",
                "--approved-by",
                "human",
                "--notes",
                "Explicit human risk acceptance.",
            )
            self.assertEqual(p_human.returncode, 0, p_human.stderr)

    def test_construction_and_operation_security_handoffs_block_until_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "sec-all-phases"
            proj.mkdir()
            self._init_in_inception(proj, mode="autonomous")
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "construction",
                    "--approved-by",
                    "auto",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "register-unit",
                    "--project",
                    str(proj),
                    "--id",
                    "U1",
                    "--title",
                    "Auth token handler",
                    "--owner",
                    "developer",
                    "--files",
                    "src/auth.py,tests/test_auth.py",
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
                    "U1",
                    "--status",
                    "approved",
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
                    "Functional tests and unit scope approved by verifier.",
                ).returncode,
                0,
            )

            # Construction security CHANGES_REQUESTED blocks verifier advancement
            self.assertEqual(
                run_script(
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
                    "HIGH: non-constant-time token check.",
                ).returncode,
                0,
            )
            p_con_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_con_blk.returncode, 0)
            self.assertIn("security[U1]", p_con_blk.stderr)

            self.assertEqual(
                run_script(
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
                    "--unit",
                    "U1",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "security-audit",
                    "--summary",
                    "hmac.compare_digest verified.",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "operation",
                    "--approved-by",
                    "verifier",
                ).returncode,
                0,
            )

            # Operation: security BLOCKED followed by operator READY still blocks auto completion
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "security",
                    "--to",
                    "operator",
                    "--phase",
                    "operation",
                    "--status",
                    "BLOCKED",
                    "--skills",
                    "security-audit",
                    "--summary",
                    "CRITICAL: debug token logged in release config.",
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
                    "operator",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "operation",
                    "--status",
                    "READY",
                    "--skills",
                    "release-operations",
                    "--summary",
                    "Checklist drafted.",
                ).returncode,
                0,
            )
            p_op_blk = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "completed",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_op_blk.returncode, 0)
            self.assertIn("operation_to_completed", p_op_blk.stderr)
            self.assertIn("security[all]", p_op_blk.stderr)

            # Clearing security in operation allows auto completion
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "record-handoff",
                    "--project",
                    str(proj),
                    "--from",
                    "security",
                    "--to",
                    "orchestrator",
                    "--phase",
                    "operation",
                    "--status",
                    "APPROVED",
                    "--skills",
                    "security-audit",
                    "--summary",
                    "Release config secret scan clean.",
                ).returncode,
                0,
            )
            p_op_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "completed",
                "--approved-by",
                "auto",
            )
            self.assertEqual(p_op_ok.returncode, 0, p_op_ok.stderr)
            self.assertEqual(load_json(proj / ".aidlc" / "state.json")["phase"], "completed")


class TestSecurityCrossPlatformInstallAndValidation(unittest.TestCase):
    def test_claude_code_export_translates_security_tools_without_write_or_spawner(self) -> None:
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
            exported = dst / "agents" / "security.md"
            self.assertTrue(exported.is_file())
            fm, body = split_agent_doc(exported)
            self.assertEqual(fm["name"], AGENT_NAME)
            self.assertEqual(fm["tools"], ["Bash", "Glob", "Grep", "Read", "WebSearch"])
            for forbidden in ("Write", "Edit", "Agent", "AskUserQuestion"):
                self.assertNotIn(forbidden, fm["tools"])
            self.assertIn("## Core Responsibilities", body)
            for skill in REQUIRED_SKILLS:
                self.assertTrue((dst / "skills" / skill / "SKILL.md").is_file())

    def test_antigravity_export_includes_security(self) -> None:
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
            self.assertTrue((ag_dst / "agent-skills" / "agents" / "security.md").is_file())

    def test_disabled_security_is_skipped_by_enabled_agent_exporters(self) -> None:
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
            self.assertFalse((dst / "agents" / "security.md").exists())

    def test_validator_catches_security_drift_and_invalid_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            sec_path = repo / "agents" / "security.md"
            original = sec_path.read_text(encoding="utf-8")

            # 1. Manual edit to frontmatter causes config drift error
            sec_path.write_text(original.replace("model: pro", "model: flash", 1), encoding="utf-8")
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
            sec_path.write_text(stripped, encoding="utf-8")
            rep_markers = validate.run_validation(repo)
            self.assertGreater(rep_markers.error_count, 0)
            self.assertTrue(any("tuning markers" in f["message"].lower() for f in rep_markers.findings))


class TestSecurityPipelineWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = PIPELINE_FILE.read_text(encoding="utf-8")
        cls.tree = compile(
            cls.source,
            str(PIPELINE_FILE),
            "exec",
            flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
        cls.agent_calls = [
            n
            for n in ast.walk(cls.tree)
            if isinstance(n, ast.Call)
            and any(k.arg == "type_name" and isinstance(k.value, ast.Constant) for k in n.keywords)
        ]
        cls.security_calls = [
            n
            for n in cls.agent_calls
            if any(
                k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                for k in n.keywords
            )
        ]

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_pipeline_has_dedicated_security_call_guarded_by_run_security(self) -> None:
        self.assertEqual(len(self.security_calls), 1)
        sec_call = self.security_calls[0]
        schema = self._kw(sec_call, "schema")
        self.assertIsInstance(schema, ast.Name)
        self.assertEqual(schema.id, "REVIEW_RESULT_SCHEMA")

        ws = self._kw(sec_call, "workspace")
        self.assertIsInstance(ws, ast.Constant)
        self.assertEqual(ws.value, "inherit")
        self.assertIn("if run_security:", self.source)

    def test_security_prompt_enforces_owasp_read_only_and_secret_redaction(self) -> None:
        sec_call = self.security_calls[0]
        prompt_src = ast.unparse(self._kw(sec_call, "prompt"))
        for token in (
            "skills/security-audit/SKILL.md",
            "skills/security-audit/references/owasp-checklist.md",
            "skills/code-review/SKILL.md",
            "business_rules_block",
            "git diff",
            "read-only and non-destructive",
            "live exploit payloads",
            "Redact any discovered secrets",
            "eliminate false positives",
            "commands_run",
            "verification_evidence",
            "file:line",
        ):
            self.assertIn(token, prompt_src)


if __name__ == "__main__":
    unittest.main()
