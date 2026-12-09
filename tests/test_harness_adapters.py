#!/usr/bin/env python3
"""Harness adapters: per-harness tool/model mapping, Claude Code role + hook install,
dual-harness gate_guard output, fast-track conductor authoring setting, and
repo-local `.claude/agents/` sync."""

from __future__ import annotations

import json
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

import install  # noqa: E402
from _frontmatter import CODEX_START_MARKER, parse_frontmatter  # noqa: E402


def run_script(script_rel: str, *args: str, stdin_text: str | None = None, root: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(root / script_rel), *args],
        cwd=str(root),
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )


def copy_repo(dst: Path) -> Path:
    shutil.copytree(
        REPO_ROOT,
        dst,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc"),
    )
    return dst


def guard(payload: dict) -> dict:
    proc = run_script("scripts/hooks/gate_guard.py", stdin_text=json.dumps(payload))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class TestHarnessToolMapping(unittest.TestCase):
    def test_every_antigravity_tool_is_mapped_for_every_harness(self) -> None:
        from _frontmatter import VALID_ANTIGRAVITY_TOOLS

        for harness, tool_map in install.HARNESS_TOOL_MAPS.items():
            for tool in VALID_ANTIGRAVITY_TOOLS:
                self.assertIn(tool, tool_map, msg=f"{harness} missing mapping for {tool}")
                names, note = tool_map[tool]
                self.assertTrue(names or note, msg=f"{harness}.{tool} needs a target or a note")

    def test_claude_export_maps_models_and_appends_tool_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "claude"
            install.install_claude_code(
                repo_root=REPO_ROOT, scope="user", project=None, target_dir=dst,
                method="copy", dry_run=False, uninstall=False, force=True,
            )
            expected_models = {"security": "opus", "architect": "opus", "researcher": "haiku"}
            for agent in ("orchestrator", "developer", "verifier", "operator", "security", "architect", "researcher"):
                fm, body = parse_frontmatter((dst / "agents" / f"{agent}.md").read_text(encoding="utf-8"))
                self.assertEqual(fm.get("model"), expected_models.get(agent), msg=agent)
                self.assertIn("## Harness Tool Mapping (Claude Code)", body)
            _, researcher_body = parse_frontmatter((dst / "agents" / "researcher.md").read_text(encoding="utf-8"))
            self.assertIn("| `send_message` | _none_ |", researcher_body)

    def test_cursor_and_codex_exports_carry_their_own_tool_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cursor = Path(tmp) / "cursor"
            install.install_cursor(
                repo_root=REPO_ROOT, scope="project", project=None, target_dir=cursor,
                method="copy", dry_run=False, uninstall=False, force=True,
            )
            dev = (cursor / "agents" / "developer.md").read_text(encoding="utf-8")
            self.assertIn("## Harness Tool Mapping (Cursor)", dev)
            self.assertNotIn("(Claude Code)", dev)

            codex = Path(tmp) / "codex"
            install.install_codex(
                repo_root=REPO_ROOT, scope="user", project=None, target_dir=codex,
                method="copy", dry_run=False, uninstall=False, force=True,
            )
            agents_md = (codex / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(CODEX_START_MARKER, agents_md)
            self.assertIn("## Harness Tool Mapping (Codex)", agents_md)
            self.assertIn("`apply_patch`", agents_md)

    def test_antigravity_copy_excludes_claude_only_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            (repo / ".claude" / "agents").mkdir(parents=True, exist_ok=True)
            (repo / "CLAUDE.md").write_text("# local\n", encoding="utf-8")
            dst = Path(tmp) / "agy"
            install.install_antigravity(
                repo_root=repo, scope="user", project=None, target_dir=dst,
                method="copy", dry_run=False, uninstall=False, force=True,
            )
            plugin = dst / "agent-skills"
            self.assertTrue((plugin / "plugin.json").is_file())
            self.assertFalse((plugin / ".claude").exists())
            self.assertFalse((plugin / "CLAUDE.md").exists())


class TestClaudeComponentsAndHooks(unittest.TestCase):
    def test_only_agents_and_with_hooks_preserve_existing_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "claude"
            base.mkdir()
            settings = base / "settings.json"
            user_hook = {"type": "command", "command": "echo keep-me"}
            settings.write_text(
                json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [user_hook]}]}}),
                encoding="utf-8",
            )
            p = run_script("scripts/install.py", "claude-code", "--target-dir", str(base), "--only", "agents", "--with-hooks")
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertTrue((base / "agents" / "verifier.md").is_file())
            self.assertFalse((base / "skills").exists())
            self.assertFalse((base / "rules").exists())

            data = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(data["permissions"], {"allow": ["Bash(ls)"]})
            pre = data["hooks"]["PreToolUse"]
            self.assertIn({"matcher": "Bash", "hooks": [user_hook]}, pre)
            ours = [g for g in pre if g.get("matcher") == install.CLAUDE_HOOK_FILE_MATCHER]
            self.assertEqual(len(ours), 1)
            self.assertIn("gate_guard.py", ours[0]["hooks"][0]["command"])
            self.assertIn("SessionStart", data["hooks"])

            # Re-install is idempotent (no duplicate hook groups).
            run_script("scripts/install.py", "claude-code", "--target-dir", str(base), "--only", "hooks")
            data2 = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(data, data2)

            # Uninstalling hooks removes only ours.
            p_un = run_script("scripts/install.py", "claude-code", "--target-dir", str(base), "--only", "hooks", "--uninstall")
            self.assertEqual(p_un.returncode, 0, msg=p_un.stderr)
            data3 = json.loads(settings.read_text(encoding="utf-8"))
            self.assertEqual(data3["hooks"], {"PreToolUse": [{"matcher": "Bash", "hooks": [user_hook]}]})
            self.assertTrue((base / "agents" / "verifier.md").is_file())

    def test_component_flags_rejected_for_other_targets_and_unknown_values(self) -> None:
        p = run_script("scripts/install.py", "cursor", "--project", "/nonexistent", "--only", "agents", "--dry-run")
        self.assertEqual(p.returncode, 1)
        p2 = run_script("scripts/install.py", "claude-code", "--target-dir", "/nonexistent", "--only", "bogus", "--dry-run")
        self.assertEqual(p2.returncode, 1)

    def test_hook_command_is_project_relative_only_for_self_install(self) -> None:
        self.assertIn("$CLAUDE_PROJECT_DIR", install.claude_hook_command(REPO_ROOT, REPO_ROOT, "project", None))
        absolute = str(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py")
        for args in (
            (Path("/some/other/project"), "project", None),
            (REPO_ROOT, "user", None),  # user scope must never get a project-relative path
            (REPO_ROOT, "project", Path("/tmp/x")),  # explicit target dir
        ):
            cmd = install.claude_hook_command(REPO_ROOT, *args)
            self.assertNotIn("$CLAUDE_PROJECT_DIR", cmd, msg=args)
            self.assertIn(absolute, cmd, msg=args)

    def test_user_scope_with_project_flag_writes_absolute_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "claude"
            logs = install.install_claude_code(
                repo_root=REPO_ROOT, scope="user", project=REPO_ROOT, target_dir=base,
                method="copy", dry_run=False, uninstall=False, force=True,
                components=frozenset({"hooks"}),
            )
            self.assertTrue(logs)
            text = (base / "settings.json").read_text(encoding="utf-8")
            self.assertNotIn("$CLAUDE_PROJECT_DIR", text)

    def test_bad_settings_fail_before_any_write(self) -> None:
        for bad in (
            "{not json",
            "[1, 2]",
            '{"hooks": [1]}',
            '{"hooks": "x"}',
            '{"hooks": {"PreToolUse": {"a": 1}}}',
        ):
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp) / "claude"
                base.mkdir()
                (base / "settings.json").write_text(bad, encoding="utf-8")
                p = run_script("scripts/install.py", "claude-code", "--target-dir", str(base), "--with-hooks")
                self.assertEqual(p.returncode, 1, msg=bad)
                self.assertEqual(sorted(x.name for x in base.iterdir()), ["settings.json"], msg=bad)
                self.assertEqual((base / "settings.json").read_text(encoding="utf-8"), bad)

    def test_project_flag_defaults_to_project_scope_not_home(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = Path(tmp) / "proj"
            home.mkdir()
            proj.mkdir()
            env = {**os.environ, "HOME": str(home)}
            p = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "claude-code",
                 "--project", str(proj), "--only", "hooks"],
                cwd=str(REPO_ROOT), env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertTrue((proj / ".claude" / "settings.json").is_file())
            self.assertFalse((home / ".claude").exists())

            # An explicit --scope user still wins.
            p_user = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "install.py"), "claude-code",
                 "--scope", "user", "--project", str(proj), "--only", "hooks"],
                cwd=str(REPO_ROOT), env=env, text=True, capture_output=True, check=False,
            )
            self.assertEqual(p_user.returncode, 0, msg=p_user.stderr)
            self.assertTrue((home / ".claude" / "settings.json").is_file())

    def test_merge_tolerates_odd_user_groups(self) -> None:
        settings = {"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": None},
            {"matcher": "Read", "hooks": []},
        ], "SessionStart": None}}
        merged = install.merge_claude_hooks(settings, "python3 /x/scripts/hooks/gate_guard.py")
        self.assertIn({"matcher": "Bash", "hooks": None}, merged["hooks"]["PreToolUse"])
        self.assertIn({"matcher": "Read", "hooks": []}, merged["hooks"]["PreToolUse"])
        self.assertEqual(len(merged["hooks"]["SessionStart"]), 1)
        removed = install.merge_claude_hooks(merged, None)
        # User groups survive intact; a null event we filled and then emptied is dropped (same meaning).
        self.assertEqual(removed["hooks"]["PreToolUse"], settings["hooks"]["PreToolUse"])
        self.assertNotIn("gate_guard", json.dumps(removed))

    def test_spawning_roles_are_told_they_cannot_nest(self) -> None:
        for name in ("developer.md", "architect.md", "orchestrator.md"):
            body = install.render_claude_agents(REPO_ROOT)[name]
            self.assertIn("As a subagent you cannot spawn", body, msg=name)

    def test_committed_claude_roles_match_agents(self) -> None:
        claude_agents = REPO_ROOT / ".claude" / "agents"
        self.assertTrue(claude_agents.is_dir())
        for name, content in install.render_claude_agents(REPO_ROOT).items():
            self.assertEqual((claude_agents / name).read_text(encoding="utf-8"), content, msg=name)
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        cmds = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
        self.assertTrue(cmds and all("$CLAUDE_PROJECT_DIR" in c for c in cmds))


class TestGateGuardDualHarness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self._tmp.name) / "proj"
        self.proj.mkdir()
        p = run_script("scripts/state.py", "init", "--project", str(self.proj), "--title", "Dual", "--mode", "strict", "--depth", "standard")
        self.assertEqual(p.returncode, 0, msg=p.stderr)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_claude_session_start_returns_additional_context(self) -> None:
        out = guard({"hook_event_name": "SessionStart", "cwd": str(self.proj), "source": "startup"})
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "SessionStart")
        self.assertIn("Dual", ctx["additionalContext"])
        self.assertNotIn("injectSteps", out)

    def test_claude_pre_tool_use_asks_outside_aidlc_and_allows_inside(self) -> None:
        out = guard({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "src" / "app.py")},
        })
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        self.assertIn("Inception", out["hookSpecificOutput"]["permissionDecisionReason"])

        inside = guard({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Write",
            "tool_input": {"file_path": str(self.proj / ".aidlc" / "inception" / "requirements.md")},
        })
        self.assertEqual(inside, {})

        notebook = guard({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "NotebookEdit",
            "tool_input": {"notebook_path": str(self.proj / "nb.ipynb")},
        })
        self.assertEqual(notebook["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_claude_rollback_message_names_claude_tool(self) -> None:
        state_file = self.proj / ".aidlc" / "state.json"
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state["phase"] = "construction"
        state["pending_rollback_review"] = {"id": "R001", "from_phase": "operation", "to_phase": "construction", "reason": "x"}
        state_file.write_text(json.dumps(state), encoding="utf-8")
        out = guard({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "src" / "app.py")},
        })
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("AskUserQuestion", reason)
        self.assertNotIn("ask_question", reason)

    def test_antigravity_payloads_keep_native_format(self) -> None:
        out = guard({
            "hookEventName": "PreToolUse", "cwd": str(self.proj),
            "toolCall": {"name": "edit_file", "args": {"Path": str(self.proj / "src" / "app.py")}},
        })
        self.assertEqual(out["decision"], "ask")
        self.assertNotIn("hookSpecificOutput", out)

    def test_claude_payload_without_state_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(guard({"hook_event_name": "SessionStart", "cwd": empty}), {})


class TestFastTrackConductorAuthoring(unittest.TestCase):
    def test_setting_is_rendered_and_tunable(self) -> None:
        gates = (REPO_ROOT / "rules" / "gates.md").read_text(encoding="utf-8")
        self.assertIn("**Fast-Track Conductor Authoring**: `enabled`", gates)
        self.assertIn("Fast-Track Authoring Exception", (REPO_ROOT / "agents" / "orchestrator.md").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            p = run_script("scripts/tune.py", "--repo-root", str(repo), "set-orchestration", "--fast-track-self-author", "false", root=repo)
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            cfg = json.loads((repo / "config" / "config.json").read_text(encoding="utf-8"))
            self.assertFalse(cfg["orchestration"]["fast_track_conductor_may_author"])
            self.assertIn("**Fast-Track Conductor Authoring**: `disabled`", (repo / "rules" / "gates.md").read_text(encoding="utf-8"))
            self.assertEqual(run_script("scripts/validate.py", "--repo-root", str(repo), root=repo).returncode, 0)

    def test_validate_rejects_non_boolean_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            cfg_path = repo / "config" / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["orchestration"]["fast_track_conductor_may_author"] = "yes"
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            p = run_script("scripts/validate.py", "--repo-root", str(repo), root=repo)
            self.assertEqual(p.returncode, 1)
            self.assertIn("fast_track_conductor_may_author must be boolean", p.stdout)


class TestRepoLocalClaudeAgentSync(unittest.TestCase):
    def test_tune_regenerates_claude_agents_and_validate_flags_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            claude_agents = repo / ".claude" / "agents"
            custom = claude_agents / "my-own-agent.md"
            custom.write_text("---\nname: my-own-agent\n---\nmine\n", encoding="utf-8")

            p = run_script("scripts/tune.py", "--repo-root", str(repo), "set-mode", "strict", root=repo)
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertIn("Governance Mode**: `strict`", (claude_agents / "developer.md").read_text(encoding="utf-8"))

            p_dis = run_script("scripts/tune.py", "--repo-root", str(repo), "tune-agent", "security", "--disable", root=repo)
            self.assertEqual(p_dis.returncode, 0, msg=p_dis.stderr)
            self.assertFalse((claude_agents / "security.md").exists())
            self.assertTrue(custom.is_file(), "unmanaged Claude agents must be left alone")
            self.assertEqual(run_script("scripts/tune.py", "--repo-root", str(repo), "apply", "--check", root=repo).returncode, 0)

            (claude_agents / "verifier.md").write_text("tampered\n", encoding="utf-8")
            p_val = run_script("scripts/validate.py", "--repo-root", str(repo), root=repo)
            self.assertEqual(p_val.returncode, 1)
            self.assertIn(".claude/agents/verifier.md", p_val.stdout)

    def test_no_claude_dir_means_no_claude_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            shutil.rmtree(repo / ".claude")
            p = run_script("scripts/tune.py", "--repo-root", str(repo), "set-mode", "strict", root=repo)
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertFalse((repo / ".claude").exists())


if __name__ == "__main__":
    unittest.main()
