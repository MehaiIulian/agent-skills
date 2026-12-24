#!/usr/bin/env python3
"""Harness adapters: per-harness tool/model mapping, Claude Code role + hook install,
dual-harness gate_guard output, fast-track conductor authoring setting, and
repo-local `.claude/agents/` sync."""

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

sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402

# The PreToolUse matcher of the Claude Code overlay (was install.CLAUDE_HOOK_FILE_MATCHER).
CLAUDE_HOOK_FILE_MATCHER = next(
    e["matcher"] for e in H.overlay("claude-code")["hooks"]["events"] if e["event"] == "PreToolUse"
)
from _frontmatter import parse_frontmatter  # noqa: E402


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


def bootstrap_claude_agents(repo: Path) -> Path:
    """Write `<repo>/.claude/agents/` the way a contributor does (gitignored bootstrap output, D8).

    Runs the documented `install.py claude-code --scope project --project <repo> --only agents` of
    that repo in a child process with a temp HOME. Any copied local bootstrap is removed first, so
    the result is the same in a worktree and in a fresh clone.
    """
    shutil.rmtree(repo / ".claude" / "agents", ignore_errors=True)
    home = repo.parent / "home"
    home.mkdir(exist_ok=True)
    proc = subprocess.run(
        [sys.executable, str(repo / "scripts" / "install.py"), "claude-code", "--scope", "project",
         "--project", str(repo), "--only", "agents"],
        cwd=str(repo), text=True, capture_output=True, check=False, env={**os.environ, "HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return repo / ".claude" / "agents"


def guard(payload: dict) -> dict:
    return guard_env(payload)  # never inherit the caller's CLAUDE_PROJECT_DIR


class TestHarnessToolMapping(unittest.TestCase):
    def test_every_antigravity_tool_is_mapped_for_every_harness(self) -> None:
        from _frontmatter import VALID_ANTIGRAVITY_TOOLS

        # U6: the per-harness tool maps moved from install.HARNESS_TOOL_MAPS to the overlays.
        for harness in ("claude-code",):
            tool_map = H.overlay(harness)["tools"]["map"]
            for tool in VALID_ANTIGRAVITY_TOOLS:
                self.assertIn(tool, tool_map, msg=f"{harness} missing mapping for {tool}")
                names, note = tool_map[tool]["native"], tool_map[tool]["note"]
                self.assertTrue(names or note, msg=f"{harness}.{tool} needs a target or a note")

    def test_claude_export_maps_models_and_appends_tool_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "claude"
            H.install_claude_code(
                repo_root=REPO_ROOT, scope="user", project=None, target_dir=dst,
                method="copy", dry_run=False, uninstall=False, force=True,
            )
            expected_models = {"security": "opus", "architect": "opus", "researcher": "haiku"}
            for agent in ("orchestrator", "designer", "developer", "verifier", "operator", "security", "architect", "researcher"):
                fm, body = parse_frontmatter((dst / "agents" / f"{agent}.md").read_text(encoding="utf-8"))
                self.assertEqual(fm.get("model"), expected_models.get(agent), msg=agent)
                self.assertIn("## Harness Tool Mapping (Claude Code)", body)
            _, researcher_body = parse_frontmatter((dst / "agents" / "researcher.md").read_text(encoding="utf-8"))
            self.assertIn("| `send_message` | _none_ |", researcher_body)

    def test_antigravity_copy_excludes_claude_only_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            (repo / ".claude" / "agents").mkdir(parents=True, exist_ok=True)
            (repo / "CLAUDE.md").write_text("# local\n", encoding="utf-8")
            dst = Path(tmp) / "agy"
            H.install_antigravity(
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
            ours = [g for g in pre if g.get("matcher") == CLAUDE_HOOK_FILE_MATCHER]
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
        p = run_script("scripts/install.py", "antigravity", "--target-dir", "/nonexistent", "--only", "agents", "--dry-run")
        self.assertEqual(p.returncode, 1)
        p2 = run_script("scripts/install.py", "claude-code", "--target-dir", "/nonexistent", "--only", "bogus", "--dry-run")
        self.assertEqual(p2.returncode, 1)

    def test_hook_command_is_project_relative_only_for_self_install(self) -> None:
        self.assertIn("$CLAUDE_PROJECT_DIR", H.claude_hook_command(REPO_ROOT, REPO_ROOT, "project", None))
        absolute = str(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py")
        for args in (
            (Path("/some/other/project"), "project", None),
            (REPO_ROOT, "user", None),  # user scope must never get a project-relative path
            (REPO_ROOT, "project", Path("/tmp/x")),  # explicit target dir
        ):
            cmd = H.claude_hook_command(REPO_ROOT, *args)
            self.assertNotIn("$CLAUDE_PROJECT_DIR", cmd, msg=args)
            self.assertIn(absolute, cmd, msg=args)

    def test_user_scope_with_project_flag_writes_absolute_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "claude"
            logs = H.install_claude_code(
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
        merged = H.merge_claude_hooks(settings, "python3 /x/scripts/hooks/gate_guard.py")
        self.assertIn({"matcher": "Bash", "hooks": None}, merged["hooks"]["PreToolUse"])
        self.assertIn({"matcher": "Read", "hooks": []}, merged["hooks"]["PreToolUse"])
        self.assertEqual(len(merged["hooks"]["SessionStart"]), 1)
        removed = H.merge_claude_hooks(merged, None)
        # User groups survive intact; a null event we filled and then emptied is dropped (same meaning).
        self.assertEqual(removed["hooks"]["PreToolUse"], settings["hooks"]["PreToolUse"])
        self.assertNotIn("gate_guard", json.dumps(removed))

    def test_spawning_roles_are_told_they_cannot_nest(self) -> None:
        for name in ("developer.md", "architect.md", "orchestrator.md"):
            body = H.render_claude_agents(REPO_ROOT)[name]
            self.assertIn("As a subagent you cannot spawn", body, msg=name)

    def test_bootstrapped_claude_roles_match_agents(self) -> None:
        # `.claude/agents/` is a gitignored bootstrap output: the documented install writes exactly the
        # rendered roles (no AI-DLC Home section in the repo itself, no extra or missing file).
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            claude_agents = bootstrap_claude_agents(repo)
            rendered = H.render_claude_agents(repo)
            self.assertEqual(sorted(p.name for p in claude_agents.iterdir()), sorted(rendered))
            for name, content in rendered.items():
                self.assertEqual((claude_agents / name).read_text(encoding="utf-8"), content, msg=name)
                self.assertNotIn("## AI-DLC Home", content, msg=name)
        # A local bootstrap in this checkout (absent in a fresh clone) must be in sync too.
        local = REPO_ROOT / ".claude" / "agents"
        if local.is_dir():
            for name, content in H.render_claude_agents(REPO_ROOT).items():
                self.assertEqual((local / name).read_text(encoding="utf-8"), content, msg=name)
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        cmds = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
        self.assertTrue(cmds and all("$CLAUDE_PROJECT_DIR" in c for c in cmds))

    def test_antigravity_hooks_json_is_enabled_with_plugin_relative_commands(self) -> None:
        # Antigravity runs plugin hook commands with cwd = plugin root, so the path stays relative.
        hook = json.loads((REPO_ROOT / "harnesses" / "antigravity" / "hooks.json").read_text(encoding="utf-8"))["gate-guard"]
        self.assertIs(hook["enabled"], True)
        self.assertEqual(set(hook) - {"enabled"}, {"SessionStart", "PreInvocation", "PreToolUse"})
        cmds = [h["command"] for h in hook["SessionStart"] + hook["PreInvocation"]]
        cmds += [h["command"] for g in hook["PreToolUse"] for h in g["hooks"]]
        self.assertEqual(len(cmds), 3)
        self.assertTrue(all(c == "python3 ./scripts/hooks/gate_guard.py" for c in cmds), msg=cmds)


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
            claude_agents = bootstrap_claude_agents(repo)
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



def guard_env(payload: dict, *args: str, project_dir: Path | None = None, home: Path | None = None) -> dict:
    """Run gate_guard without an inherited CLAUDE_PROJECT_DIR so tests are deterministic."""
    import os

    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    if project_dir is not None:
        env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    if home is not None:
        env["HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py"), *args],
        input=json.dumps(payload), text=True, capture_output=True, check=False, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class TestVolumeRocker(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self._tmp.name) / "proj"
        self.proj.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def state(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run_script("scripts/state.py", *args)

    def test_no_profile_keeps_global_behaviour(self) -> None:
        p = self.state("volume", "--project", str(self.proj))
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn("not set", p.stdout)
        self.assertFalse((self.proj / ".aidlc" / "profile.json").exists())
        p_init = self.state("init", "--project", str(self.proj), "--title", "T")
        self.assertEqual(p_init.returncode, 0, msg=p_init.stderr)
        st = json.loads((self.proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["mode"], "balanced")
        self.assertNotIn("volume", st)

    def test_each_level_sets_mode_and_depth_for_new_runs(self) -> None:
        expected = {1: ("autonomous", "fast-track"), 2: ("balanced", "auto"), 3: ("strict", "auto"), 4: ("strict", "deep")}
        for level, (mode, depth) in expected.items():
            proj = self.proj / f"p{level}"
            proj.mkdir()
            self.assertEqual(self.state("volume", "--project", str(proj), str(level), "--yes").returncode, 0)
            p = self.state("init", "--project", str(proj), "--title", "T")
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            st = json.loads((proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual((st["mode"], st["depth"], st["volume"]), (mode, depth, level), msg=level)

    def test_explicit_flags_beat_volume(self) -> None:
        self.state("volume", "--project", str(self.proj), "4")
        p = self.state("init", "--project", str(self.proj), "--title", "T", "--mode", "balanced", "--depth", "standard")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        st = json.loads((self.proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual((st["mode"], st["depth"]), ("balanced", "standard"))

    def test_volume_zero_blocks_init(self) -> None:
        self.state("volume", "--project", str(self.proj), "0", "--yes")
        p = self.state("init", "--project", str(self.proj), "--title", "T")
        self.assertEqual(p.returncode, 1)
        self.assertIn("off", p.stderr)
        self.assertFalse((self.proj / ".aidlc" / "state.json").exists())

    def test_lowering_volume_mid_run_does_not_relax_gates(self) -> None:
        self.state("volume", "--project", str(self.proj), "3")
        self.state("init", "--project", str(self.proj), "--title", "T")
        p = self.state("volume", "--project", str(self.proj), "1", "--set-by", "tester", "--yes")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn("keeps mode=strict", p.stdout)
        st = json.loads((self.proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["mode"], "strict")
        audit = self.state("audit", "--project", str(self.proj), "--verify")
        self.assertEqual(audit.returncode, 0, msg=audit.stdout + audit.stderr)
        entries = [json.loads(l) for l in (self.proj / ".aidlc" / "audit" / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
        vol_events = [e for e in entries if e.get("event") == "volume"]
        self.assertEqual(len(vol_events), 1)
        self.assertEqual(vol_events[0]["data"], {"from": 3, "to": 1})

    def test_invalid_levels_and_profiles_are_rejected(self) -> None:
        self.assertNotEqual(self.state("volume", "--project", str(self.proj), "7").returncode, 0)
        (self.proj / ".aidlc").mkdir()
        (self.proj / ".aidlc" / "profile.json").write_text('{"volume": "loud"}', encoding="utf-8")
        p = self.state("init", "--project", str(self.proj), "--title", "T")
        self.assertEqual(p.returncode, 1)
        self.assertIn("integer", p.stderr)

    def test_hook_reports_volume_and_stays_quiet_when_off(self) -> None:
        self.state("volume", "--project", str(self.proj), "0", "--yes")
        out = guard_env({"hook_event_name": "SessionStart", "cwd": str(self.proj)})
        self.assertIn("OFF for this project", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(guard_env({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "a.py")},
        }), {})
        self.assertEqual(guard_env({"hookEventName": "PreInvocation", "cwd": str(self.proj), "initialNumSteps": 99}), {})

        self.state("volume", "--project", str(self.proj), "3")
        self.state("init", "--project", str(self.proj), "--title", "Loud")
        ctx = guard_env({"hook_event_name": "SessionStart", "cwd": str(self.proj)})["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Loud", ctx)
        self.assertIn("volume 3/4 (strict)", ctx)

    def rotation(self, **extra: object) -> dict:
        """PreInvocation well past the step threshold, with an isolated HOME."""
        payload = {"hookEventName": "PreInvocation", "cwd": str(self.proj), "initialNumSteps": 99, **extra}
        return guard_env(payload, home=Path(self._tmp.name) / "home")

    def assert_rotation(self, out: dict) -> None:
        self.assertIn("CONTEXT ROTATION GUARD", out["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_hook_is_silent_in_projects_without_aidlc(self) -> None:
        self.assertEqual(self.rotation(), {})
        big = Path(self._tmp.name) / "big.jsonl"
        big.write_text("x" * 420_000, encoding="utf-8")
        self.assertEqual(self.rotation(initialNumSteps=3, transcriptPath=str(big)), {})
        home = Path(self._tmp.name) / "home"
        self.assertEqual(guard_env({"hookEventName": "SessionStart", "cwd": str(self.proj)}, home=home), {})
        self.assertEqual(guard_env({
            "hookEventName": "PreToolUse", "cwd": str(self.proj),
            "toolCall": {"id": "t", "name": "edit_file", "args": {"Path": str(self.proj / "a.py")}},
        }, home=home), {})

    def test_rotation_fires_with_volume_profile_and_no_run(self) -> None:
        for level in ("1", "4"):
            self.assertEqual(self.state("volume", "--project", str(self.proj), level, "--yes").returncode, 0)
            self.assertFalse((self.proj / ".aidlc" / "state.json").exists())
            self.assert_rotation(self.rotation())

    def test_rotation_fires_for_active_run_without_profile(self) -> None:
        self.assertEqual(self.state("init", "--project", str(self.proj), "--title", "T").returncode, 0)
        self.assertFalse((self.proj / ".aidlc" / "profile.json").exists())
        self.assert_rotation(self.rotation())

    def test_rotation_fires_for_active_run_even_when_volume_is_off(self) -> None:
        self.assertEqual(self.state("volume", "--project", str(self.proj), "3").returncode, 0)
        self.assertEqual(self.state("init", "--project", str(self.proj), "--title", "T").returncode, 0)
        self.assertEqual(self.state("volume", "--project", str(self.proj), "0", "--yes").returncode, 0)
        self.assert_rotation(self.rotation())

    def complete_run(self) -> None:
        """Start a run, then mark it completed in state.json (a finished run, no longer active)."""
        self.assertEqual(self.state("init", "--project", str(self.proj), "--title", "T").returncode, 0)
        path = self.proj / ".aidlc" / "state.json"
        st = json.loads(path.read_text(encoding="utf-8"))
        st["phase"] = "completed"
        path.write_text(json.dumps(st), encoding="utf-8")

    def test_completed_run_without_profile_does_not_fire_rotation(self) -> None:
        self.complete_run()
        self.assertFalse((self.proj / ".aidlc" / "profile.json").exists())
        self.assertEqual(self.rotation(), {})

    def test_completed_run_with_volume_profile_fires_rotation(self) -> None:
        self.complete_run()
        self.assertEqual(self.state("volume", "--project", str(self.proj), "2", "--yes").returncode, 0)
        self.assert_rotation(self.rotation())

    def test_completed_run_with_volume_off_does_not_fire_rotation(self) -> None:
        self.complete_run()
        self.assertEqual(self.state("volume", "--project", str(self.proj), "0", "--yes").returncode, 0)
        self.assertEqual(self.rotation(), {})

    def test_off_does_not_silence_an_active_run(self) -> None:
        self.state("volume", "--project", str(self.proj), "3")
        self.state("init", "--project", str(self.proj), "--title", "T", "--depth", "standard")
        self.state("volume", "--project", str(self.proj), "0", "--yes")
        out = guard_env({
            "hook_event_name": "PreToolUse", "cwd": str(self.proj), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "src" / "a.py")},
        })
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def ctx(self, payload: dict, **kw: Path) -> str:
        return guard_env(payload, **kw)["hookSpecificOutput"]["additionalContext"]

    def audit_entries(self) -> list[dict]:
        text = (self.proj / ".aidlc" / "audit" / "audit.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def test_off_mid_run_session_start_shows_active_run_not_off_text(self) -> None:
        self.state("volume", "--project", str(self.proj), "3")
        self.state("init", "--project", str(self.proj), "--title", "Busy", "--depth", "standard")
        self.state("volume", "--project", str(self.proj), "0", "--yes")
        ctx = self.ctx({"hook_event_name": "SessionStart", "cwd": str(self.proj)})
        self.assertIn("[AI-DLC Active Session] Title: Busy", ctx)
        self.assertNotIn("Do not run", ctx)
        self.assertIn("volume lowered to 0 (off)", ctx)
        self.assertIn("continues under its own mode and gates until completed", ctx)

    def test_subdir_cwd_uses_project_dir_state_and_volume(self) -> None:
        self.state("volume", "--project", str(self.proj), "3")
        self.state("init", "--project", str(self.proj), "--title", "Root", "--depth", "standard")
        self.state("volume", "--project", str(self.proj), "0", "--yes")
        sub = self.proj / "sub"
        sub.mkdir()
        ctx = self.ctx({"hook_event_name": "SessionStart", "cwd": str(sub)}, project_dir=self.proj)
        self.assertIn("Title: Root", ctx)
        self.assertNotIn("Do not run", ctx)
        out = guard_env({
            "hook_event_name": "PreToolUse", "cwd": str(sub), "tool_name": "Edit",
            "tool_input": {"file_path": str(self.proj / "src" / "a.py")},
        }, project_dir=self.proj)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_subdir_cwd_walks_up_to_project_state(self) -> None:
        self.state("init", "--project", str(self.proj), "--title", "Up", "--mode", "strict", "--depth", "standard")
        (self.proj / ".git").mkdir()
        sub = self.proj / "a" / "b"
        sub.mkdir(parents=True)
        self.assertIn("Title: Up", self.ctx({"hook_event_name": "SessionStart", "cwd": str(sub)}))

    def test_subdir_cwd_without_git_root_uses_cwd_only(self) -> None:
        self.state("init", "--project", str(self.proj), "--title", "Up", "--mode", "strict", "--depth", "standard")
        sub = self.proj / "a"
        sub.mkdir()
        self.assertEqual(guard_env({"hook_event_name": "SessionStart", "cwd": str(sub)}), {})

    def test_home_state_does_not_gate_projects_below_home(self) -> None:
        home = self.proj / "home"
        child = home / "proj"
        child.mkdir(parents=True)
        self.state("init", "--project", str(home), "--title", "Stray", "--mode", "strict", "--depth", "standard")
        edit = {"hook_event_name": "PreToolUse", "cwd": str(child), "tool_name": "Edit",
                "tool_input": {"file_path": str(child / "a.py")}}
        start = {"hook_event_name": "SessionStart", "cwd": str(child)}
        for kw in ({"project_dir": child}, {}):
            self.assertEqual(guard_env(start, home=home, **kw), {}, msg=kw)
            self.assertEqual(guard_env(edit, home=home, **kw), {}, msg=kw)
        # Even a .git at $HOME (dotfiles repo) never makes HOME the project root.
        (home / ".git").mkdir()
        self.assertEqual(guard_env(edit, home=home), {})

    def test_parent_state_above_git_root_is_ignored(self) -> None:
        repo = self.proj / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "src").mkdir()
        self.state("init", "--project", str(self.proj), "--title", "Parent", "--mode", "strict", "--depth", "standard")
        self.assertEqual(guard_env({"hook_event_name": "SessionStart", "cwd": str(repo / "src")}), {})
        self.assertEqual(guard_env({
            "hook_event_name": "PreToolUse", "cwd": str(repo / "src"), "tool_name": "Edit",
            "tool_input": {"file_path": str(repo / "src" / "a.py")},
        }), {})

    def test_parent_profile_off_does_not_silence_child(self) -> None:
        self.state("volume", "--project", str(self.proj), "0", "--yes")
        for with_git in (False, True):
            child = self.proj / f"child{int(with_git)}"
            child.mkdir()
            if with_git:
                (child / ".git").mkdir()
            out = guard_env({"hook_event_name": "SessionStart", "cwd": str(child)})
            self.assertNotIn("OFF", json.dumps(out), msg=with_git)
            p = self.state("init", "--project", str(child), "--title", "Kid", "--mode", "strict", "--depth", "standard")
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            self.assertIn("Title: Kid", self.ctx({"hook_event_name": "SessionStart", "cwd": str(child)}))

    def _init(self, project: Path, title: str) -> None:
        p = self.state("init", "--project", str(project), "--title", title, "--mode", "strict", "--depth", "standard")
        self.assertEqual(p.returncode, 0, msg=p.stderr)

    @staticmethod
    def _edit(cwd: Path, target: Path) -> dict:
        return {"hook_event_name": "PreToolUse", "cwd": str(cwd), "tool_name": "Edit",
                "tool_input": {"file_path": str(target)}}

    def test_monorepo_package_state_found_from_package_subdir(self) -> None:
        mono = self.proj / "mono"
        pkg = mono / "pkg"
        (mono / ".git").mkdir(parents=True)
        self._init(pkg, "Pkg")
        (pkg / "src").mkdir()
        for cwd in (pkg, pkg / "src"):
            self.assertIn("Title: Pkg", self.ctx({"hook_event_name": "SessionStart", "cwd": str(cwd)}), msg=cwd)
            out = guard_env(self._edit(cwd, pkg / "src" / "a.py"))
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask", msg=cwd)
        # A sibling package without its own .aidlc does not inherit pkg's run.
        (mono / "other").mkdir()
        self.assertEqual(guard_env({"hook_event_name": "SessionStart", "cwd": str(mono / "other")}), {})

    def test_nearest_marker_wins_inside_project_dir(self) -> None:
        mono = self.proj / "mono"
        pkg = mono / "pkg"
        self._init(mono, "Mono")
        self._init(pkg, "Pkg")
        (pkg / "src").mkdir()
        for cwd in (pkg, pkg / "src"):
            ctx = self.ctx({"hook_event_name": "SessionStart", "cwd": str(cwd)}, project_dir=mono)
            self.assertIn("Title: Pkg", ctx, msg=cwd)
        self.assertIn("Title: Mono", self.ctx({"hook_event_name": "SessionStart", "cwd": str(mono)}, project_dir=mono))
        (mono / "docs").mkdir()
        self.assertIn("Title: Mono", self.ctx({"hook_event_name": "SessionStart", "cwd": str(mono / "docs")}, project_dir=mono))
        # A profile alone is a marker too: an "off" package is not gated by the parent's run.
        quiet = mono / "quiet"
        quiet.mkdir()
        self.assertEqual(self.state("volume", "--project", str(quiet), "0", "--yes").returncode, 0)
        ctx = self.ctx({"hook_event_name": "SessionStart", "cwd": str(quiet)}, project_dir=mono)
        self.assertIn("OFF for this project", ctx)
        self.assertNotIn("Title: Mono", ctx)

    def test_cwd_outside_project_dir_gates_that_projects_run(self) -> None:
        work = self.proj / "work"
        proj_a = self.proj / "projA"
        work.mkdir()
        (proj_a / ".git").mkdir(parents=True)
        (proj_a / "src").mkdir()
        self._init(work, "Work")
        self._init(proj_a, "ProjA")
        out = guard_env(self._edit(proj_a / "src", proj_a / "src" / "a.py"), project_dir=work)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        ctx = self.ctx({"hook_event_name": "SessionStart", "cwd": str(proj_a / "src")}, project_dir=work)
        self.assertIn("Title: ProjA", ctx)
        # No cwd in the payload: the session project applies.
        self.assertIn("Title: Work", self.ctx({"hook_event_name": "SessionStart"}, project_dir=work))

    def test_home_state_ignored_from_home_child_with_and_without_git(self) -> None:
        home = self.proj / "home"
        child = home / "proj"
        (child / "src").mkdir(parents=True)
        self._init(home, "Stray")
        start = {"hook_event_name": "SessionStart", "cwd": str(child / "src")}
        edit = self._edit(child / "src", child / "src" / "a.py")
        for git_at in (None, child, home):
            if git_at is not None:
                (git_at / ".git").mkdir()
            for kw in ({}, {"project_dir": child}, {"project_dir": home}):
                self.assertEqual(guard_env(start, home=home, **kw), {}, msg=(git_at, kw))
                self.assertEqual(guard_env(edit, home=home, **kw), {}, msg=(git_at, kw))
        # A session whose project / cwd is $HOME itself does use $HOME/.aidlc.
        home_start = {"hook_event_name": "SessionStart", "cwd": str(home)}
        self.assertIn("Title: Stray", self.ctx(home_start, home=home))
        self.assertIn("Title: Stray", self.ctx(home_start, home=home, project_dir=home))

    def test_multi_root_messages_name_the_root(self) -> None:
        a = self.proj / "a"
        b = self.proj / "b"
        a.mkdir()
        b.mkdir()
        self.assertEqual(self.state("volume", "--project", str(b), "0", "--yes").returncode, 0)

        def message(paths: list[Path]) -> str:
            out = guard_env({"hookEventName": "SessionStart", "workspacePaths": [str(p) for p in paths]})
            return out["injectSteps"][0]["systemMessage"]["systemMessage"]

        multi = message([a, b])
        self.assertIn(f"AI-DLC volume 0/4 (off) for {b}:", multi)
        self.assertIn("OFF for this project", multi)
        single = message([b])
        self.assertNotIn(str(b), single)
        self.assertIn("AI-DLC volume 0/4 (off): OFF", single)

        self.state("volume", "--project", str(b), "3")
        self._init(b, "Multi")
        self.assertIn(f"[AI-DLC Active Session for {b}] Title: Multi", message([a, b]))
        self.assertIn("[AI-DLC Active Session] Title: Multi", message([b]))

    def test_active_run_describes_recorded_settings(self) -> None:
        self.state("volume", "--project", str(self.proj), "4")
        self.state("init", "--project", str(self.proj), "--title", "Max")
        st = json.loads((self.proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st["volume"], 4)
        self.assertEqual(st["volume_settings"], {
            "name": "max", "enabled": True, "mode": "strict", "default_depth": "deep",
            "max_parallel_subagents": 4, "always_security_audit": True,
        })
        self.state("volume", "--project", str(self.proj), "1", "--yes")
        ctx = self.ctx({"hook_event_name": "SessionStart", "cwd": str(self.proj)})
        self.assertIn("volume 4/4 (max)", ctx)
        self.assertIn("security audit on every change", ctx)
        self.assertNotIn("sensitive changes", ctx)
        self.assertNotIn("max parallel subagents=1", ctx)
        self.assertIn("volume 1 (light) applies to next run", ctx)
        status = self.state("status", "--project", str(self.proj))
        self.assertEqual(status.returncode, 0, msg=status.stderr)
        self.assertIn("4/4 (max)", status.stdout)
        self.assertIn("security audit on every change", status.stdout)
        self.assertIn("volume 1 (light) applies to next run", status.stdout)

    def test_relaxing_volume_requires_yes(self) -> None:
        # Global mode is balanced: level 1 (autonomous) and level 0 (off) relax it.
        for level in ("1", "0"):
            p = self.state("volume", "--project", str(self.proj), level)
            self.assertEqual(p.returncode, 1, msg=level)
            self.assertIn("--yes", p.stderr)
            self.assertFalse((self.proj / ".aidlc" / "profile.json").exists(), msg=level)
        for level in ("2", "3", "4"):
            p = self.state("volume", "--project", str(self.proj), level)
            self.assertEqual(p.returncode, 0, msg=p.stderr)
        p = self.state("volume", "--project", str(self.proj), "1", "--yes")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn("Warning", p.stderr)

    def test_lowering_below_current_level_requires_yes(self) -> None:
        self.assertEqual(self.state("volume", "--project", str(self.proj), "4").returncode, 0)
        p = self.state("volume", "--project", str(self.proj), "3")
        self.assertEqual(p.returncode, 1, msg=p.stdout)
        self.assertIn("--yes", p.stderr)
        self.assertIn("lower than the current volume 4", p.stderr)
        prof = json.loads((self.proj / ".aidlc" / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(prof["volume"], 4)
        p = self.state("volume", "--project", str(self.proj), "3", "--yes")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        p = self.state("volume", "--project", str(self.proj), "4")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertNotIn("Warning", p.stderr)
        p = self.state("volume", "--project", str(self.proj), "4")
        self.assertEqual(p.returncode, 0, msg=p.stderr)

    def test_profile_keeps_capped_history(self) -> None:
        self.state("volume", "--project", str(self.proj), "3", "--set-by", "alice")
        self.state("volume", "--project", str(self.proj), "0", "--set-by", "bob", "--yes")
        prof = json.loads((self.proj / ".aidlc" / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(prof["volume"], 0)
        self.assertEqual(
            [(h["from"], h["to"], h["set_by"]) for h in prof["history"]],
            [(None, 3, "alice"), (3, 0, "bob")],
        )
        self.assertTrue(all(h["at"] for h in prof["history"]))
        from _volume import HISTORY_CAP, write_profile

        for i in range(HISTORY_CAP + 5):
            write_profile(self.proj, 2 + i % 2, "loop")
        prof = json.loads((self.proj / ".aidlc" / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(len(prof["history"]), HISTORY_CAP)
        self.assertEqual(prof["history"][-1]["to"], prof["volume"])

    def test_no_profile_init_audit_has_no_volume_key(self) -> None:
        self.state("init", "--project", str(self.proj), "--title", "T")
        init = [e for e in self.audit_entries() if e.get("event") == "init"]
        self.assertEqual(len(init), 1)
        self.assertNotIn("volume", init[0]["data"])
        st = json.loads((self.proj / ".aidlc" / "state.json").read_text(encoding="utf-8"))
        self.assertNotIn("volume_settings", st)

    def test_volume_zero_note_says_init_is_blocked(self) -> None:
        self.state("volume", "--project", str(self.proj), "3")
        self.state("init", "--project", str(self.proj), "--title", "T", "--depth", "standard")
        p = self.state("volume", "--project", str(self.proj), "0", "--yes")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn("state.py init is blocked at volume 0", p.stdout)
        self.assertNotIn("mode=None", p.stdout)
        self.assertNotIn("Do not run", p.stdout)

    def test_gates_rule_and_validator_cover_volume(self) -> None:
        gates = (REPO_ROOT / "rules" / "gates.md").read_text(encoding="utf-8")
        self.assertIn("## Per-Project Volume", gates)
        self.assertIn("| `4` | `max` | `strict` | `deep` |", gates)
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "repo")
            cfg_path = repo / "config" / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["volume"]["levels"]["0"]["enabled"] = True
            del cfg["volume"]["levels"]["4"]
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            p = run_script("scripts/validate.py", "--repo-root", str(repo), root=repo)
            self.assertEqual(p.returncode, 1)
            self.assertIn("volume.levels.0 must have enabled=false", p.stdout)
            self.assertIn("exactly levels", p.stdout)


class TestWorkspaceWideInstall(unittest.TestCase):
    def test_user_scope_claude_install_points_at_ai_dlc_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "claude"
            H.install_claude_code(
                repo_root=REPO_ROOT, scope="user", project=None, target_dir=base,
                method="copy", dry_run=False, uninstall=False, force=True,
                components=frozenset({"agents", "rules", "hooks"}),
            )
            home = str(REPO_ROOT.resolve())
            rule = (base / "rules" / "aidlc.md").read_text(encoding="utf-8")
            self.assertIn("## AI-DLC Home", rule)
            self.assertIn(f"python3 {home}/scripts/state.py volume", rule)
            self.assertIn("## AI-DLC Home", (base / "agents" / "verifier.md").read_text(encoding="utf-8"))
            settings = json.loads((base / "settings.json").read_text(encoding="utf-8"))
            cmds = [h["command"] for groups in settings["hooks"].values() for g in groups for h in g["hooks"]]
            self.assertTrue(all(c.endswith("--user-scope") and home in c for c in cmds), cmds)

    def test_self_install_and_repo_agents_have_no_home_note(self) -> None:
        for content in H.render_claude_agents(REPO_ROOT).values():
            self.assertNotIn("## AI-DLC Home", content)
        self.assertNotIn("--user-scope", H.claude_hook_command(REPO_ROOT, REPO_ROOT, "project", None))

    def test_user_scope_hook_defers_to_project_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            run_script("scripts/state.py", "init", "--project", str(proj), "--title", "Dup", "--mode", "strict", "--depth", "standard")
            payload = {"hook_event_name": "SessionStart", "cwd": str(proj)}
            self.assertIn("hookSpecificOutput", guard_env(payload, "--user-scope"))
            (proj / ".claude").mkdir()
            (proj / ".claude" / "settings.json").write_text(
                json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f'python3 "{REPO_ROOT / "scripts" / "hooks" / "gate_guard.py"}"'}]}]}}),
                encoding="utf-8",
            )
            self.assertEqual(guard_env(payload, "--user-scope"), {})
            self.assertIn("hookSpecificOutput", guard_env(payload))

    def _dedup_case(self, settings: object, *, raw: str | None = None, event: str = "SessionStart") -> dict:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        proj = Path(tmp) / "proj"
        run_script("scripts/state.py", "init", "--project", str(proj), "--title", "Dup", "--mode", "strict", "--depth", "standard")
        (proj / ".claude").mkdir()
        (proj / ".claude" / "settings.json").write_text(raw if raw is not None else json.dumps(settings), encoding="utf-8")
        self.dedup_proj = proj
        payload = {"hook_event_name": event, "cwd": str(proj)}
        if event == "PreToolUse":
            payload.update({"tool_name": "Edit", "tool_input": {"file_path": str(proj / "src" / "a.py")}})
        return guard_env(payload, "--user-scope")

    @staticmethod
    def _hook(command: str, event: str = "SessionStart") -> dict:
        return {"hooks": {event: [{"hooks": [{"type": "command", "command": command}]}]}}

    def test_user_scope_hook_ignores_deny_rule_mentioning_gate_guard(self) -> None:
        out = self._dedup_case({"permissions": {"deny": ["Edit(scripts/hooks/gate_guard.py)"]}})
        self.assertIn("hookSpecificOutput", out)

    def test_user_scope_hook_ignores_stale_missing_script_path(self) -> None:
        out = self._dedup_case(self._hook('python3 "/nonexistent/aidlc/scripts/hooks/gate_guard.py"'))
        self.assertIn("hookSpecificOutput", out)

    def test_user_scope_hook_ignores_disabled_project_hooks(self) -> None:
        cfg = self._hook(f'python3 "{REPO_ROOT / "scripts" / "hooks" / "gate_guard.py"}"')
        cfg["disableAllHooks"] = True
        self.assertIn("hookSpecificOutput", self._dedup_case(cfg))

    def test_user_scope_hook_ignores_malformed_settings(self) -> None:
        self.assertIn("hookSpecificOutput", self._dedup_case(None, raw="{not json gate_guard.py"))

    def test_user_scope_hook_ignores_hook_on_other_event(self) -> None:
        cfg = self._hook(f'python3 "{REPO_ROOT / "scripts" / "hooks" / "gate_guard.py"}"', event="Stop")
        self.assertIn("hookSpecificOutput", self._dedup_case(cfg))

    def test_user_scope_hook_dedups_project_dir_relative_hook(self) -> None:
        cfg = self._hook('python3 "$CLAUDE_PROJECT_DIR"/scripts/hooks/gate_guard.py', event="PreToolUse")
        tmp_out = self._dedup_case(cfg, event="PreToolUse")
        # Script missing under the project: not a real project hook, so the user hook still guards.
        self.assertEqual(tmp_out["hookSpecificOutput"]["permissionDecision"], "ask")
        script = self.dedup_proj / "scripts" / "hooks" / "gate_guard.py"
        script.parent.mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py", script)
        payload = {"hook_event_name": "PreToolUse", "cwd": str(self.dedup_proj), "tool_name": "Edit",
                   "tool_input": {"file_path": str(self.dedup_proj / "src" / "a.py")}}
        self.assertEqual(guard_env(payload, "--user-scope"), {})

    def test_user_scope_hook_ignores_ancestor_project_settings(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        mono = Path(tmp) / "mono"
        sub = mono / "sub"
        run_script("scripts/state.py", "init", "--project", str(sub), "--title", "Sub", "--mode", "strict", "--depth", "standard")
        (mono / ".claude").mkdir()
        (mono / ".claude" / "settings.json").write_text(
            json.dumps(self._hook('python3 "$CLAUDE_PROJECT_DIR"/scripts/hooks/gate_guard.py', event="PreToolUse")),
            encoding="utf-8",
        )
        script = mono / "scripts" / "hooks" / "gate_guard.py"
        script.parent.mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py", script)
        payload = {"hook_event_name": "PreToolUse", "cwd": str(sub), "tool_name": "Edit",
                   "tool_input": {"file_path": str(sub / "src" / "a.py")}}
        out = guard_env(payload, "--user-scope", project_dir=sub)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        # The same settings in the session project itself do dedup.
        out = guard_env({**payload, "cwd": str(mono)}, "--user-scope", project_dir=mono)
        self.assertEqual(out, {})

    def test_user_scope_hook_expands_env_vars_in_project_hook_path(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        home = Path(tmp) / "home"
        script = home / "aidlc" / "scripts" / "hooks" / "gate_guard.py"
        script.parent.mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py", script)
        proj = Path(tmp) / "proj"
        run_script("scripts/state.py", "init", "--project", str(proj), "--title", "Env", "--mode", "strict", "--depth", "standard")
        (proj / ".claude").mkdir()
        payload = {"hook_event_name": "SessionStart", "cwd": str(proj)}
        for cmd in ('python3 "$HOME/aidlc/scripts/hooks/gate_guard.py"', "python3 ${HOME}/aidlc/scripts/hooks/gate_guard.py"):
            (proj / ".claude" / "settings.json").write_text(json.dumps(self._hook(cmd)), encoding="utf-8")
            self.assertEqual(guard_env(payload, "--user-scope", home=home), {}, msg=cmd)
            self.assertIn("hookSpecificOutput", guard_env(payload, "--user-scope", home=Path(tmp) / "other"), msg=cmd)

    def test_user_scope_hook_reads_loaded_project_dir_settings_when_cwd_elsewhere(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        work = Path(tmp) / "work"
        proj_a = Path(tmp) / "projA"
        (proj_a / ".git").mkdir(parents=True)
        run_script("scripts/state.py", "init", "--project", str(proj_a), "--title", "A", "--mode", "strict", "--depth", "standard")
        script = work / "scripts" / "hooks" / "gate_guard.py"
        script.parent.mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "scripts" / "hooks" / "gate_guard.py", script)
        (work / ".claude").mkdir()
        (work / ".claude" / "settings.json").write_text(
            json.dumps(self._hook('python3 "$CLAUDE_PROJECT_DIR"/scripts/hooks/gate_guard.py', event="PreToolUse")),
            encoding="utf-8",
        )
        payload = {"hook_event_name": "PreToolUse", "cwd": str(proj_a), "tool_name": "Edit",
                   "tool_input": {"file_path": str(proj_a / "a.py")}}
        # Claude Code loaded work's settings (they run gate_guard), so the user-scope copy stays silent.
        self.assertEqual(guard_env(payload, "--user-scope", project_dir=work, home=Path(tmp) / "home"), {})
        # projA's own settings were never loaded by this session: they must not silence the user hook.
        shutil.rmtree(work / ".claude")
        (proj_a / ".claude").mkdir()
        (proj_a / ".claude" / "settings.json").write_text(
            json.dumps(self._hook(f'python3 "{REPO_ROOT / "scripts" / "hooks" / "gate_guard.py"}"', event="PreToolUse")),
            encoding="utf-8",
        )
        out = guard_env(payload, "--user-scope", project_dir=work, home=Path(tmp) / "home")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
        # Without CLAUDE_PROJECT_DIR the resolved project root (projA) is the one inspected.
        self.assertEqual(guard_env({**payload, "cwd": str(proj_a)}, "--user-scope", home=Path(tmp) / "home"), {})

    def test_user_scope_hook_dedup_uses_resolved_root_without_env(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        mono = Path(tmp) / "mono"
        pkg = mono / "pkg"
        (mono / ".git").mkdir(parents=True)
        run_script("scripts/state.py", "init", "--project", str(pkg), "--title", "P", "--mode", "strict", "--depth", "standard")
        (pkg / "src").mkdir()
        (pkg / ".claude").mkdir()
        (pkg / ".claude" / "settings.json").write_text(
            json.dumps(self._hook(f'python3 "{REPO_ROOT / "scripts" / "hooks" / "gate_guard.py"}"', event="PreToolUse")),
            encoding="utf-8",
        )
        payload = {"hook_event_name": "PreToolUse", "cwd": str(pkg / "src"), "tool_name": "Edit",
                   "tool_input": {"file_path": str(pkg / "src" / "a.py")}}
        self.assertEqual(guard_env(payload, "--user-scope", home=Path(tmp) / "home"), {})
        self.assertEqual(guard_env(payload, home=Path(tmp) / "home")["hookSpecificOutput"]["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
