#!/usr/bin/env python3
"""Tests for the brownfield codebase reverse-engineering skill and harness installs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

SKILL_DIR = REPO_ROOT / "skills" / "reverse-engineering"
SKILL_MD = SKILL_DIR / "SKILL.md"
INVENTORY_SCRIPT = SKILL_DIR / "scripts" / "inventory.py"
FIXTURE_DIR = SKILL_DIR / "evals" / "fixtures" / "legacy-billing"
HARNESS_ADAPTERS_MD = SKILL_DIR / "references" / "harness-adapters.md"
CHECKLIST_MD = SKILL_DIR / "references" / "brownfield-checklist.md"
TEMPLATE_MD = SKILL_DIR / "assets" / "reverse-engineering-template.md"


def _child_env(home: Path | None = None) -> dict[str, str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if home is not None:
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
    return env


def _run_py(script: Path, *args: str, home: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(REPO_ROOT),
        env=_child_env(home),
        text=True,
        capture_output=True,
        check=False,
    )


class TestReverseEngineeringPackage(unittest.TestCase):
    def test_required_files_exist_and_script_is_executable(self) -> None:
        for path in (SKILL_MD, INVENTORY_SCRIPT, HARNESS_ADAPTERS_MD, CHECKLIST_MD, TEMPLATE_MD):
            self.assertTrue(path.is_file(), f"Missing {path}")
        self.assertTrue(os.access(INVENTORY_SCRIPT, os.X_OK), "inventory.py must be executable")
        self.assertTrue((FIXTURE_DIR / "rules.py").is_file())
        self.assertTrue((FIXTURE_DIR / "schema.sql").is_file())

    def test_harness_adapters_cover_antigravity_claude_code_and_headless(self) -> None:
        text = HARNESS_ADAPTERS_MD.read_text(encoding="utf-8")
        for token in (
            "Google Antigravity",
            "Claude Code",
            "read_file",
            "Read",
            "Glob",
            "Grep",
            "run_command",
            "Bash",
            "invoke_subagent",
            "Agent",
            "send_message",
            "ask_question",
            "AskUserQuestion",
            "inheritMcp: false",
            "--headless",
            "github_pr",
        ):
            self.assertIn(token, text)

    def test_evals_validate_passes_for_reverse_engineering(self) -> None:
        proc = _run_py(REPO_ROOT / "scripts" / "evals.py", "validate", "--skill", "reverse-engineering", "--json")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["skills"], 1)
        self.assertEqual(data["errors"], [])
        self.assertGreaterEqual(data["total_cases"], 8)

    def test_template_includes_required_brownfield_sections(self) -> None:
        text = TEMPLATE_MD.read_text(encoding="utf-8")
        for heading in (
            "Executive Summary & Scope",
            "Stack & Repository Inventory",
            "Entry Points & Critical Runtime Flows",
            "Data Model, Schemas & External Contracts",
            "Extracted Business Rules (`BR-*`)",
            "As-Is Architecture",
            "Technical Debt, Coupling Hotspots & Unknowns",
            "Characterization-Test Seams",
            "Handoff Summary",
        ):
            self.assertIn(heading, text)
        self.assertIn("```mermaid", text)

    def test_skill_links_resolve(self) -> None:
        text = SKILL_MD.read_text(encoding="utf-8")
        for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "#")):
                continue
            self.assertTrue((SKILL_DIR / target.split("#", 1)[0]).is_file(), target)


class TestInventoryScript(unittest.TestCase):
    def test_json_and_markdown_inventory_on_legacy_billing_fixture(self) -> None:
        p_json = _run_py(INVENTORY_SCRIPT, "--project", str(FIXTURE_DIR), "--json")
        self.assertEqual(p_json.returncode, 0, msg=p_json.stderr)
        report = json.loads(p_json.stdout)
        self.assertEqual(report["project"], "legacy-billing")
        self.assertIn("Python", report["languages"])
        self.assertIn("SQL", report["languages"])
        self.assertIn("app.py", report["entry_points"])
        self.assertIn("schema.sql", report["schemas_and_migrations"])
        self.assertIn("tests/test_smoke.py", report["test_files"])
        self.assertIn("BILLING_TAX_RATE", report["env_var_names"])
        self.assertIn("BILLING_DB_URL", report["env_var_names"])
        self.assertEqual(report["redacted_secret_files"], [])
        self.assertTrue(report["hotspots"])

        # Never leak .env.example values
        self.assertNotIn("sqlite:///billing.db", p_json.stdout)

        p_md = _run_py(INVENTORY_SCRIPT, "--project", str(FIXTURE_DIR))
        self.assertEqual(p_md.returncode, 0, msg=p_md.stderr)
        self.assertIn("# Brownfield Inventory: legacy-billing", p_md.stdout)
        self.assertIn("`BILLING_TAX_RATE`", p_md.stdout)
        self.assertIn("`schema.sql`", p_md.stdout)

    def test_redacts_secrets_skips_symlinks_and_handles_max_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "legacy-app"
            proj.mkdir()
            shutil.copytree(FIXTURE_DIR, proj, dirs_exist_ok=True)
            (proj / ".env").write_text("STRIPE_SECRET=sk_live_do_not_leak_123\n", encoding="utf-8")
            (proj / "private.pem").write_text("-----BEGIN PRIVATE KEY-----\nSECRETBODY\n", encoding="utf-8")
            (proj / "service-account.json").write_text('{"private_key": "top_secret"}\n', encoding="utf-8")

            outside = root / "outside"
            outside.mkdir()
            (outside / "secret.py").write_text("TOKEN = 'escaped_secret'\n", encoding="utf-8")
            os.symlink(outside, proj / "ext_link")
            os.symlink(outside / "secret.py", proj / "escape.py")

            p = _run_py(INVENTORY_SCRIPT, "--project", str(proj), "--json")
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertNotIn("sk_live_do_not_leak_123", p.stdout)
            self.assertNotIn("SECRETBODY", p.stdout)
            self.assertNotIn("top_secret", p.stdout)
            self.assertNotIn("escaped_secret", p.stdout)

            data = json.loads(p.stdout)
            self.assertEqual(
                sorted(data["redacted_secret_files"]),
                [".env", "private.pem", "service-account.json"],
            )
            self.assertEqual(sorted(data["skipped_symlinks"]), ["escape.py", "ext_link"])

            p_trunc = _run_py(INVENTORY_SCRIPT, "--project", str(proj), "--max-files", "2", "--json")
            self.assertEqual(p_trunc.returncode, 0, msg=p_trunc.stderr)
            trunc = json.loads(p_trunc.stdout)
            self.assertEqual(trunc["files_scanned"], 2)
            self.assertTrue(trunc["truncated"])

    def test_invalid_project_and_bad_max_files_exit_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope"
            p1 = _run_py(INVENTORY_SCRIPT, "--project", str(missing))
            self.assertEqual(p1.returncode, 1)
            self.assertIn("not found", p1.stderr)
            p2 = _run_py(INVENTORY_SCRIPT, "--project", str(FIXTURE_DIR), "--max-files", "0")
            self.assertEqual(p2.returncode, 1)
            self.assertIn("--max-files", p2.stderr)


class TestHarnessInstallsIncludeReverseEngineering(unittest.TestCase):
    def test_claude_code_and_antigravity_installs_ship_skill_and_agent_bindings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            cc_proj = root / "cc-proj"
            ag_proj = root / "ag-proj"
            cc_proj.mkdir()
            ag_proj.mkdir()

            p_cc = _run_py(
                REPO_ROOT / "scripts" / "install.py",
                "claude-code",
                "--scope",
                "project",
                "--project",
                str(cc_proj),
                home=home,
            )
            self.assertEqual(p_cc.returncode, 0, msg=p_cc.stdout + p_cc.stderr)
            cc_skill = cc_proj / ".claude" / "skills" / "reverse-engineering"
            self.assertTrue((cc_skill / "SKILL.md").is_file())
            self.assertTrue((cc_skill / "references" / "harness-adapters.md").is_file())
            self.assertTrue((cc_skill / "scripts" / "inventory.py").is_file())
            for agent in ("researcher", "architect"):
                text = (cc_proj / ".claude" / "agents" / f"{agent}.md").read_text(encoding="utf-8")
                self.assertIn("reverse-engineering", text)
                self.assertIn("Harness Tool Mapping (Claude Code)", text)

            p_ag = _run_py(
                REPO_ROOT / "scripts" / "install.py",
                "antigravity",
                "--scope",
                "project",
                "--project",
                str(ag_proj),
                home=home,
            )
            self.assertEqual(p_ag.returncode, 0, msg=p_ag.stdout + p_ag.stderr)
            ag_root = ag_proj / ".agents" / "plugins" / "agent-skills"
            ag_res = (ag_root / "agents" / "researcher.md").read_text(encoding="utf-8")
            ag_arch = (ag_root / "agents" / "architect.md").read_text(encoding="utf-8")
            self.assertIn("skills/reverse-engineering", ag_res)
            self.assertIn("inheritMcp: false", ag_res)
            self.assertIn("skills/reverse-engineering", ag_arch)


if __name__ == "__main__":
    unittest.main()
