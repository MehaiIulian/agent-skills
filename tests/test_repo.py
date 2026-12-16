#!/usr/bin/env python3
"""Automated test suite for AI-DLC Agent Skills repository."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _frontmatter import parse_frontmatter


def run_script(script_rel: str, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / script_rel), *args],
        cwd=str(REPO_ROOT),
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )


class TestAidlcAgentSkillsRepo(unittest.TestCase):
    def test_repo_validates_cleanly(self) -> None:
        proc = run_script("scripts/validate.py", "--json")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["errors"], 0, msg=report)
        self.assertEqual(report["warnings"], 0, msg=report)

    def test_tune_check_in_sync(self) -> None:
        proc = run_script("scripts/tune.py", "apply", "--check")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

    def test_tune_cli_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = Path(tmp) / "repo"
            shutil.copytree(
                REPO_ROOT,
                copy_root,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc"),
            )

            # Switch governance mode to strict
            p_mode = run_script("scripts/tune.py", "--repo-root", str(copy_root), "set-mode", "strict")
            self.assertEqual(p_mode.returncode, 0, msg=p_mode.stderr)
            gates_md = (copy_root / "rules" / "gates.md").read_text(encoding="utf-8")
            self.assertIn("Active Mode**: `strict`", gates_md)

            # Update orchestration limits
            p_orch = run_script(
                "scripts/tune.py",
                "--repo-root",
                str(copy_root),
                "set-orchestration",
                "--max-depth",
                "2",
                "--max-parallel",
                "3",
                "--default-model",
                "flash",
                "--context-threshold-pct",
                "45",
                "--max-steps-handoff",
                "20",
            )
            self.assertEqual(p_orch.returncode, 0, msg=p_orch.stderr)
            gates_after = (copy_root / "rules" / "gates.md").read_text(encoding="utf-8")
            self.assertIn("`45%`", gates_after)
            self.assertIn("`>= 20`", gates_after)

            # Tune developer and verify prose preservation + frontmatter update
            dev_file = copy_root / "agents" / "developer.md"
            p_dev = run_script(
                "scripts/tune.py",
                "--repo-root",
                str(copy_root),
                "tune-agent",
                "developer",
                "--model",
                "pro",
                "--add-skill",
                "security-audit",
                "--instruction",
                "Always benchmark hot paths",
            )
            self.assertEqual(p_dev.returncode, 0, msg=p_dev.stderr)
            dev_text = dev_file.read_text(encoding="utf-8")
            fm, body = parse_frontmatter(dev_text)
            assert fm is not None
            self.assertEqual(fm["model"], "pro")
            self.assertIn("skills/security-audit", fm["skills"])
            self.assertIn("Always benchmark hot paths", body)
            self.assertIn("Stay Inside Your Unit Boundary", body)

            # Disable an agent and check mainAgent/subagent become false
            p_dis = run_script(
                "scripts/tune.py",
                "--repo-root",
                str(copy_root),
                "tune-agent",
                "security",
                "--disable",
            )
            self.assertEqual(p_dis.returncode, 0, msg=p_dis.stderr)
            sec_fm, _ = parse_frontmatter((copy_root / "agents" / "security.md").read_text(encoding="utf-8"))
            assert sec_fm is not None
            self.assertIs(sec_fm["mainAgent"], False)
            self.assertIs(sec_fm["subagent"], False)

            # Create a brand new specialist agent
            p_create = run_script(
                "scripts/tune.py",
                "--repo-root",
                str(copy_root),
                "create-agent",
                "perf-auditor",
                "--description",
                "Profiles CPU and memory regressions in hot paths.",
                "--phase",
                "construction",
                "--model",
                "pro",
                "--skills",
                "code-review,systematic-debugging",
                "--tools",
                "read_file,run_command,send_message",
            )
            self.assertEqual(p_create.returncode, 0, msg=p_create.stderr)
            self.assertTrue((copy_root / "agents" / "perf-auditor.md").is_file())

            # Validate modified repo copy
            p_val = run_script("scripts/validate.py", "--repo-root", str(copy_root))
            self.assertEqual(p_val.returncode, 0, msg=p_val.stdout + p_val.stderr)

            # Reset back to defaults: the custom perf-auditor agent file is removed by reset itself
            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stderr)
            self.assertFalse((copy_root / "agents" / "perf-auditor.md").exists())
            self.assertEqual(
                (copy_root / "config" / "config.json").read_text(encoding="utf-8"),
                (copy_root / "config" / "defaults.json").read_text(encoding="utf-8"),
            )

    def _copy_repo(self, tmp: str) -> Path:
        copy_root = Path(tmp) / "repo"
        shutil.copytree(
            REPO_ROOT,
            copy_root,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc"),
        )
        return copy_root

    def _bootstrap_claude_agents(self, copy_root: Path) -> None:
        """Write `.claude/agents/` like a contributor (gitignored bootstrap output) so tune syncs it.

        Runs the copy's `install.py claude-code --scope project --project <copy> --only agents` in a
        child process with a temp HOME, after dropping any copied local bootstrap (fresh-clone parity).
        """
        shutil.rmtree(copy_root / ".claude" / "agents", ignore_errors=True)
        home = copy_root.parent / "home"
        home.mkdir(exist_ok=True)
        proc = subprocess.run(
            [sys.executable, str(copy_root / "scripts" / "install.py"), "claude-code", "--scope", "project",
             "--project", str(copy_root), "--only", "agents"],
            cwd=str(copy_root), text=True, capture_output=True, check=False, env={**os.environ, "HOME": str(home)},
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertTrue((copy_root / ".claude" / "agents" / "developer.md").is_file())

    def _create_custom_agent(self, copy_root: Path, name: str) -> None:
        proc = run_script(
            "scripts/tune.py",
            "--repo-root",
            str(copy_root),
            "create-agent",
            name,
            "--description",
            "Runs schema migrations",
            "--phase",
            "construction",
            "--skills",
            "tdd-implementation",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertTrue((copy_root / "agents" / f"{name}.md").is_file())

    def _assert_validate_clean(self, copy_root: Path) -> None:
        proc = run_script("scripts/validate.py", "--repo-root", str(copy_root), "--json")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["errors"], 0, msg=proc.stdout)

    def test_tune_reset_removes_custom_agent_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._create_custom_agent(copy_root, "schema-migrator")
            # Customise a built-in agent too, so the reset has something to restore.
            p_tune = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root), "tune-agent", "developer", "--model", "pro"
            )
            self.assertEqual(p_tune.returncode, 0, msg=p_tune.stderr)

            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            self.assertFalse((copy_root / "agents" / "schema-migrator.md").exists())
            self.assertIn(
                "Removed custom agent file agents/schema-migrator.md (not in defaults).", p_reset.stdout
            )
            self.assertEqual(
                (copy_root / "config" / "config.json").read_text(encoding="utf-8"),
                (copy_root / "config" / "defaults.json").read_text(encoding="utf-8"),
            )
            dev_fm, _ = parse_frontmatter((copy_root / "agents" / "developer.md").read_text(encoding="utf-8"))
            assert dev_fm is not None
            self.assertEqual(dev_fm["model"], "inherit")
            self._assert_validate_clean(copy_root)

    def test_tune_reset_keep_custom_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._create_custom_agent(copy_root, "schema-migrator")
            p_mode = run_script("scripts/tune.py", "--repo-root", str(copy_root), "set-mode", "strict")
            self.assertEqual(p_mode.returncode, 0, msg=p_mode.stderr)
            p_tune = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root), "tune-agent", "developer", "--model", "pro"
            )
            self.assertEqual(p_tune.returncode, 0, msg=p_tune.stderr)
            old_cfg = json.loads((copy_root / "config" / "config.json").read_text(encoding="utf-8"))

            p_reset = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root), "reset", "--keep-custom-agents"
            )
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            self.assertTrue((copy_root / "agents" / "schema-migrator.md").is_file())
            self.assertNotIn("Removed custom agent file", p_reset.stdout)

            defaults = json.loads((copy_root / "config" / "defaults.json").read_text(encoding="utf-8"))
            cfg = json.loads((copy_root / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["agents"]["schema-migrator"], old_cfg["agents"]["schema-migrator"])
            for name, spec in defaults["agents"].items():
                self.assertEqual(cfg["agents"][name], spec)
            self.assertEqual(set(cfg["agents"]), set(defaults["agents"]) | {"schema-migrator"})
            for key in defaults:
                if key != "agents":
                    self.assertEqual(cfg[key], defaults[key], msg=key)
            self.assertEqual(cfg["governance"]["mode"], defaults["governance"]["mode"])
            self._assert_validate_clean(copy_root)

            p_check = run_script("scripts/tune.py", "--repo-root", str(copy_root), "apply", "--check")
            self.assertEqual(p_check.returncode, 0, msg=p_check.stdout + p_check.stderr)

    def test_tune_reset_removes_generated_claude_agent_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._bootstrap_claude_agents(copy_root)
            self._create_custom_agent(copy_root, "perf-auditor")
            claude_file = copy_root / ".claude" / "agents" / "perf-auditor.md"
            self.assertTrue(claude_file.is_file())

            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            self.assertFalse((copy_root / "agents" / "perf-auditor.md").exists())
            self.assertFalse(claude_file.exists())
            self.assertIn(
                "Removed custom agent file .claude/agents/perf-auditor.md (not in defaults).",
                p_reset.stdout,
            )
            # Built-in Claude agent files are still in place and in sync.
            self.assertTrue((copy_root / ".claude" / "agents" / "developer.md").is_file())
            p_check = run_script("scripts/tune.py", "--repo-root", str(copy_root), "apply", "--check")
            self.assertEqual(p_check.returncode, 0, msg=p_check.stdout + p_check.stderr)

    def test_tune_reset_keep_custom_agents_keeps_claude_agent_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._bootstrap_claude_agents(copy_root)
            self._create_custom_agent(copy_root, "perf-auditor")
            claude_file = copy_root / ".claude" / "agents" / "perf-auditor.md"

            p_reset = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root), "reset", "--keep-custom-agents"
            )
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            self.assertTrue((copy_root / "agents" / "perf-auditor.md").is_file())
            self.assertTrue(claude_file.is_file())
            self.assertNotIn("Removed custom agent file", p_reset.stdout)

    def test_tune_reset_does_not_follow_symlinked_claude_agent_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._bootstrap_claude_agents(copy_root)
            self._create_custom_agent(copy_root, "perf-auditor")
            outside = Path(tmp) / "outside.md"
            outside.write_text("# outside\n", encoding="utf-8")
            claude_file = copy_root / ".claude" / "agents" / "perf-auditor.md"
            claude_file.unlink()
            claude_file.symlink_to(outside)

            cfg_before = (copy_root / "config" / "config.json").read_bytes()
            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            # FR-7 / security M2: a refused custom-agent path refuses the whole reset (exit 1).
            self.assertEqual(p_reset.returncode, 1, msg=p_reset.stdout + p_reset.stderr)
            self.assertTrue(outside.is_file())
            self.assertTrue(claude_file.is_symlink())
            self.assertIn("refused to remove .claude/agents/perf-auditor.md", p_reset.stderr)
            self.assertIn("nothing changed", p_reset.stderr)
            self.assertNotIn("Traceback", p_reset.stderr)
            self.assertEqual((copy_root / "config" / "config.json").read_bytes(), cfg_before)
            self.assertTrue((copy_root / "agents" / "perf-auditor.md").is_file())

    def test_tune_reset_rejects_project_with_keep_custom_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            proj = Path(tmp) / "proj"
            proj.mkdir()
            before = (copy_root / "config" / "config.json").read_text(encoding="utf-8")
            proc = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root),
                "reset", "--project", str(proj), "--keep-custom-agents",
            )
            self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
            self.assertIn("Error:", proc.stderr)
            self.assertIn("--keep-custom-agents", proc.stderr)
            self.assertEqual((copy_root / "config" / "config.json").read_text(encoding="utf-8"), before)

    def test_tune_reset_rejects_yes_without_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            p_mode = run_script("scripts/tune.py", "--repo-root", str(copy_root), "set-mode", "strict")
            self.assertEqual(p_mode.returncode, 0, msg=p_mode.stderr)
            before = (copy_root / "config" / "config.json").read_text(encoding="utf-8")
            proc = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset", "--yes")
            self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
            self.assertIn("Error:", proc.stderr)
            self.assertIn("--yes", proc.stderr)
            self.assertEqual((copy_root / "config" / "config.json").read_text(encoding="utf-8"), before)

    def test_tune_reset_leaves_unregistered_agent_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            stray = copy_root / "agents" / "hand-written.md"
            stray.write_text("# Hand written, never registered\n", encoding="utf-8")

            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            self.assertTrue(stray.is_file())
            self.assertEqual(stray.read_text(encoding="utf-8"), "# Hand written, never registered\n")
            self.assertIn("agents/hand-written.md", p_reset.stderr)
            self.assertIn("Warning", p_reset.stderr)

    def test_tune_reset_does_not_follow_symlinked_agent_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._create_custom_agent(copy_root, "schema-migrator")
            outside = Path(tmp) / "outside-target.md"
            outside.write_text("precious content\n", encoding="utf-8")
            agent_file = copy_root / "agents" / "schema-migrator.md"
            agent_file.unlink()
            try:
                agent_file.symlink_to(outside)
            except (OSError, NotImplementedError) as exc:  # pragma: no cover - platform dependent
                self.skipTest(f"symlinks unsupported: {exc}")

            config_before = (copy_root / "config" / "config.json").read_bytes()
            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            # Security N2 (supersedes the U6 r1 warning): refused before any write, nothing changed.
            self.assertEqual(p_reset.returncode, 1, msg=p_reset.stdout + p_reset.stderr)
            # The target outside the repo is never touched or deleted.
            self.assertTrue(outside.is_file())
            self.assertEqual(outside.read_text(encoding="utf-8"), "precious content\n")
            # The symlink is refused (left as-is, not followed).
            self.assertTrue(agent_file.is_symlink())
            self.assertNotIn("Removed custom agent file agents/schema-migrator.md", p_reset.stdout)
            self.assertIn("refused to remove agents/schema-migrator.md", p_reset.stderr)
            self.assertIn("nothing changed", p_reset.stderr)
            self.assertEqual((copy_root / "config" / "config.json").read_bytes(), config_before)

    def _add_unsafe_custom_agents(self, copy_root: Path, tmp: str) -> list[str]:
        """Register custom agents whose names must never become file paths."""
        cfg_path = copy_root / "config" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        spec = cfg["agents"]["developer"]
        # The absolute name points inside the temp dir so a regression never writes to `/`.
        names = ["../escape", "Upper", "a/b", str(Path(tmp) / "abs" / "x")]
        for name in names:
            cfg["agents"][name] = dict(spec)
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return names

    def test_tune_reset_skips_unsafe_custom_agent_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            names = self._add_unsafe_custom_agents(copy_root, tmp)
            targets = [
                copy_root / "escape.md",
                copy_root / "agents" / "Upper.md",
                copy_root / "agents" / "a" / "b.md",
                Path(tmp) / "abs" / "x.md",
            ]
            for target in targets:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("keep me\n", encoding="utf-8")

            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            for target in targets:
                self.assertTrue(target.is_file(), msg=str(target))
                self.assertEqual(target.read_text(encoding="utf-8"), "keep me\n")
            for name in names:
                self.assertIn(f"skipped custom agent {name!r}", p_reset.stderr)
            self.assertNotIn("Removed custom agent file", p_reset.stdout)
            self.assertEqual(
                (copy_root / "config" / "config.json").read_text(encoding="utf-8"),
                (copy_root / "config" / "defaults.json").read_text(encoding="utf-8"),
            )

    def test_tune_reset_keep_custom_agents_drops_unsafe_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            names = self._add_unsafe_custom_agents(copy_root, tmp)

            p_reset = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root), "reset", "--keep-custom-agents"
            )
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            for name in names:
                self.assertIn(f"not keeping custom agent {name!r}", p_reset.stderr)
            defaults = json.loads((copy_root / "config" / "defaults.json").read_text(encoding="utf-8"))
            cfg = json.loads((copy_root / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(set(cfg["agents"]), set(defaults["agents"]))
            # No agent document was rendered outside agents/ or into a subdirectory.
            self.assertFalse((copy_root / "escape.md").exists())
            self.assertFalse((copy_root / "agents" / "Upper.md").exists())
            self.assertFalse((copy_root / "agents" / "a").exists())
            self.assertFalse((Path(tmp) / "abs").exists())
            self.assertIn("Reset config to defaults (kept 0 custom agent(s)).", p_reset.stdout)
            self._assert_validate_clean(copy_root)

    def test_tune_reset_keep_custom_agents_warns_missing_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._create_custom_agent(copy_root, "schema-migrator")
            cfg_path = copy_root / "config" / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["agents"]["schema-migrator"]["skills"].append("no-such-skill")
            cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

            p_reset = run_script(
                "scripts/tune.py", "--repo-root", str(copy_root), "reset", "--keep-custom-agents"
            )
            self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
            self.assertIn("'schema-migrator'", p_reset.stderr)
            self.assertIn("'no-such-skill'", p_reset.stderr)
            self.assertNotIn("'tdd-implementation'", p_reset.stderr)
            self.assertIn("Reset config to defaults (kept 1 custom agent(s)).", p_reset.stdout)

            p_plain = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            self.assertEqual(p_plain.returncode, 0, msg=p_plain.stdout + p_plain.stderr)
            self.assertIn("Reset config to defaults. Synced", p_plain.stdout)

    def test_tune_reset_refuses_symlinked_agents_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            self._create_custom_agent(copy_root, "schema-migrator")
            outside_dir = Path(tmp) / "outside-agents"
            (copy_root / "agents").rename(outside_dir)
            try:
                (copy_root / "agents").symlink_to(outside_dir, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:  # pragma: no cover - platform dependent
                self.skipTest(f"symlinks unsupported: {exc}")
            target = outside_dir / "schema-migrator.md"
            original = target.read_text(encoding="utf-8")

            config_before = (copy_root / "config" / "config.json").read_bytes()
            p_reset = run_script("scripts/tune.py", "--repo-root", str(copy_root), "reset")
            # Security N2: writes never go through a symlinked agents/; refused, nothing changed.
            self.assertEqual(p_reset.returncode, 1, msg=p_reset.stdout + p_reset.stderr)
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(encoding="utf-8"), original)
            self.assertEqual((copy_root / "config" / "config.json").read_bytes(), config_before)
            self.assertNotIn("Removed custom agent file", p_reset.stdout)
            self.assertIn("agents/schema-migrator.md", p_reset.stderr)
            self.assertIn("agents directory is a symlink", p_reset.stderr)

    def test_tune_reset_tolerates_unreadable_config(self) -> None:
        cases = {
            "missing": None,
            "invalid-json": "{not json\n",
            "list-root": "[]\n",
            "agents-not-dict": json.dumps({"agents": ["schema-migrator"]}) + "\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            copy_root = self._copy_repo(tmp)
            cfg_path = copy_root / "config" / "config.json"
            defaults_text = (copy_root / "config" / "defaults.json").read_text(encoding="utf-8")
            for label, content in cases.items():
                for extra in ([], ["--keep-custom-agents"]):
                    with self.subTest(config=label, args=extra):
                        if content is None:
                            cfg_path.unlink(missing_ok=True)
                        else:
                            cfg_path.write_text(content, encoding="utf-8")
                        p_reset = run_script(
                            "scripts/tune.py", "--repo-root", str(copy_root), "reset", *extra
                        )
                        self.assertEqual(p_reset.returncode, 0, msg=p_reset.stdout + p_reset.stderr)
                        self.assertIn("Warning", p_reset.stderr)
                        self.assertIn("config.json", p_reset.stderr)
                        self.assertNotIn("Removed custom agent file", p_reset.stdout)
                        self.assertEqual(
                            json.loads(cfg_path.read_text(encoding="utf-8")), json.loads(defaults_text)
                        )

    def test_aidlc_state_gates_and_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "sample-app"
            proj.mkdir()

            # Balanced mode workflow with collision & gate checks
            p_init = run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj),
                "--title",
                "Token Service",
                "--intent",
                "Add rotating JWT tokens",
                "--mode",
                "balanced",
            )
            self.assertEqual(p_init.returncode, 0, msg=p_init.stderr)

            p_tri = run_script(
                "scripts/state.py",
                "triage",
                "--project",
                str(proj),
                "--depth",
                "standard",
                "--rationale",
                "Security-sensitive multi-file auth feature",
            )
            self.assertEqual(p_tri.returncode, 0, msg=p_tri.stderr)

            # Register disjoint unit U1
            p_u1 = run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U1",
                "--title",
                "Token issuer",
                "--owner",
                "developer",
                "--files",
                "src/auth/tokens.py,tests/test_tokens.py",
                "--skills",
                "tdd-implementation",
            )
            self.assertEqual(p_u1.returncode, 0, msg=p_u1.stderr)

            # Overlapping file in U2 must fail unless --allow-overlap
            p_u2_fail = run_script(
                "scripts/state.py",
                "register-unit",
                "--project",
                str(proj),
                "--id",
                "U2",
                "--title",
                "Token middleware",
                "--owner",
                "developer",
                "--files",
                "src/auth/tokens.py,src/auth/mw.py",
            )
            self.assertNotEqual(p_u2_fail.returncode, 0)
            self.assertIn("collision", p_u2_fail.stderr.lower())

            # Auto-approving inception -> construction in balanced mode must fail (requires human)
            p_gate1_fail = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            self.assertNotEqual(p_gate1_fail.returncode, 0)

            from _signoff_helper import record_test_signoff

            record_test_signoff(proj, "inception_to_construction")
            p_gate1_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "construction",
                "--approved-by",
                "human",
            )
            self.assertEqual(p_gate1_ok.returncode, 0, msg=p_gate1_ok.stderr)

            # Record peer handoff and check files created
            p_ho = run_script(
                "scripts/state.py",
                "record-handoff",
                "--project",
                str(proj),
                "--from",
                "developer",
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
                "Implemented token rotation with 10 tests passing.",
            )
            self.assertEqual(p_ho.returncode, 0, msg=p_ho.stderr)
            self.assertTrue((proj / ".aidlc" / "handoffs" / "H001-developer-to-verifier.json").is_file())
            self.assertTrue((proj / ".aidlc" / "handoffs" / "H001-developer-to-verifier.md").is_file())

            # Advancing construction -> operation fails while U1 is pending
            p_gate2_incomplete = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertNotEqual(p_gate2_incomplete.returncode, 0)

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
            self.assertEqual(p_upd.returncode, 0, msg=p_upd.stderr)

            p_ver_ok = run_script(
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
                "Verifier approved U1 tests and implementation.",
            )
            self.assertEqual(p_ver_ok.returncode, 0, msg=p_ver_ok.stderr)

            p_gate2_ok = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(proj),
                "--to",
                "operation",
                "--approved-by",
                "verifier",
            )
            self.assertEqual(p_gate2_ok.returncode, 0, msg=p_gate2_ok.stderr)

            # Strict mode check: fast-track cannot skip inception; verifier cannot clear construction->operation
            strict_proj = Path(tmp) / "strict-app"
            strict_proj.mkdir()
            self.assertEqual(
                run_script(
                    "scripts/state.py",
                    "init",
                    "--project",
                    str(strict_proj),
                    "--title",
                    "Strict Change",
                    "--mode",
                    "strict",
                ).returncode,
                0,
            )
            run_script(
                "scripts/state.py",
                "triage",
                "--project",
                str(strict_proj),
                "--depth",
                "fast-track",
                "--rationale",
                "Tiny typo",
            )
            strict_state = json.loads((strict_proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(strict_state["phase"], "inception")

            # Autonomous mode check: auto clears inception -> construction
            auto_proj = Path(tmp) / "auto-app"
            auto_proj.mkdir()
            run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(auto_proj),
                "--title",
                "Auto Feature",
                "--mode",
                "autonomous",
                "--depth",
                "standard",
            )
            p_auto = run_script(
                "scripts/state.py",
                "advance",
                "--project",
                str(auto_proj),
                "--to",
                "construction",
                "--approved-by",
                "auto",
            )
            self.assertEqual(p_auto.returncode, 0, msg=p_auto.stderr)

    def test_install_and_uninstall_all_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Antigravity user-scope (copy) & project-scope (symlink)
            agy_user_dir = root / "agy_plugins"
            p_agy_u = run_script(
                "scripts/install.py",
                "antigravity",
                "--target-dir",
                str(agy_user_dir),
                "--method",
                "copy",
            )
            self.assertEqual(p_agy_u.returncode, 0, msg=p_agy_u.stderr)
            installed_plugin = agy_user_dir / "agent-skills"
            self.assertTrue((installed_plugin / "plugin.json").is_file())
            self.assertFalse((installed_plugin / "tests").exists())
            self.assertEqual(
                run_script("scripts/install.py", "antigravity", "--target-dir", str(agy_user_dir), "--uninstall").returncode,
                0,
            )
            self.assertFalse(installed_plugin.exists())

            agy_proj = root / "agy_proj"
            agy_proj.mkdir()
            p_agy_p = run_script(
                "scripts/install.py",
                "antigravity",
                "--scope",
                "project",
                "--project",
                str(agy_proj),
                "--method",
                "symlink",
            )
            self.assertEqual(p_agy_p.returncode, 0, msg=p_agy_p.stderr)
            # U5/U6: the symlink method composes a real plugin dir (top-level plugin.json from
            # harnesses/antigravity/) whose shipped entries are live symlinks into the repo.
            agy_plugin = agy_proj / ".agents" / "plugins" / "agent-skills"
            self.assertTrue(agy_plugin.is_dir() and not agy_plugin.is_symlink())
            self.assertTrue((agy_plugin / "skills").is_symlink())
            self.assertEqual((agy_plugin / "skills").resolve(), (REPO_ROOT / "skills").resolve())
            run_script(
                "scripts/install.py",
                "antigravity",
                "--scope",
                "project",
                "--project",
                str(agy_proj),
                "--uninstall",
            )
            self.assertFalse((agy_proj / ".agents" / "plugins" / "agent-skills").exists())

            # 2. Claude Code translation check
            claude_dir = root / "claude_home"
            p_cc = run_script(
                "scripts/install.py",
                "claude-code",
                "--target-dir",
                str(claude_dir),
                "--method",
                "copy",
            )
            self.assertEqual(p_cc.returncode, 0, msg=p_cc.stderr)
            self.assertTrue((claude_dir / "skills" / "workflow" / "SKILL.md").is_file())
            self.assertTrue((claude_dir / "rules" / "aidlc.md").is_file())
            cc_dev_fm, _ = parse_frontmatter((claude_dir / "agents" / "developer.md").read_text(encoding="utf-8"))
            assert cc_dev_fm is not None
            self.assertNotIn("mainAgent", cc_dev_fm)
            self.assertNotIn("subagent", cc_dev_fm)
            self.assertIn("Read", cc_dev_fm["tools"])
            self.assertIn("Bash", cc_dev_fm["tools"])
            self.assertIn("Agent", cc_dev_fm["tools"])
            run_script("scripts/install.py", "claude-code", "--target-dir", str(claude_dir), "--uninstall")
            self.assertFalse((claude_dir / "skills" / "workflow").exists())
            self.assertFalse((claude_dir / "agents" / "developer.md").exists())

    def test_hook_gate_guard_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "hook_proj"
            proj.mkdir()
            run_script(
                "scripts/state.py",
                "init",
                "--project",
                str(proj),
                "--title",
                "Hook Test",
                "--mode",
                "strict",
                "--depth",
                "standard",
            )

            # SessionStart injects context
            p_start = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "SessionStart",
                        "cwd": str(proj),
                        "workspacePaths": [str(proj)],
                    }
                ),
            )
            self.assertEqual(p_start.returncode, 0)
            out_start = json.loads(p_start.stdout)
            self.assertIn("injectSteps", out_start)
            self.assertIn("Hook Test", out_start["injectSteps"][0]["systemMessage"]["systemMessage"])

            # PreToolUse in strict+inception outside .aidlc/ returns ask
            p_ask = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "t1",
                            "name": "edit_file",
                            "args": {"Path": str(proj / "src" / "app.py")},
                        },
                    }
                ),
            )
            self.assertEqual(p_ask.returncode, 0)
            self.assertEqual(json.loads(p_ask.stdout).get("decision"), "ask")

            # PreToolUse inside .aidlc/ is allowed ({})
            p_aidlc = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "t2",
                            "name": "write_file",
                            "args": {"Path": str(proj / ".aidlc" / "inception" / "design.md")},
                        },
                    }
                ),
            )
            self.assertEqual(p_aidlc.returncode, 0)
            self.assertEqual(json.loads(p_aidlc.stdout), {})

            # Advance to construction -> edits outside .aidlc/ return {}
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
            p_constr = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(proj),
                        "toolCall": {
                            "id": "t3",
                            "name": "edit_file",
                            "args": {"Path": str(proj / "src" / "app.py")},
                        },
                    }
                ),
            )
            self.assertEqual(p_constr.returncode, 0)
            self.assertEqual(json.loads(p_constr.stdout), {})

            # PreInvocation below 50% threshold / steps returns {}
            small_transcript = Path(tmp) / "small_transcript.jsonl"
            small_transcript.write_text("x" * 1000, encoding="utf-8")
            p_pre_ok = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreInvocation",
                        "cwd": str(proj),
                        "initialNumSteps": 5,
                        "transcriptPath": str(small_transcript),
                    }
                ),
            )
            self.assertEqual(p_pre_ok.returncode, 0)
            self.assertEqual(json.loads(p_pre_ok.stdout), {})

            # PreInvocation at >= 25 steps triggers 50% context rotation systemMessage
            p_pre_steps = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreInvocation",
                        "cwd": str(proj),
                        "initialNumSteps": 25,
                        "transcriptPath": str(small_transcript),
                    }
                ),
            )
            self.assertEqual(p_pre_steps.returncode, 0)
            out_steps = json.loads(p_pre_steps.stdout)
            self.assertIn("CONTEXT ROTATION GUARD", out_steps["injectSteps"][0]["systemMessage"]["systemMessage"])

            # PreInvocation with transcript >= 50% of 200k token budget (~400KB) triggers rotation
            big_transcript = Path(tmp) / "big_transcript.jsonl"
            big_transcript.write_text("x" * 420000, encoding="utf-8")
            p_pre_size = run_script(
                "scripts/hooks/gate_guard.py",
                stdin_text=json.dumps(
                    {
                        "hookEventName": "PreInvocation",
                        "cwd": str(proj),
                        "initialNumSteps": 3,
                        "transcriptPath": str(big_transcript),
                    }
                ),
            )
            self.assertEqual(p_pre_size.returncode, 0)
            out_size = json.loads(p_pre_size.stdout)
            self.assertIn("CONTEXT ROTATION GUARD", out_size["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Malformed stdin fails open cleanly
            p_bad = run_script("scripts/hooks/gate_guard.py", stdin_text="{not valid json")
            self.assertEqual(p_bad.returncode, 0)
            self.assertEqual(json.loads(p_bad.stdout), {})


if __name__ == "__main__":
    unittest.main()
