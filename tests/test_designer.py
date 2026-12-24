#!/usr/bin/env python3
"""Comprehensive test suite for the AI-DLC `designer` agent (Variant B) and its 3 modular UI/UX skills.

Covers:
1. Frontmatter, config/defaults/overlay parity (`agents/designer.md`, `harnesses/antigravity/agents/designer.md`)
2. Tool permissions, ROLE_TOOL_FLOOR, author (non-read-only) classification, and bounded spawning
3. Modular skills (`ui-ux-design`, `frontend-ui-implementation`, `ui-visual-a11y-review`):
   frontmatter, conciseness, harness-neutrality, references/assets/harness-adapters, evals & lexical routing
4. Persona responsibilities, responsive breakpoints, WCAG 2.2 AA, no self-approval & tight coupling with `developer`
5. `scripts/tune.py`, `scripts/state.py` (`register-unit --owner designer`, `rollback --triggered-by designer`),
   and Antigravity + Claude Code installer output
6. `workflows/pipeline.py` AST, `UI_DESIGN_SCHEMA`, optional `owner`, `run_design`, `_format_design_unit_skills`,
   and headless VM compatibility
"""

from __future__ import annotations

import ast
import copy
import json
import os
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
import _harness  # noqa: E402
import _install_helpers as H  # noqa: E402
import _render  # noqa: E402
import _tuning  # noqa: E402
from _frontmatter import (  # noqa: E402
    RESERVED_AGENT_NAMES,
    TUNING_END_MARKER,
    TUNING_START_MARKER,
    VALID_EXEC_POLICIES_SET,
    VALID_MODELS_SET,
    parse_frontmatter,
)

AGENT_NAME = "designer"
AGENT_FILE = REPO_ROOT / "agents" / f"{AGENT_NAME}.md"
AG_AGENT_FILE = REPO_ROOT / "harnesses" / "antigravity" / "agents" / f"{AGENT_NAME}.md"
AG_OVERLAY_FILE = REPO_ROOT / "harnesses" / "antigravity" / "overlay.json"
AG_OVERLAY_DEFAULTS = REPO_ROOT / "harnesses" / "antigravity" / "overlay.defaults.json"
CONFIG_FILE = REPO_ROOT / "config" / "config.json"
DEFAULTS_FILE = REPO_ROOT / "config" / "defaults.json"
PIPELINE_FILE = REPO_ROOT / "workflows" / "pipeline.py"

FORBIDDEN_TOOLS = {"run_workflow", "swarm", "schedule"}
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
}
REQUIRED_SKILLS = (
    "ui-ux-design",
    "frontend-ui-implementation",
    "ui-visual-a11y-review",
    "git-pr-workflow",
    "commit-message",
    "subagent-orchestration",
)
DESIGN_SKILLS = (
    "ui-ux-design",
    "frontend-ui-implementation",
    "ui-visual-a11y-review",
)
COLLABORATORS = ("orchestrator", "architect", "developer", "verifier", "security")


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def run_script(
    script_rel: str,
    *args: str,
    cwd: Path = REPO_ROOT,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(cwd / script_rel), *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=False,
        env=env,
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
    start = body.index(TUNING_START_MARKER)
    end = body.index(TUNING_END_MARKER) + len(TUNING_END_MARKER)
    return body[:start] + body[end:]


class DesignerTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_json(CONFIG_FILE)
        cls.defaults = load_json(DEFAULTS_FILE)
        cls.spec = cls.cfg["agents"][AGENT_NAME]
        cls.fm, cls.body = split_agent_doc(AGENT_FILE)
        cls.ag_fm, cls.ag_body = split_agent_doc(AG_AGENT_FILE)
        cls.overlay = load_json(AG_OVERLAY_FILE)
        cls.runtime = cls.overlay["agent_runtime"]["agents"][AGENT_NAME]
        cls.raw = AGENT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")


class TestDesignerFrontmatter(DesignerTestBase):
    def test_agent_files_exist_and_parity(self) -> None:
        self.assertTrue(AGENT_FILE.is_file())
        self.assertTrue(AG_AGENT_FILE.is_file())
        self.assertEqual(self.fm["name"], AGENT_NAME)
        self.assertEqual(self.fm["name"], AGENT_FILE.stem)
        self.assertNotIn(self.fm["name"], RESERVED_AGENT_NAMES)
        self.assertEqual(self.cfg, self.defaults)
        self.assertEqual(self.overlay, load_json(AG_OVERLAY_DEFAULTS))

    def test_frontmatter_and_runtime_fields(self) -> None:
        self.assertEqual(self.spec["phase"], "all")
        self.assertEqual(self.fm["model"], "inherit")
        self.assertIn(self.fm["model"], VALID_MODELS_SET)
        self.assertIs(self.fm["mainAgent"], True)
        self.assertIs(self.fm["subagent"], True)
        for key in _render.RUNTIME_AGENT_KEYS:
            self.assertNotIn(key, self.fm)
        self.assertIn(self.ag_fm["commandExecutionPolicy"], VALID_EXEC_POLICIES_SET)
        self.assertEqual(
            self.runtime,
            {
                "commandExecutionPolicy": "sandbox",
                "inheritMcp": True,
                "inheritCustomizations": True,
            },
        )
        self.assertEqual(self.ag_fm["commandExecutionPolicy"], "sandbox")
        self.assertIs(self.ag_fm["inheritMcp"], True)
        self.assertIs(self.ag_fm["inheritCustomizations"], True)


class TestDesignerToolsAndSpawning(DesignerTestBase):
    def test_tools_floor_and_author_classification(self) -> None:
        self.assertEqual(set(self.fm["tools"]), REQUIRED_TOOLS)
        self.assertEqual(set(self.spec["tools"]), REQUIRED_TOOLS)
        self.assertFalse(FORBIDDEN_TOOLS & set(self.fm["tools"]))
        self.assertEqual(_harness.ROLE_TOOL_FLOOR[AGENT_NAME], frozenset({"read_file"}))
        self.assertNotIn(AGENT_NAME, _tuning.READ_ONLY_AGENTS)
        self.assertNotIn(AGENT_NAME, _harness.READ_ONLY)

    def test_dynamic_spawning_is_bounded(self) -> None:
        orch = self.cfg["orchestration"]
        self.assertTrue(self.spec["can_spawn_subagents"])
        self.assertEqual(self.spec["max_subagents"], 2)
        self.assertLessEqual(self.spec["max_subagents"], orch["max_parallel_subagents"])
        self.assertIn("manage_subagents", self.fm["tools"])


class TestDesignerSkillsAndHarnessAdapters(DesignerTestBase):
    def test_required_skills_bound_and_referenced_in_body(self) -> None:
        self.assertEqual(tuple(self.spec["skills"]), REQUIRED_SKILLS)
        prose = hand_written_body(self.body)
        for skill in REQUIRED_SKILLS:
            with self.subTest(skill=skill):
                self.assertIn(f"skills/{skill}/SKILL.md", prose)
                self.assertTrue((REPO_ROOT / "skills" / skill / "SKILL.md").is_file())

    def test_every_repo_path_referenced_in_body_exists(self) -> None:
        refs = set(re.findall(r"`((?:skills|scripts|config|agents|rules|workflows)/[^`\s<>]+)`", self.body))
        self.assertTrue(refs)
        for ref in sorted(refs):
            with self.subTest(ref=ref):
                self.assertTrue((REPO_ROOT / ref).exists(), f"dangling reference: {ref}")

    def test_modular_design_skills_structure_neutrality_and_adapters(self) -> None:
        for skill in DESIGN_SKILLS:
            skill_dir = REPO_ROOT / "skills" / skill
            skill_md = skill_dir / "SKILL.md"
            text = skill_md.read_text(encoding="utf-8")
            fm, body = parse_frontmatter(text)
            with self.subTest(skill=skill):
                self.assertIsNotNone(fm)
                assert fm is not None
                self.assertEqual(fm["name"], skill)
                self.assertEqual(fm["license"], "MIT")
                desc = fm["description"]
                self.assertLessEqual(len(desc), 1024)
                self.assertRegex(desc, r"(?i)\bUse when\b")
                self.assertNotRegex(desc, r"(?i)\b(I|we|you)\b")
                self.assertLessEqual(len(text.splitlines()), 150)
                self.assertFalse((skill_dir / "scripts").exists())
                # SKILL.md itself must remain harness-neutral
                self.assertNotIn(".claude/", text)
                self.assertNotIn("AskUserQuestion", text)
                # All relative links resolve
                stripped = re.sub(r"```.*?```", "", body, flags=re.DOTALL)
                for target in re.findall(r"\]\(([^)\s]+)\)", stripped):
                    if target.startswith(("references/", "assets/")):
                        self.assertTrue((skill_dir / target.split("#", 1)[0]).exists(), target)
                # Harness adapter doc covers Antigravity, Claude Code, and Headless VM
                adapter_doc = (skill_dir / "references" / "harness-adapters.md").read_text(encoding="utf-8")
                for token in ("Google Antigravity", "Claude Code", "--headless", "github_pr"):
                    self.assertIn(token, adapter_doc)

    def test_modular_design_skills_evals_and_lexical_routing(self) -> None:
        for skill in DESIGN_SKILLS:
            eval_path = REPO_ROOT / "skills" / skill / "evals" / "evals.json"
            data = load_json(eval_path)
            cases = data["cases"]
            pos = [c for c in cases if c["kind"] == "trigger" and c["should_trigger"]]
            neg = [c for c in cases if c["kind"] == "trigger" and not c["should_trigger"]]
            out = [c for c in cases if c["kind"] == "output"]
            with self.subTest(skill=skill):
                self.assertEqual(data["skill"], skill)
                self.assertEqual((len(pos), len(neg), len(out)), (4, 3, 2))
                for c in out:
                    fix = eval_path.parent / c["fixtures"]
                    self.assertTrue(fix.is_dir(), fix)
                    self.assertTrue(any(fix.iterdir()), fix)
                pv = run_script("scripts/evals.py", "validate", "--skill", skill, "--json")
                self.assertEqual(pv.returncode, 0, pv.stdout + pv.stderr)
                pl = run_script(
                    "scripts/evals.py", "run", "--mode", "lexical", "--kind", "trigger", "--skill", skill, "--json"
                )
                self.assertEqual(pl.returncode, 0, pl.stdout + pl.stderr)
                report = json.loads(pl.stdout)
                self.assertEqual(report["total"], 7)
                failed = [r["id"] for r in report["results"] if r["status"] != "pass"]
                self.assertEqual(failed, [], f"{skill} lexical failures: {failed}")


class TestDesignerBodyAndDevCoupling(DesignerTestBase):
    def test_core_responsibilities_responsive_wcag_and_no_self_approval(self) -> None:
        for token in (
            ".aidlc/inception/ui-spec.md",
            "unit/<id>-<slug>",
            "Alignment Line to `orchestrator`",
            "never modify `.aidlc/state.json`",
            "320px",
            "1440px",
            "WCAG 2.2 AA",
            "focus-visible",
            "NEEDS_REVIEW",
            "CHANGES_REQUESTED",
            "BLOCKED",
            "max_review_rounds",
            "Never self-approve",
            "verifier",
            "~50%",
            "`>= 25`",
            "`<= 1,500`",
        ):
            self.assertIn(token, self.body)

    def test_collaborators_exist_and_developer_links_back(self) -> None:
        for peer in COLLABORATORS:
            with self.subTest(peer=peer):
                self.assertIn(f"`{peer}`", self.body)
                self.assertIn(peer, self.cfg["agents"])
                self.assertTrue(self.cfg["agents"][peer]["enabled"])
                self.assertTrue((REPO_ROOT / "agents" / f"{peer}.md").is_file())
        dev_body = (REPO_ROOT / "agents" / "developer.md").read_text(encoding="utf-8")
        self.assertIn("`designer`", dev_body)
        self.assertIn(".aidlc/inception/ui-spec.md", dev_body)


class TestDesignerTuningStateAndInstall(DesignerTestBase):
    def test_managed_block_in_sync_and_idempotent(self) -> None:
        expected = _render.render_tuning_block(AGENT_NAME, self.spec, self.cfg).strip()
        self.assertEqual(managed_block(self.body), expected)
        ag_expected = _render.render_tuning_block(
            AGENT_NAME,
            self.spec,
            self.cfg,
            runtime_lines=[_render.execution_policy_line(self.runtime["commandExecutionPolicy"])],
        ).strip()
        self.assertEqual(managed_block(self.ag_body), ag_expected)
        rendered = _render.render_core_agent_document(AGENT_NAME, self.spec, self.cfg, existing_text=self.raw)
        self.assertEqual(rendered, self.raw)

    def test_tune_cli_roundtrip_on_isolated_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo_to_temp(tmp)
            p = run_script(
                "scripts/tune.py",
                "tune-agent",
                AGENT_NAME,
                "--model",
                "pro",
                "--instruction",
                "Check 320px overflow before NEEDS_REVIEW.",
                cwd=repo,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            fm, body = split_agent_doc(repo / "agents" / f"{AGENT_NAME}.md")
            self.assertEqual(fm["model"], "pro")
            self.assertIn("Check 320px overflow before NEEDS_REVIEW.", managed_block(body))

    def test_state_register_unit_and_rollback_accept_designer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ui-app"
            proj.mkdir()
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(proj),
                    "--title",
                    "UI test",
                    "--headless",
                    "--depth",
                    "standard",
                ).returncode,
                0,
            )
            p_reg = run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Responsive card",
                "--owner",
                AGENT_NAME,
                "--files",
                "src/components/Card.tsx,src/components/Card.css",
                "--skills",
                "frontend-ui-implementation",
            )
            self.assertEqual(p_reg.returncode, 0, p_reg.stdout + p_reg.stderr)
            p_rb_help = run_script("scripts/state.py", "rollback", "--help")
            self.assertIn("designer", p_rb_help.stdout)

    def test_installers_ship_designer_and_all_three_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cc_dst = Path(tmp) / "claude"
            H.install_claude_code(
                repo_root=REPO_ROOT,
                scope="user",
                project=None,
                target_dir=cc_dst,
                method="copy",
                dry_run=False,
                uninstall=False,
                force=True,
            )
            cc_agent = cc_dst / "agents" / "designer.md"
            self.assertTrue(cc_agent.is_file())
            cc_fm, cc_body = split_agent_doc(cc_agent)
            for native in ("Read", "Edit", "Write", "Bash", "AskUserQuestion", "Agent"):
                self.assertIn(native, cc_fm["tools"])
            self.assertIn("## Harness Tool Mapping (Claude Code)", cc_body)
            for skill in DESIGN_SKILLS:
                self.assertTrue((cc_dst / "skills" / skill / "SKILL.md").is_file())

            ag_dst = Path(tmp) / "agy"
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
            plugin = ag_dst / "agent-skills"
            self.assertTrue((plugin / "agents" / "designer.md").is_file())
            for skill in DESIGN_SKILLS:
                self.assertTrue((plugin / "skills" / skill / "SKILL.md").is_file())


class TestDesignerPipelineIntegration(unittest.TestCase):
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
        cls.designer_calls = sorted(
            [
                n
                for n in ast.walk(cls.tree)
                if isinstance(n, ast.Call)
                and any(
                    k.arg == "type_name" and isinstance(k.value, ast.Constant) and k.value.value == AGENT_NAME
                    for k in n.keywords
                )
            ],
            key=lambda n: n.lineno,
        )

    def _kw(self, call: ast.Call, name: str) -> ast.expr:
        return next(k.value for k in call.keywords if k.arg == name)

    def test_ui_design_schema_and_optional_unit_owner(self) -> None:
        self.assertIn('args.get("run_design", False)', self.source)
        ui_schema = self.schemas["UI_DESIGN_SCHEMA"]
        self.assertEqual(
            set(ui_schema["required"]),
            {"ui_spec_path", "tokens_summary", "breakpoints", "component_contracts", "summary"},
        )
        unit_schema = self.schemas["UNIT_ITEM_SCHEMA"]
        self.assertNotIn("owner", unit_schema["required"])
        self.assertEqual(unit_schema["properties"]["owner"]["enum"], ["developer", "designer"])

    def test_pipeline_has_three_designer_calls_inception_unit_and_review(self) -> None:
        self.assertEqual(len(self.designer_calls), 3)
        schemas = [self._kw(c, "schema").id for c in self.designer_calls]
        self.assertEqual(schemas, ["UI_DESIGN_SCHEMA", "DEV_RESULT_SCHEMA", "REVIEW_RESULT_SCHEMA"])
        # Inception spec and Construction review stay in inherit; UI unit supports share/inherit
        self.assertEqual(self._kw(self.designer_calls[0], "workspace").value, "inherit")
        ws_unit = ast.unparse(self._kw(self.designer_calls[1], "workspace"))
        self.assertIn("share", ws_unit)
        self.assertIn("inherit", ws_unit)
        self.assertEqual(self._kw(self.designer_calls[2], "workspace").value, "inherit")

    def test_format_design_unit_skills_helper(self) -> None:
        fn_nodes = [
            node
            for node in self.tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_format_design_unit_skills"
        ]
        self.assertEqual(len(fn_nodes), 1)
        ns: dict[str, Any] = {}
        exec(compile(ast.Module(body=fn_nodes, type_ignores=[]), str(PIPELINE_FILE), "exec"), ns)  # noqa: S102
        fmt = ns["_format_design_unit_skills"]
        self.assertEqual(
            fmt([]),
            "skills/frontend-ui-implementation/SKILL.md, skills/ui-visual-a11y-review/SKILL.md, "
            "skills/git-pr-workflow/SKILL.md, skills/commit-message/SKILL.md",
        )
        self.assertEqual(
            fmt(["skills/ui-ux-design/SKILL.md", "frontend-ui-implementation"]),
            "skills/frontend-ui-implementation/SKILL.md, skills/ui-visual-a11y-review/SKILL.md, "
            "skills/git-pr-workflow/SKILL.md, skills/commit-message/SKILL.md, skills/ui-ux-design/SKILL.md",
        )


if __name__ == "__main__":
    unittest.main()
