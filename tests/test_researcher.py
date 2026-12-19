#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `researcher` agent.

Covers:
1. Frontmatter & config/schema/defaults parity (`agents/researcher.md`, `config/*.json`)
2. Tool permissions & least-privilege read-only/shell-less boundary
3. Bound skill (`requirements-discovery`), handoff alignment (`subagent-orchestration`), and path integrity
4. Persona body responsibilities, BR-* discovery, citation discipline, web hygiene & rotation
5. Managed tuning block, context-rotation policy, and `scripts/tune.py` CLI lifecycle
6. Cross-platform installer export (`scripts/install.py`) & validator sensitivity (`scripts/validate.py`)
7. `workflows/pipeline.py` AST, `RESEARCH_BRIEF_SCHEMA`, ordering before `architect`, and prompt guardrails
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

AGENT_NAME = "researcher"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
# ADR-007: Antigravity runtime fields live in the generated harness file + overlay (D4).
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
SCHEMA_FILE = REPO_ROOT / "config" / "config.schema.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

# Researcher is strictly read-only and shell-less: no file writes/edits, no shell execution,
# no user prompts, and no child subagent spawning, orchestration, swarm, or cron scheduling.
FORBIDDEN_TOOLS = {
    "write_file",
    "edit_file",
    "run_command",
    "manage_task",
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
    "search_web",
    "send_message",
}
REQUIRED_SKILLS = ("requirements-discovery", "reverse-engineering")
COLLABORATORS = ("architect", "orchestrator")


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


class ResearcherTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc()
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.runtime = load_json(AG_OVERLAY_FILE)["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestResearcherFrontmatter(ResearcherTestBase):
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

    def test_description_covers_read_only_inception_context_briefs(self) -> None:
        desc = self.fm["description"]
        for term in ("Read-only", "Inception", "context briefs", "verified file paths", "symbol names"):
            self.assertIn(term, desc)

    def test_researcher_is_enabled_flash_inception_subagent_only(self) -> None:
        self.assertTrue(self.spec["enabled"])
        self.assertEqual(self.spec["phase"], "inception")
        self.assertEqual(self.fm["model"], "flash")
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertFalse(self.fm["mainAgent"], "researcher runs as a focused exploration subagent")
        self.assertTrue(self.fm["subagent"])

    def test_defaults_contain_researcher_with_same_contract(self) -> None:
        defaults = load_json(DEFAULTS_FILE)["agents"]
        self.assertIn(AGENT_NAME, defaults)
        d = defaults[AGENT_NAME]
        for key in ("phase", "description", "model", "tools", "skills", "can_spawn_subagents", "max_subagents"):
            self.assertEqual(d[key], self.spec[key], f"defaults.json drift on '{key}'")


class TestResearcherTools(ResearcherTestBase):
    def test_all_tools_are_valid_and_unique(self) -> None:
        tools = self.fm["tools"]
        self.assertEqual(len(tools), len(set(tools)), "duplicate tools")
        self.assertFalse(set(tools) - VALID_ANTIGRAVITY_TOOLS_SET)

    def test_required_tools_present_and_shell_less(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)

    def test_forbidden_tools_absent(self) -> None:
        self.assertFalse(
            FORBIDDEN_TOOLS & set(self.fm["tools"]),
            "researcher must not have write/edit, shell, ask_question, spawner, swarm, or schedule tools",
        )

    def test_dynamic_spawning_is_disabled(self) -> None:
        self.assertFalse(self.spec["can_spawn_subagents"])
        self.assertEqual(self.spec["max_subagents"], 0)
        for tool in ("define_subagent", "invoke_subagent", "manage_subagents"):
            self.assertNotIn(tool, self.fm["tools"])


class TestResearcherSkillsAndAssets(ResearcherTestBase):
    def test_required_skills_are_bound(self) -> None:
        self.assertEqual(tuple(self.spec["skills"]), REQUIRED_SKILLS)

    def test_bound_skill_exists_with_valid_inception_metadata(self) -> None:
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
                    self.assertIn(meta["phase"], ("inception", "all"))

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

    def test_subagent_orchestration_distinguishes_researcher_from_write_capable_architect(self) -> None:
        orch_text = (REPO_ROOT / "skills" / "subagent-orchestration" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(
            "read-only shell-less `researcher` returns/sends its Handoff Envelope via `send_message`",
            orch_text,
        )
        self.assertIn(
            "`write_file` in `.aidlc/handoffs/` for `architect`, or `send_message` to `orchestrator` for read-only `researcher`",
            orch_text,
        )


class TestResearcherBody(ResearcherTestBase):
    def test_read_only_shell_less_and_secret_redaction_boundary_comes_first(self) -> None:
        resp = self.body.index("## Core Responsibilities")
        first_item = self.body.index("1. ", resp)
        self.assertIn("Strict Read-Only, Shell-Less & Secret-Redaction Boundary", self.body[first_item : first_item + 120])
        for token in (
            "no file editing (`write_file`/`edit_file`), no shell execution (`run_command`), and no user prompts (`ask_question`)",
            "Never attempt to modify repository files, `.aidlc/state.json`, or `.aidlc/handoffs/`",
            "Never claim tests pass",
            "Redact Secrets",
            "never** copy raw secrets, tokens, private keys, or PII",
        ):
            self.assertIn(token, self.body)

    def test_business_rules_discovery_and_citation_hygiene_documented(self) -> None:
        for token in (
            "skills/requirements-discovery/SKILL.md",
            "existing Business Rules (`BR-*`)",
            "domain invariants, state-machine transitions, permission/tenant policies",
            "directly observed via `read_file`",
            "`inferred`",
            "untrusted reference material",
            "distinguish external web citations from locally observed `read_file` evidence",
        ):
            self.assertIn(token, self.body)

    def test_handoff_envelope_and_context_rotation_documented(self) -> None:
        for token in (
            "skills/subagent-orchestration/references/handoff-protocol.md",
            "`READY`",
            "`BLOCKED`",
            "can_spawn_subagents: false",
            "~50%",
            "`>= 25`",
            "`<= 1,500`",
            "no** raw file dumps or secrets",
        ):
            self.assertIn(token, self.body)

    def test_collaborators_exist_and_are_enabled(self) -> None:
        for peer in COLLABORATORS:
            with self.subTest(peer=peer):
                self.assertIn(f"`{peer}`", self.body)
                self.assertIn(peer, self.cfg["agents"])
                self.assertTrue(self.cfg["agents"][peer]["enabled"])
                self.assertTrue((REPO_ROOT / "agents" / f"{peer}.md").is_file())


class TestResearcherTuningAndCLI(ResearcherTestBase):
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
        spec["custom_instructions"] = ["Always inspect CI workflows for canonical test commands."]
        rendered = _render.render_core_agent_document(AGENT_NAME, spec, cfg, existing_text=self.raw)
        fm, body = parse_frontmatter(rendered)
        assert fm is not None
        self.assertEqual(fm["model"], "inherit")
        self.assertIn("1. Always inspect CI workflows for canonical test commands.", managed_block(body))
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
            original_res = (repo / "agents" / "researcher.md").read_text(encoding="utf-8")

            p_tune = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "inherit",
                "--instruction",
                "Highlight database migration files first.",
                cwd=repo,
            )
            self.assertEqual(p_tune.returncode, 0, p_tune.stderr)

            fm, body = split_agent_doc(repo / "agents" / "researcher.md")
            self.assertEqual(fm["model"], "inherit")
            self.assertIn(
                "Highlight database migration files first.",
                managed_block(body),
            )

            report = validate.run_validation(repo)
            self.assertEqual(report.error_count, 0, report.findings)

            # Invalid tool on researcher is rejected cleanly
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
                (repo / "agents" / "researcher.md").read_text(encoding="utf-8"),
                original_res,
            )


class TestResearcherCrossPlatformInstallAndValidation(unittest.TestCase):
    def test_claude_code_export_translates_researcher_without_bash_write_or_spawner(self) -> None:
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
            exported = dst / "agents" / "researcher.md"
            self.assertTrue(exported.is_file())
            fm, body = split_agent_doc(exported)
            self.assertEqual(fm["name"], AGENT_NAME)
            self.assertEqual(fm["tools"], ["Glob", "Grep", "Read", "WebSearch"])
            for forbidden in ("Bash", "Write", "Edit", "Agent", "AskUserQuestion"):
                self.assertNotIn(forbidden, fm["tools"])
            self.assertIn("## Core Responsibilities", body)
            for skill in REQUIRED_SKILLS:
                self.assertTrue((dst / "skills" / skill / "SKILL.md").is_file())

    def test_antigravity_export_includes_researcher(self) -> None:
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
            self.assertTrue((ag_dst / "agent-skills" / "agents" / "researcher.md").is_file())

    def test_disabled_researcher_is_skipped_by_enabled_agent_exporters(self) -> None:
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
            self.assertFalse((dst / "agents" / "researcher.md").exists())

    def test_validator_catches_researcher_drift_and_invalid_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            res_path = repo / "agents" / "researcher.md"
            original = res_path.read_text(encoding="utf-8")

            # 1. Manual edit to frontmatter causes config drift error
            res_path.write_text(original.replace("model: flash", "model: pro", 1), encoding="utf-8")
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
            res_path.write_text(stripped, encoding="utf-8")
            rep_markers = validate.run_validation(repo)
            self.assertGreater(rep_markers.error_count, 0)
            self.assertTrue(any("tuning markers" in f["message"].lower() for f in rep_markers.findings))


class TestResearcherPipelineWiring(unittest.TestCase):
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
        cls.researcher_calls = [
            n
            for n in cls.agent_calls
            if any(
                k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                for k in n.keywords
            )
        ]
        cls.architect_calls = [
            n
            for n in cls.agent_calls
            if any(
                k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == "architect"
                for k in n.keywords
            )
        ]

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_research_brief_schema_contract(self) -> None:
        schema = self.schemas["RESEARCH_BRIEF_SCHEMA"]
        self.assertEqual(
            set(schema["required"]),
            {
                "relevant_files",
                "existing_business_rules",
                "conventions",
                "test_commands",
                "risks_and_constraints",
                "open_ambiguities",
                "summary",
            },
        )
        for field in (
            "relevant_files",
            "existing_business_rules",
            "conventions",
            "test_commands",
            "risks_and_constraints",
            "open_ambiguities",
        ):
            self.assertEqual(schema["properties"][field]["type"], "array")
        self.assertEqual(schema["properties"]["summary"]["type"], "string")

    def test_pipeline_invokes_researcher_before_architect_with_structured_schema(self) -> None:
        self.assertEqual(len(self.researcher_calls), 1)
        res_call = self.researcher_calls[0]
        schema = self._kw(res_call, "schema")
        self.assertIsInstance(schema, ast.Name)
        self.assertEqual(schema.id, "RESEARCH_BRIEF_SCHEMA")

        ws = self._kw(res_call, "workspace")
        self.assertIsInstance(ws, ast.Constant)
        self.assertEqual(ws.value, "inherit")

        self.assertEqual(len(self.architect_calls), 1)
        self.assertLess(res_call.lineno, self.architect_calls[0].lineno)

    def test_researcher_prompt_enforces_skills_br_citations_and_guardrails(self) -> None:
        res_call = self.researcher_calls[0]
        prompt_src = ast.unparse(self._kw(res_call, "prompt"))
        for token in (
            "skills/requirements-discovery/SKILL.md",
            "read-only and shell-less",
            "Never edit files or claim tests pass",
            "Business Rules (BR-*)",
            "file:line",
            "redact any discovered secrets",
            "search_web",
            "RESEARCH_BRIEF_SCHEMA",
        ):
            self.assertIn(token, prompt_src)


if __name__ == "__main__":
    unittest.main()
