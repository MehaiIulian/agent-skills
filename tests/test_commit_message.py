#!/usr/bin/env python3
"""Tests for the human-readable commit-message skill, CLI, evals, and harness installs."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "commit-message"
SKILL_MD = SKILL_DIR / "SKILL.md"
TEMPLATE_MD = SKILL_DIR / "assets" / "commit-template.md"
GITMESSAGE_TXT = SKILL_DIR / "assets" / "gitmessage.txt"
GUIDE_MD = SKILL_DIR / "references" / "commit-writing-guide.md"
ADAPTERS_MD = SKILL_DIR / "references" / "harness-adapters.md"
CLI_SCRIPT = SKILL_DIR / "scripts" / "commit_msg.py"

VALID_COMMIT = """\
fix(cache): prevent stampede when hot session keys expire

Why:
When a popular session key expired under peak traffic, concurrent requests
missed the cache simultaneously and overloaded the primary database.

What:
- Allow one in-flight request to refresh an expired key while other
  callers wait for and reuse the refreshed entry.
- Spread key expiration windows with bounded jitter.

How:
- Guard population with a per-key single-flight lock keyed by session ID.
- Apply +/- 10% random TTL jitter at write time instead of a background job.

Impact:
- Eliminates database expiry bursts without changing the cache API or
  configuration schema.
- Safe to roll back cleanly; verified by 18 passing cache unit tests.
"""

VALID_MD_COMMIT = """\
feat(export): stream CSV reports to keep memory flat

## Why
Large monthly exports buffered every row in RAM and triggered OOM kills.

## What
- Stream CSV rows incrementally as database batches arrive.

## How
- Yield formatted rows through a chunked generator of 1,000 rows per fetch.

## Impact
- Keeps memory under 40 MB with no API changes; verified by 9 passing tests.
"""


def _child_env(home: Path | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_EXEC_PATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if home is not None:
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
    return env


def _run_py(
    script: Path,
    *args: str,
    cwd: Path = REPO_ROOT,
    stdin_text: str | None = None,
    home: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(cwd),
        env=_child_env(home),
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=str(cwd),
        env=_child_env(),
        text=True,
        capture_output=True,
        check=True,
    )


class TestCommitMessagePackage(unittest.TestCase):
    def test_required_files_exist_and_script_is_executable(self) -> None:
        for path in (SKILL_MD, TEMPLATE_MD, GITMESSAGE_TXT, GUIDE_MD, ADAPTERS_MD, CLI_SCRIPT):
            self.assertTrue(path.is_file(), f"Missing {path}")
        self.assertTrue(os.access(CLI_SCRIPT, os.X_OK), "commit_msg.py must be executable")

    def test_skill_links_resolve(self) -> None:
        text = SKILL_MD.read_text(encoding="utf-8")
        for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "#")):
                continue
            self.assertTrue((SKILL_DIR / target.split("#", 1)[0]).is_file(), target)

    def test_templates_contain_why_what_how_impact_in_order(self) -> None:
        for path in (TEMPLATE_MD, GITMESSAGE_TXT):
            text = path.read_text(encoding="utf-8")
            self.assertRegex(text, r"(?s)Why:.*What:.*How:.*Impact:")

    def test_harness_adapters_cover_antigravity_claude_code_scribe_and_headless(self) -> None:
        text = ADAPTERS_MD.read_text(encoding="utf-8")
        for token in (
            "Google Antigravity",
            "Claude Code",
            "commit-scribe",
            "read_file",
            "Read",
            "Bash",
            "define_subagent",
            "Agent",
            "--headless",
            "github_pr",
        ):
            self.assertIn(token, text)

    def test_evals_validate_passes_for_commit_message(self) -> None:
        proc = _run_py(REPO_ROOT / "scripts" / "evals.py", "validate", "--skill", "commit-message", "--json")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["skills"], 1)
        self.assertEqual(data["errors"], [])
        self.assertGreaterEqual(data["total_cases"], 9)


class TestCommitMsgCLI(unittest.TestCase):
    def test_template_and_render_produce_valid_messages(self) -> None:
        p_tpl = _run_py(CLI_SCRIPT, "template")
        self.assertEqual(p_tpl.returncode, 0, p_tpl.stderr)
        self.assertRegex(p_tpl.stdout, r"(?s)Why:.*What:.*How:.*Impact:")

        p_gm = _run_py(CLI_SCRIPT, "template", "--gitmessage")
        self.assertEqual(p_gm.returncode, 0, p_gm.stderr)
        self.assertIn("# --- Commit Authoring Checklist", p_gm.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "msg.txt"
            p_ren = _run_py(
                CLI_SCRIPT,
                "render",
                "--type",
                "feat",
                "--scope",
                "config",
                "--subject",
                "replace HTTP_TIMEOUT_SEC with millisecond HTTP_TIMEOUT_MS",
                "--why",
                "Whole-second timeouts blocked sub-second deadlines on fast internal health checks.",
                "--what",
                "Replace HTTP_TIMEOUT_SEC with HTTP_TIMEOUT_MS across client config loading.",
                "--how",
                "Parse HTTP_TIMEOUT_MS into a positive integer Duration with no legacy fallback.",
                "--impact",
                "Deployments must set HTTP_TIMEOUT_MS before upgrade; verified by 15 unit tests.",
                "--breaking",
                "HTTP_TIMEOUT_SEC is removed; set HTTP_TIMEOUT_MS in milliseconds.",
                "--refs",
                "FR-4",
                "--out",
                str(out_file),
            )
            self.assertEqual(p_ren.returncode, 0, p_ren.stderr)
            rendered = out_file.read_text(encoding="utf-8")
            self.assertIn("feat(config)!", rendered)
            self.assertIn("BREAKING CHANGE:", rendered)
            self.assertIn("Refs: FR-4", rendered)

            p_chk = _run_py(CLI_SCRIPT, "check", str(out_file), "--strict", "--json")
            self.assertEqual(p_chk.returncode, 0, p_chk.stdout + p_chk.stderr)
            data = json.loads(p_chk.stdout)
            self.assertTrue(data["ready"])
            self.assertEqual(data["status"], "READY")

    def test_check_accepts_plain_and_markdown_headers(self) -> None:
        for label, msg in (("plain", VALID_COMMIT), ("markdown", VALID_MD_COMMIT)):
            with self.subTest(label=label):
                p = _run_py(CLI_SCRIPT, "check", "-", "--strict", "--json", stdin_text=msg)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                data = json.loads(p.stdout)
                self.assertEqual(data["status"], "READY")
                self.assertEqual(list(data["sections"].keys()), ["Why", "What", "How", "Impact"])

    def test_check_rejects_invalid_messages_with_expected_codes(self) -> None:
        cases = [
            (
                "missing-section",
                VALID_COMMIT.replace("\nImpact:\n- Eliminates database expiry bursts without changing the cache API or\n  configuration schema.\n- Safe to roll back cleanly; verified by 18 passing cache unit tests.\n", "\n"),
                "E-MISSING-SECTION",
            ),
            (
                "wrong-order",
                "fix(cache): prevent stampede\n\nWhat:\n- Refresh one key at a time.\n\nWhy:\nHot keys overloaded the primary DB.\n\nHow:\n- Use a per-key lock with jitter.\n\nImpact:\n- Eliminates spikes; 18 tests pass.\n",
                "E-SECTION-ORDER",
            ),
            (
                "bad-header",
                VALID_COMMIT.replace("fix(cache): ", "updated cache: "),
                "E-HEADER",
            ),
            (
                "header-too-long",
                "feat(api): " + "a" * 70 + "\n" + VALID_COMMIT.split("\n", 1)[1],
                "E-HEADER-LEN",
            ),
            (
                "missing-blank-sep",
                "fix(cache): prevent stampede\nWhy:\nHot keys overloaded the primary DB.\n\nWhat:\n- Refresh one key at a time.\n\nHow:\n- Use a per-key lock with jitter.\n\nImpact:\n- Eliminates spikes; 18 tests pass.\n",
                "E-BLANK-SEP",
            ),
            (
                "placeholder",
                VALID_COMMIT.replace("18 passing cache unit tests", "<test-count> tests"),
                "E-PLACEHOLDER",
            ),
            (
                "vague-subject",
                "fix(cache): update files\n" + VALID_COMMIT.split("\n", 1)[1],
                "E-VAGUE-SUBJECT",
            ),
            (
                "boilerplate-impact",
                VALID_COMMIT.replace(
                    "- Eliminates database expiry bursts without changing the cache API or\n  configuration schema.\n- Safe to roll back cleanly; verified by 18 passing cache unit tests.",
                    "- N/A",
                ),
                "E-BOILERPLATE-SECTION",
            ),
            (
                "leaked-secret",
                VALID_COMMIT + "\nToken: sk_live_secretvalue123456\n",
                "E-SECRET",
            ),
            (
                "private-key",
                VALID_COMMIT + "\n-----BEGIN PRIVATE KEY-----\n",
                "E-SECRET",
            ),
        ]
        for label, text, expected_code in cases:
            with self.subTest(case=label):
                p = _run_py(CLI_SCRIPT, "check", "-", "--json", stdin_text=text)
                self.assertEqual(p.returncode, 1, f"{label}: {p.stdout} {p.stderr}")
                data = json.loads(p.stdout)
                self.assertEqual(data["status"], "NOT_READY")
                codes = {e["code"] for e in data["errors"]}
                self.assertIn(expected_code, codes, f"{label}: expected {expected_code}, got {codes}")
                self.assertNotIn("sk_live_secretvalue123456", p.stdout + p.stderr)

    def test_check_warns_and_strict_fails_on_period_long_line_and_local_path(self) -> None:
        noisy = (
            "fix(cache): prevent stampede when hot keys expire.\n\n"
            "Why:\n"
            "Concurrent misses overloaded the database and hit /Users/alice/dev/cache.py during peak load times.\n\n"
            "What:\n"
            "- Refresh one expired session key at a time.\n\n"
            "How:\n"
            "- Use a per-key single-flight lock and TTL jitter.\n\n"
            "Impact:\n"
            "- Eliminates expiry bursts; verified by 18 passing tests.\n"
        )
        p_warn = _run_py(CLI_SCRIPT, "check", "-", "--json", stdin_text=noisy)
        self.assertEqual(p_warn.returncode, 0, p_warn.stdout)
        warn_codes = {w["code"] for w in json.loads(p_warn.stdout)["warnings"]}
        self.assertEqual(warn_codes, {"W-SUBJECT-PERIOD", "W-LINE-LEN", "W-LOCAL-PATH"})

        p_strict = _run_py(CLI_SCRIPT, "check", "-", "--strict", "--json", stdin_text=noisy)
        self.assertEqual(p_strict.returncode, 1)
        err_codes = {e["code"] for e in json.loads(p_strict.stdout)["errors"]}
        self.assertTrue({"W-SUBJECT-PERIOD", "W-LINE-LEN", "W-LOCAL-PATH"}.issubset(err_codes))

    def test_inspect_flags_protected_branch_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "sample-repo"
            repo.mkdir()
            _run_git(repo, "init", "-b", "main")
            (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            _run_git(repo, "add", "app.py")
            _run_git(repo, "commit", "-q", "-m", "initial")

            secret_val = "sk_live_TOPSECRETVALUE99999"
            (repo / ".env").write_text(f"API_KEY={secret_val}\n", encoding="utf-8")
            (repo / "app.py").write_text(
                f"VALUE = 2\nTOKEN = '{secret_val}'\nPATH = '/Users/alice/work'\nbreakpoint()\n",
                encoding="utf-8",
            )
            _run_git(repo, "add", ".env", "app.py")

            p_json = _run_py(CLI_SCRIPT, "inspect", "--project", str(repo), "--staged", "--json")
            self.assertEqual(p_json.returncode, 0, p_json.stderr)
            self.assertNotIn(secret_val, p_json.stdout + p_json.stderr)

            data = json.loads(p_json.stdout)
            self.assertEqual(data["branch"], "main")
            self.assertEqual(data["mode"], "staged")
            hazard_kinds = {h["kind"] for h in data["hazards"]}
            self.assertTrue(
                {"protected_branch", "sensitive_file", "secret_pattern", "local_path", "debug_artifact"}.issubset(
                    hazard_kinds
                )
            )


class TestHarnessInstallsIncludeCommitMessage(unittest.TestCase):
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
            cc_skill = cc_proj / ".claude" / "skills" / "commit-message"
            self.assertTrue((cc_skill / "SKILL.md").is_file())
            self.assertTrue((cc_skill / "assets" / "commit-template.md").is_file())
            self.assertTrue((cc_skill / "references" / "commit-writing-guide.md").is_file())
            self.assertTrue((cc_skill / "scripts" / "commit_msg.py").is_file())
            for agent in ("orchestrator", "developer", "operator"):
                text = (cc_proj / ".claude" / "agents" / f"{agent}.md").read_text(encoding="utf-8")
                self.assertIn("commit-message", text)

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
            self.assertTrue((ag_root / "skills" / "commit-message" / "SKILL.md").is_file())
            for agent in ("orchestrator", "developer", "operator"):
                ag_text = (ag_root / "agents" / f"{agent}.md").read_text(encoding="utf-8")
                self.assertIn("skills/commit-message", ag_text)


if __name__ == "__main__":
    unittest.main()
