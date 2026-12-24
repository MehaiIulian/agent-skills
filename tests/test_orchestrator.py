#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `orchestrator` agent.

Covers:
1. Frontmatter & config/schema/defaults parity (`agents/orchestrator.md`, `config/*.json`)
2. Tool permissions & full coordination allowlist (without `schedule`)
3. Bound skills, references, and Markdown path integrity
4. Persona body responsibilities: conductor-only boundary, branch integration, rollback + user review, collaborators
5. Managed tuning block, context-rotation policy, and `scripts/tune.py` CLI lifecycle
6. Empty-units gate closure, `state.py rollback` (including real git revert & conflict abort), `ack-rollback`, and `gate_guard.py` hook enforcement
7. Cross-platform installer export (`scripts/install.py`) & validator sensitivity (`scripts/validate.py`)
8. `workflows/pipeline.py` AST, `INTEGRATION_RESULT_SCHEMA`, `ROLLBACK_RESULT_SCHEMA`, and orchestrator prompt guardrails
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

AGENT_NAME = "orchestrator"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
# ADR-007: Antigravity runtime fields live in the generated harness file + overlay (D4).
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
SCHEMA_FILE = REPO_ROOT / "config" / "config.schema.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

# `swarm` is unregistered for plugin subagents (only available when /swarm is active),
# so listing it in frontmatter breaks spawning `orchestrator`.
FORBIDDEN_TOOLS = {"schedule", "swarm"}
REQUIRED_TOOLS = {
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "manage_task",
    "search_web",
    "ask_question",
    "define_subagent",
    "invoke_subagent",
    "send_message",
    "manage_subagents",
    "run_workflow",
}
REQUIRED_SKILLS = (
    "workflow",
    "subagent-orchestration",
    "agent-tuning",
    "task-decomposition",
    "git-pr-workflow",
    "commit-message",
)
COLLABORATORS = ("researcher", "architect", "designer", "developer", "verifier", "security", "operator")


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


def run_git(cwd: Path, *git_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *git_args],
        cwd=str(cwd),
        env=H.git_env(),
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


class OrchestratorTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc()
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.runtime = load_json(AG_OVERLAY_FILE)["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestOrchestratorFrontmatter(OrchestratorTestBase):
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
        for term in ("orchestrator", "adaptive depth", ".aidlc/ state", "gates", "branch integration", "rollbacks", "swarm", "run_workflow"):
            self.assertIn(term, desc)

    def test_orchestrator_is_enabled_all_phase_agent_for_main_and_subagent(self) -> None:
        self.assertTrue(self.spec["enabled"])
        self.assertEqual(self.spec["phase"], "all")
        self.assertEqual(self.fm["model"], "inherit")
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertTrue(self.fm["mainAgent"], "users can select orchestrator directly")
        self.assertTrue(self.fm["subagent"], "pipeline invokes orchestrator as a subagent")

    def test_defaults_contain_orchestrator_with_same_contract(self) -> None:
        defaults = load_json(DEFAULTS_FILE)["agents"]
        self.assertIn(AGENT_NAME, defaults)
        d = defaults[AGENT_NAME]
        for key in ("phase", "description", "model", "tools", "skills", "can_spawn_subagents", "max_subagents"):
            self.assertEqual(d[key], self.spec[key], f"defaults.json drift on '{key}'")


class TestOrchestratorTools(OrchestratorTestBase):
    def test_all_tools_are_valid_and_unique(self) -> None:
        tools = self.fm["tools"]
        self.assertEqual(len(tools), len(set(tools)), "duplicate tools")
        self.assertFalse(set(tools) - VALID_ANTIGRAVITY_TOOLS_SET)

    def test_required_tools_present(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)

    def test_forbidden_tools_absent(self) -> None:
        self.assertFalse(
            FORBIDDEN_TOOLS & set(self.fm["tools"]),
            "orchestrator should not include schedule or unregistered swarm tools",
        )

    def test_dynamic_spawning_enabled_with_cap(self) -> None:
        self.assertTrue(self.spec["can_spawn_subagents"])
        self.assertEqual(self.spec["max_subagents"], 4)
        for tool in ("define_subagent", "invoke_subagent", "manage_subagents"):
            self.assertIn(tool, self.fm["tools"])


class TestOrchestratorSkillsAndAssets(OrchestratorTestBase):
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
                if isinstance(meta, dict) and "phase" in meta:
                    self.assertIn(meta["phase"], ("all", "inception", "construction", "operation"))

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


class TestOrchestratorBody(OrchestratorTestBase):
    def test_conductor_only_boundary_comes_first(self) -> None:
        resp = self.body.index("## Core Responsibilities")
        first_item = self.body.index("1. ", resp)
        self.assertIn("Conductor-Only Boundary", self.body[first_item : first_item + 120])
        self.assertIn("never author or patch production source code or test files directly", self.body)
        self.assertIn("No Forged Approvals", self.body)
        self.assertIn("--approved-by human", self.body)
        self.assertIn("--approved-by verifier", self.body)

    def test_triage_and_sole_state_writer_role_documented(self) -> None:
        for token in (
            "skills/workflow/SKILL.md",
            "rules/gates.md",
            "skills/agent-tuning/SKILL.md",
            "skills/task-decomposition/SKILL.md",
            "scripts/state.py",
            "sole `.aidlc/state.json` writer",
            "fast-track",
            "standard",
            "deep",
        ):
            self.assertIn(token, self.body)

    def test_unit_branch_integration_alignment_and_git_safety_documented(self) -> None:
        for token in (
            "skills/git-pr-workflow/SKILL.md",
            "unit/<id>-<slug>",
            "Alignment Line",
            "Alignment Ledger",
            "No Unauthorized Remote or Destructive Git Actions",
            "`git push`",
            "`git tag`",
            "`git reset --hard`",
            "`git push --force`",
            "`git clean -fd`",
        ):
            self.assertIn(token, self.body)

    def test_rollback_and_user_review_safeguard_documented(self) -> None:
        for token in (
            "Rollback & User-Review Safeguard",
            "scripts/state.py rollback",
            "git revert --no-edit",
            ".aidlc/rollbacks/",
            "pending_rollback_review",
            "including `autonomous`",
            "ask_question",
            "review **all** changes",
            "scripts/state.py ack-rollback --project <dir> --approved-by human",
            "skills/workflow/references/phases-and-gates.md",
        ):
            self.assertIn(token, self.body)

    def test_hybrid_coordination_and_context_rotation_documented(self) -> None:
        for token in (
            "skills/subagent-orchestration/SKILL.md",
            "skills/subagent-orchestration/references/handoff-protocol.md",
            "invoke_subagent",
            "define_subagent",
            "swarm",
            "workflows/pipeline.py",
            "run_workflow",
            "send_message",
            "manage_subagents",
            "fresh_subagent_per_unit: true",
            "~50%",
            "`>= 25`",
            "`<= 1,500`",
            "/compact",
        ):
            self.assertIn(token, self.body)

    def test_all_collaborators_exist_and_are_enabled(self) -> None:
        for peer in COLLABORATORS:
            with self.subTest(peer=peer):
                self.assertIn(f"`{peer}`", self.body)
                self.assertIn(peer, self.cfg["agents"])
                self.assertTrue(self.cfg["agents"][peer]["enabled"])
                self.assertTrue((REPO_ROOT / "agents" / f"{peer}.md").is_file())


class GitEnvHygieneTests(unittest.TestCase):
    """U1 security r2 #4: test git helpers never inherit GIT_* (e.g. a hook's GIT_INDEX_FILE)."""

    def test_git_env_strips_inherited_git_vars_but_keeps_exec_path(self) -> None:
        from unittest import mock
        fake = {"GIT_INDEX_FILE": "/nonexistent/index", "GIT_DIR": "/nonexistent/.git",
                "GIT_EXEC_PATH": "/usr/lib/git-core", "HOME": "/tmp/h"}
        with mock.patch.dict("os.environ", fake):
            env = H.git_env()
        self.assertFalse({"GIT_INDEX_FILE", "GIT_DIR"} & set(env))
        self.assertEqual(env["GIT_EXEC_PATH"], "/usr/lib/git-core")
        self.assertEqual(env["HOME"], "/tmp/h")

    def test_run_git_ignores_an_inherited_git_dir(self) -> None:
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            with mock.patch.dict("os.environ", {"GIT_DIR": str(repo / "elsewhere" / ".git"),
                                                "GIT_INDEX_FILE": str(repo / "bogus-index")}):
                self.assertEqual(run_git(repo, "init", "-q").returncode, 0)
                top = run_git(repo, "rev-parse", "--show-toplevel")
            self.assertEqual(top.returncode, 0, top.stderr)
            self.assertEqual(Path(top.stdout.strip()), repo)
            self.assertFalse((repo / "elsewhere").exists())


class TestOrchestratorTuningAndCLI(OrchestratorTestBase):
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

    def test_spawn_and_context_rotation_synced_into_tuning_block(self) -> None:
        orch = self.cfg["orchestration"]
        block = managed_block(self.body)
        self.assertIn("Dynamic Subagent Spawning**: Allowed (max 4 child subagents", block)
        self.assertIn("Context Rotation Policy", block)
        self.assertIn(f"`{orch['context_rotation_threshold_pct']}%`", block)
        self.assertIn(f"`>= {orch['max_steps_before_handoff']}`", block)
        self.assertIn(f"`<= {orch['handoff_max_tokens']}`", block)

    def test_document_is_idempotent_under_apply(self) -> None:
        rendered = _render.render_core_agent_document(AGENT_NAME, self.spec, self.cfg, existing_text=self.raw)
        self.assertEqual(rendered, self.raw, "run `python3 scripts/tune.py apply`")
        again = _render.render_core_agent_document(AGENT_NAME, self.spec, self.cfg, existing_text=rendered)
        self.assertEqual(again, rendered)

    def test_retune_preserves_hand_written_instructions(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        spec = cfg["agents"][AGENT_NAME]
        spec["model"] = "pro"
        spec["custom_instructions"] = ["Always verify rollback diffs before ack-rollback."]
        rendered = _render.render_core_agent_document(AGENT_NAME, spec, cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertEqual(fm["model"], "pro")
        self.assertIn("1. Always verify rollback diffs before ack-rollback.", managed_block(body))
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
            original_orch = (repo / "agents" / "orchestrator.md").read_text(encoding="utf-8")

            p_tune = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "pro",
                "--add-skill",
                "code-review",
                "--instruction",
                "Escalate cross-unit schema changes to architect immediately.",
                cwd=repo,
            )
            self.assertEqual(p_tune.returncode, 0, p_tune.stderr)

            fm, body = split_agent_doc(repo / "agents" / "orchestrator.md")
            self.assertEqual(fm["model"], "pro")
            self.assertIn("skills/code-review", fm["skills"])
            self.assertIn(
                "Escalate cross-unit schema changes to architect immediately.",
                managed_block(body),
            )

            report = validate.run_validation(repo)
            self.assertEqual(report.error_count, 0, report.findings)

            p_reset = run_script("scripts/tune.py", "reset", cwd=repo)
            self.assertEqual(p_reset.returncode, 0, p_reset.stderr)
            self.assertEqual(
                (repo / "agents" / "orchestrator.md").read_text(encoding="utf-8"),
                original_orch,
            )


class TestOrchestratorStateRollbackAndHooks(unittest.TestCase):
    def _init_project(self, proj: Path, mode: str = "balanced", depth: str = "standard") -> None:
        p = run_script(
            "scripts/state.py",
            "init",
            "--project",
            str(proj),
            "--title",
            f"Orch Test ({mode})",
            "--mode",
            mode,
            "--depth",
            depth,
        )
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_empty_units_gate_loophole_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            from _signoff_helper import record_test_signoff

            for mode in ("balanced", "autonomous"):
                proj = Path(tmp) / f"empty-{mode}"
                proj.mkdir()
                self._init_project(proj, mode=mode, depth="standard")
                inc_approver = "auto" if mode == "autonomous" else "human"
                if inc_approver == "human":
                    record_test_signoff(proj, "inception_to_construction")
                self.assertEqual(
                    run_script(
                        "scripts/state.py",
                        "advance",
                        "--project",
                        str(proj),
                        "--to",
                        "construction",
                        "--approved-by",
                        inc_approver,
                    ).returncode,
                    0,
                )
                # Without any registered units, verifier/auto cannot advance construction -> operation
                for approver in ("verifier", "auto"):
                    p_fail = run_script(
                        "scripts/state.py",
                        "advance",
                        "--project",
                        str(proj),
                        "--to",
                        "operation",
                        "--approved-by",
                        approver,
                    )
                    self.assertNotEqual(p_fail.returncode, 0)

            # Explicit human override still works when justified
            human_proj = Path(tmp) / "empty-human-override"
            human_proj.mkdir()
            self._init_project(human_proj, mode="balanced", depth="standard")
            record_test_signoff(human_proj, "inception_to_construction")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(human_proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            record_test_signoff(human_proj, "construction_to_operation")
            p_human_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(human_proj),
                "--to",
                "operation",
                "--approved-by",
                "human",
                "--notes",
                "Explicit human override",
            )
            self.assertEqual(p_human_ok.returncode, 0, p_human_ok.stderr)

    def test_backward_advance_hint_and_rollback_transitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "transitions"
            proj.mkdir()
            self._init_project(proj, mode="balanced", depth="standard")

            # Cannot rollback from inception
            p_bad_rb = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "inception",
                "--reason",
                "Already in inception",
            )
            self.assertNotEqual(p_bad_rb.returncode, 0)
            self.assertIn("invalid rollback transition", p_bad_rb.stderr.lower())

            # Advance to construction -> operation
            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "inception_to_construction")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            # Backward advance suggests rollback command
            p_back_adv = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "inception",
                "--approved-by",
                "human",
            )
            self.assertNotEqual(p_back_adv.returncode, 0)
            self.assertIn("state.py rollback --to inception", p_back_adv.stderr)

            # Register U1 (approved) and U2 (in_review), advance to operation
            run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Auth core",
                "--owner",
                "developer",
                "--files",
                "src/auth.py",
            )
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
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )

            # Rollback operation -> construction reopens explicitly named U1 and resets construction gate
            p_rb = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--unit",
                "U1",
                "--reason",
                "Smoke check regression found in Operation",
                "--triggered-by",
                "operator",
            )
            self.assertEqual(p_rb.returncode, 0, p_rb.stderr)
            st = load_json(proj / ".aidlc" / "state.json")
            self.assertEqual(st["phase"], "construction")
            self.assertEqual(st["units"]["U1"]["status"], "pending")
            self.assertEqual(st["gates"]["construction_to_operation"]["status"], "pending")
            self.assertIsNotNone(st["pending_rollback_review"])

            # Cannot advance (even as human/verifier/auto) until ack-rollback
            for approver in ("auto", "verifier", "human"):
                p_locked = run_script(
                    "scripts/state.py",
                    "advance",
                    "--project",
                    str(proj),
                    "--to",
                    "operation",
                    "--approved-by",
                    approver,
                )
                self.assertNotEqual(p_locked.returncode, 0)
                self.assertIn("unacknowledged rollback", p_locked.stderr.lower())

            # ack-rollback unlocks and records READY handoff + markdown decision
            record_test_signoff(proj, "rollback_review")
            p_ack = run_script(
                "scripts/state.py",
                "ack-rollback",
                "--project",
                str(proj),
                "--approved-by",
                "human",
                "--decision",
                "Reviewed regression; proceed to fix U1 in construction.",
            )
            self.assertEqual(p_ack.returncode, 0, p_ack.stderr)
            st_after = load_json(proj / ".aidlc" / "state.json")
            self.assertIsNone(st_after["pending_rollback_review"])
            self.assertEqual(st_after["handoffs"][-1]["status"], "READY")
            rb_md = (proj / ".aidlc" / "rollbacks" / "R001-operation-to-construction.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("### User Review Decision", rb_md)
            self.assertIn("Reviewed regression; proceed to fix U1 in construction.", rb_md)

            # Now U1 approved + fresh verifier handoff -> construction -> operation succeeds, then rollback to inception resets both gates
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
                "Verifier re-approved U1 after rollback.",
            )
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            p_rb2 = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "inception",
                "--reason",
                "Architecture invariant contradicted",
            )
            self.assertEqual(p_rb2.returncode, 0, p_rb2.stderr)
            st2 = load_json(proj / ".aidlc" / "state.json")
            self.assertEqual(st2["phase"], "inception")
            self.assertEqual(st2["gates"]["inception_to_construction"]["status"], "pending")
            self.assertEqual(st2["gates"]["construction_to_operation"]["status"], "pending")

    def test_git_revert_rollback_snapshot_dirty_guard_and_conflict_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "git-proj"
            proj.mkdir()
            self.assertEqual(run_git(proj, "init").returncode, 0)
            self.assertEqual(run_git(proj, "config", "user.name", "Test").returncode, 0)
            self.assertEqual(run_git(proj, "config", "user.email", "test@example.com").returncode, 0)
            app_file = proj / "app.py"
            app_file.write_text("VALUE = 1\n", encoding="utf-8")
            self.assertEqual(run_git(proj, "add", "app.py").returncode, 0)
            self.assertEqual(run_git(proj, "commit", "-m", "chore: baseline").returncode, 0)

            self._init_project(proj, mode="autonomous", depth="standard")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Update value",
                "--owner",
                "developer",
                "--files",
                "app.py",
            )
            run_script(
                "scripts/state.py",
                "update-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--status",
                "in_review",
            )

            # Commit U1 change while .aidlc/ remains untracked inside worktree
            app_file.write_text("VALUE = 2\n", encoding="utf-8")
            self.assertEqual(run_git(proj, "add", "app.py").returncode, 0)
            self.assertEqual(run_git(proj, "commit", "-m", "feat: set VALUE=2").returncode, 0)
            bad_sha = run_git(proj, "rev-parse", "HEAD").stdout.strip()

            # Uncommitted non-.aidlc/ file blocks --git-revert without losing local edits
            dirty_file = proj / "scratch.py"
            dirty_file.write_text("WIP = True\n", encoding="utf-8")
            p_dirty = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "inception",
                "--reason",
                "Broken unit",
                "--git-revert",
                bad_sha,
            )
            self.assertNotEqual(p_dirty.returncode, 0)
            self.assertIn("uncommitted changes outside .aidlc/", p_dirty.stderr)
            dirty_file.unlink()

            # Clean non-.aidlc/ tree succeeds even with .aidlc/ present: reverts app.py to VALUE = 1
            p_rev = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "inception",
                "--reason",
                "Max review rounds exceeded",
                "--git-revert",
                bad_sha,
            )
            self.assertEqual(p_rev.returncode, 0, p_rev.stderr)
            self.assertEqual(app_file.read_text(encoding="utf-8"), "VALUE = 1\n")

            rb_json = load_json(proj / ".aidlc" / "rollbacks" / "R001-construction-to-inception.json")
            self.assertEqual(rb_json["git_revert_status"], "reverted")
            self.assertEqual(rb_json["reverted_commits"], [bad_sha])
            self.assertEqual(rb_json["changed_files"], ["app.py"])
            rb_md = (proj / ".aidlc" / "rollbacks" / "R001-construction-to-inception.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("Mandatory User Notification & Review Action", rb_md)
            self.assertIn("app.py", rb_md)
            self.assertIn(bad_sha[:12], rb_md)

            # Status reports rollback count and pending review
            p_st = run_script("scripts/state.py", "status", "--project", str(proj))
            self.assertIn("Rollbacks: 1", p_st.stdout)
            self.assertIn("Pending Rollback Review: R001", p_st.stdout)

            # Conflict-abort test: add two commits modifying same line, revert only the earlier one
            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "rollback_review")
            run_script(
                "scripts/state.py",
                "ack-rollback",
                "--project",
                str(proj),
                "--approved-by",
                "human",
                "--decision",
                "Retry in construction",
            )
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            app_file.write_text("VALUE = 10\n", encoding="utf-8")
            run_git(proj, "commit", "-am", "feat: v10")
            v10_sha = run_git(proj, "rev-parse", "HEAD").stdout.strip()
            app_file.write_text("VALUE = 20\n", encoding="utf-8")
            run_git(proj, "commit", "-am", "feat: v20")

            p_conflict = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "inception",
                "--reason",
                "Conflicting commit revert test",
                "--git-revert",
                v10_sha,
            )
            self.assertEqual(p_conflict.returncode, 0, p_conflict.stderr)
            self.assertIn("conflict", p_conflict.stderr.lower())
            rb2 = load_json(proj / ".aidlc" / "rollbacks" / "R002-construction-to-inception.json")
            self.assertEqual(rb2["git_revert_status"], "conflict_aborted")
            self.assertTrue(rb2["conflict_details"])
            # Working tree remains clean (git revert --abort ran)
            status_after = run_git(proj, "status", "--porcelain", "--", "app.py").stdout.strip()
            self.assertEqual(status_after, "")

    def test_git_revert_handles_merge_commits_and_chronological_stacked_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Non-fast-forward merge commit revert captures changed files and restores baseline
            merge_proj = Path(tmp) / "merge-proj"
            merge_proj.mkdir()
            self.assertEqual(run_git(merge_proj, "init").returncode, 0)
            self.assertEqual(run_git(merge_proj, "config", "user.name", "Test").returncode, 0)
            self.assertEqual(run_git(merge_proj, "config", "user.email", "test@example.com").returncode, 0)
            mod_file = merge_proj / "service.py"
            mod_file.write_text("MODE = 'base'\n", encoding="utf-8")
            self.assertEqual(run_git(merge_proj, "add", "service.py").returncode, 0)
            self.assertEqual(run_git(merge_proj, "commit", "-m", "chore: base").returncode, 0)
            main_branch = run_git(merge_proj, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

            self.assertEqual(run_git(merge_proj, "checkout", "-b", "unit/u1-feature").returncode, 0)
            mod_file.write_text("MODE = 'feature'\n", encoding="utf-8")
            self.assertEqual(run_git(merge_proj, "commit", "-am", "feat: u1 feature").returncode, 0)
            self.assertEqual(run_git(merge_proj, "checkout", main_branch).returncode, 0)
            self.assertEqual(
                run_git(merge_proj, "merge", "--no-ff", "unit/u1-feature", "-m", "merge: unit u1").returncode,
                0,
            )
            merge_sha = run_git(merge_proj, "rev-parse", "HEAD").stdout.strip()

            self._init_project(merge_proj, mode="balanced", depth="standard")
            from _signoff_helper import record_test_signoff

            record_test_signoff(merge_proj, "inception_to_construction")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(merge_proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            p_merge_rb = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(merge_proj),
                "--to",
                "inception",
                "--reason",
                "Merge commit violated contract",
                "--git-revert",
                merge_sha,
            )
            self.assertEqual(p_merge_rb.returncode, 0, p_merge_rb.stderr)
            self.assertEqual(mod_file.read_text(encoding="utf-8"), "MODE = 'base'\n")
            rb_merge = load_json(merge_proj / ".aidlc" / "rollbacks" / "R001-construction-to-inception.json")
            self.assertEqual(rb_merge["git_revert_status"], "reverted")
            self.assertEqual(rb_merge["changed_files"], ["service.py"])

            # 2. Chronological stacked commits modifying the same line unwind newest-to-oldest cleanly
            stack_proj = Path(tmp) / "stack-proj"
            stack_proj.mkdir()
            self.assertEqual(run_git(stack_proj, "init").returncode, 0)
            self.assertEqual(run_git(stack_proj, "config", "user.name", "Test").returncode, 0)
            self.assertEqual(run_git(stack_proj, "config", "user.email", "test@example.com").returncode, 0)
            cfg_file = stack_proj / "settings.py"
            cfg_file.write_text("LIMIT = 10\n", encoding="utf-8")
            self.assertEqual(run_git(stack_proj, "add", "settings.py").returncode, 0)
            self.assertEqual(run_git(stack_proj, "commit", "-m", "chore: baseline").returncode, 0)

            cfg_file.write_text("LIMIT = 20\n", encoding="utf-8")
            self.assertEqual(run_git(stack_proj, "commit", "-am", "feat: u1 limit 20").returncode, 0)
            sha1 = run_git(stack_proj, "rev-parse", "HEAD").stdout.strip()

            cfg_file.write_text("LIMIT = 30\n", encoding="utf-8")
            self.assertEqual(run_git(stack_proj, "commit", "-am", "fix: round1 limit 30").returncode, 0)
            sha2 = run_git(stack_proj, "rev-parse", "HEAD").stdout.strip()

            self._init_project(stack_proj, mode="autonomous", depth="standard")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(stack_proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            p_stack_rb = run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(stack_proj),
                "--to",
                "inception",
                "--reason",
                "Stacked unit + fix round commits failed review",
                "--git-revert",
                f"{sha1},{sha2}",
            )
            self.assertEqual(p_stack_rb.returncode, 0, p_stack_rb.stderr)
            self.assertEqual(cfg_file.read_text(encoding="utf-8"), "LIMIT = 10\n")
            rb_stack = load_json(stack_proj / ".aidlc" / "rollbacks" / "R001-construction-to-inception.json")
            self.assertEqual(rb_stack["git_revert_status"], "reverted")
            self.assertEqual(rb_stack["reverted_commits"], [sha1, sha2])
            self.assertEqual(rb_stack["changed_files"], ["settings.py"])

    def test_gate_guard_enforces_pending_rollback_review_even_in_autonomous_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "hook-rb"
            proj.mkdir()
            self._init_project(proj, mode="autonomous", depth="standard")
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Unit",
                "--owner",
                "developer",
                "--files",
                "src/a.py",
            )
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
            run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            run_script(
                "scripts/state.py",
                "rollback",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--reason",
                "Verifier found late regression",
            )

            # SessionStart injects ROLLBACK REVIEW REQUIRED
            p_start = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps({"hookEventName": "SessionStart", "cwd": str(proj)}),
            )
            self.assertEqual(p_start.returncode, 0)
            msg = json.loads(p_start.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("ROLLBACK REVIEW REQUIRED: R001", msg)
            self.assertIn("ack-rollback", msg)

            # PreToolUse outside .aidlc/ returns ask even in construction + autonomous
            p_ask = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "rb1",
                            "name": "edit_file",
                            "args": {"Path": str(proj / "src" / "a.py")},
                        },
                    }
                ),
            )
            self.assertEqual(p_ask.returncode, 0)
            out_ask = json.loads(p_ask.stdout)
            self.assertEqual(out_ask.get("decision"), "ask")
            self.assertIn("Rollback Safeguard", out_ask.get("reason", ""))

            # PreToolUse inside .aidlc/ remains allowed ({})
            p_aidlc = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "rb2",
                            "name": "write_file",
                            "args": {"Path": str(proj / ".aidlc" / "rollbacks" / "notes.md")},
                        },
                    }
                ),
            )
            self.assertEqual(p_aidlc.returncode, 0)
            self.assertEqual(json.loads(p_aidlc.stdout), {})

            # After ack-rollback, PreToolUse in construction returns {}
            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "rollback_review")
            run_script(
                "scripts/state.py",
                "ack-rollback",
                "--project",
                str(proj),
                "--approved-by",
                "human",
                "--decision",
                "Proceed with fix",
            )
            p_after = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "rb3",
                            "name": "edit_file",
                            "args": {"Path": str(proj / "src" / "a.py")},
                        },
                    }
                ),
            )
            self.assertEqual(p_after.returncode, 0)
            self.assertEqual(json.loads(p_after.stdout), {})


class TestOrchestratorCrossPlatformInstallAndValidation(unittest.TestCase):
    def test_claude_code_export_translates_orchestrator_tools(self) -> None:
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
            exported = dst / "agents" / "orchestrator.md"
            self.assertTrue(exported.is_file())
            fm, body = split_agent_doc(exported)
            self.assertEqual(fm["name"], AGENT_NAME)
            self.assertEqual(
                fm["tools"],
                ["Agent", "AskUserQuestion", "Bash", "Edit", "Glob", "Grep", "Read", "WebSearch", "Write"],
            )
            self.assertIn("## Core Responsibilities", body)
            for skill in REQUIRED_SKILLS:
                self.assertTrue((dst / "skills" / skill / "SKILL.md").is_file())

    def test_antigravity_export_includes_orchestrator(self) -> None:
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
            self.assertTrue((ag_dst / "agent-skills" / "agents" / "orchestrator.md").is_file())

    def test_disabled_orchestrator_is_skipped_by_enabled_agent_exporters(self) -> None:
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
            self.assertFalse((dst / "agents" / "orchestrator.md").exists())

    def test_validator_catches_orchestrator_drift_and_invalid_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            orch_path = repo / "agents" / "orchestrator.md"
            original = orch_path.read_text(encoding="utf-8")

            orch_path.write_text(original.replace("model: inherit", "model: flash", 1), encoding="utf-8")
            rep_drift = validate.run_validation(repo)
            self.assertGreater(rep_drift.error_count, 0)
            self.assertTrue(any("drift" in f["message"].lower() for f in rep_drift.findings))

            stripped = re.sub(
                r"<!-- AIDLC:TUNING:START -->.*?<!-- AIDLC:TUNING:END -->",
                "",
                original,
                flags=re.DOTALL,
            )
            orch_path.write_text(stripped, encoding="utf-8")
            rep_markers = validate.run_validation(repo)
            self.assertGreater(rep_markers.error_count, 0)
            self.assertTrue(any("tuning markers" in f["message"].lower() for f in rep_markers.findings))


class TestOrchestratorPipelineWiring(unittest.TestCase):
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
        cls.orchestrator_calls = sorted(
            [
                n
                for n in cls.agent_calls
                if any(
                    k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                    for k in n.keywords
                )
            ],
            key=lambda n: n.lineno,
        )

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_pipeline_has_wave_unit_integration_and_rollback_orchestrator_calls(self) -> None:
        self.assertEqual(len(self.orchestrator_calls), 3)
        schemas = [self._kw(c, "schema").id for c in self.orchestrator_calls]
        self.assertEqual(
            schemas,
            ["INTEGRATION_RESULT_SCHEMA", "INTEGRATION_RESULT_SCHEMA", "ROLLBACK_RESULT_SCHEMA"],
        )
        for c in self.orchestrator_calls:
            ws = self._kw(c, "workspace")
            self.assertIsInstance(ws, ast.Constant)
            self.assertEqual(ws.value, "inherit")

    def test_integration_and_rollback_schemas(self) -> None:
        integ = self.schemas["INTEGRATION_RESULT_SCHEMA"]
        self.assertEqual(
            set(integ["required"]),
            {"integrated", "merged_commits", "alignment_verified", "summary", "conflicts"},
        )
        rb = self.schemas["ROLLBACK_RESULT_SCHEMA"]
        self.assertEqual(
            set(rb["required"]),
            {
                "rolled_back",
                "rollback_artifact",
                "reverted_commits",
                "changes_summary",
                "questions_for_user",
                "summary",
            },
        )

    def test_orchestrator_prompts_enforce_guardrails_and_rollback_review(self) -> None:
        for call in self.orchestrator_calls[:2]:
            prompt_src = ast.unparse(self._kw(call, "prompt"))
            for token in (
                "skills/workflow/SKILL.md",
                "skills/git-pr-workflow/SKILL.md",
                "Never edit production source code or tests directly",
                "git merge --abort",
            ):
                self.assertIn(token, prompt_src)

        rb_prompt = ast.unparse(self._kw(self.orchestrator_calls[2], "prompt"))
        for token in (
            "skills/workflow/SKILL.md",
            "skills/git-pr-workflow/SKILL.md",
            "scripts/state.py rollback",
            "--to inception",
            "git revert --no-edit",
            "ack-rollback",
            "changes_summary",
            "questions_for_user",
        ):
            self.assertIn(token, rb_prompt)

    def test_pipeline_attaches_rollback_review_on_unapproved_failure(self) -> None:
        self.assertIn('args.get("rollback_on_failure", True)', self.source)
        self.assertIn("integrated_commits.append(fix_res['commit_ref'])", self.source.replace('"', "'"))
        self.assertIn("if not all_approved and rollback_on_failure:", self.source)
        self.assertIn('op_report["rollback_review"] = rollback_report', self.source)
        self.assertIn("_chunk_wave(wave_units, max_parallel_subagents)", self.source)
        # Ensure operator call sits inside the else branch of `if not all_approved:` so rollbacks halt before Operation
        halt_if = next(
            node
            for node in self.tree.body
            if isinstance(node, ast.If) and "not all_approved" == ast.unparse(node.test)
        )
        self.assertEqual(
            [
                n
                for n in ast.walk(ast.Module(body=halt_if.body, type_ignores=[]))
                if isinstance(n, ast.Call)
                and any(k.arg == "type_name" and getattr(k.value, "value", None) == "operator" for k in n.keywords)
            ],
            [],
        )
        self.assertTrue(
            any(
                isinstance(n, ast.Call)
                and any(k.arg == "type_name" and getattr(k.value, "value", None) == "operator" for k in n.keywords)
                for n in ast.walk(ast.Module(body=halt_if.orelse, type_ignores=[]))
            )
        )

    def test_pipeline_supports_headless_vm_guardrail(self) -> None:
        self.assertIn('args.get("headless", None)', self.source)
        self.assertIn('_preflight_state.get("headless", False)', self.source)
        self.assertIn("Headless VM mode (no local /dev/tty)", self.source)
        self.assertIn("headless_guardrail", self.source)


if __name__ == "__main__":
    unittest.main()
