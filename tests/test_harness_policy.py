#!/usr/bin/env python3
"""Core security policy tables and checkers in `scripts/_harness.py` (ADR-009).

Covers: BR-6, BR-9, BR-10, BR-11, BR-13, BR-14, NFR-3
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import MappingProxyType

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _harness  # noqa: E402
import _tuning  # noqa: E402
from _frontmatter import VALID_ANTIGRAVITY_TOOLS, parse_frontmatter  # noqa: E402

AG_HOOKS_REL = "harnesses/antigravity/hooks.json"
SELF_COMMAND = 'python3 "$CLAUDE_PROJECT_DIR"/scripts/hooks/gate_guard.py'


def core_config() -> dict:
    return json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))


def _first_existing(*rels: str) -> Path:
    for rel in rels:
        if (REPO_ROOT / rel).exists():
            return REPO_ROOT / rel
    raise FileNotFoundError(rels)


def antigravity_hooks_today() -> dict:
    return json.loads(_first_existing("harnesses/antigravity/hooks.json", "hooks.json").read_text(encoding="utf-8"))


def plugin_json_today() -> dict:
    return json.loads(_first_existing("harnesses/antigravity/plugin.json", "plugin.json").read_text(encoding="utf-8"))


def antigravity_agent_files() -> list[Path]:
    generated = REPO_ROOT / "harnesses" / "antigravity" / "agents"
    return sorted((generated if generated.is_dir() else REPO_ROOT / "agents").glob("*.md"))


def keys_of(issues) -> list[str]:
    return [msg.split(": ", 1)[0] for _, msg in issues]


class CapabilityTable(unittest.TestCase):
    """Covers: BR-10, BR-6."""

    def test_br_10_canonical_class_covers_core_tool_set(self) -> None:
        self.assertEqual(set(_harness.CANONICAL_CLASS), set(VALID_ANTIGRAVITY_TOOLS))
        self.assertEqual(len(_harness.CANONICAL_CLASS), 13)

    def test_br_10_class_values(self) -> None:
        expect_native = {
            "Read": "read", "Glob": "read", "Grep": "read", "WebSearch": "read", "AskUserQuestion": "read",
            "Edit": "write", "Write": "write", "MultiEdit": "write", "NotebookEdit": "write",
            "Bash": "exec", "Agent": "spawn",
        }
        self.assertEqual(dict(_harness.NATIVE_CLASS), expect_native)
        expect_canonical = {
            "read_file": "read", "search_web": "read", "ask_question": "read",
            "edit_file": "write", "write_file": "write",
            "run_command": "exec", "manage_task": "exec",
            "define_subagent": "spawn", "invoke_subagent": "spawn", "run_workflow": "spawn",
            "send_message": "coordination", "manage_subagents": "coordination", "schedule": "coordination",
        }
        self.assertEqual(dict(_harness.CANONICAL_CLASS), expect_canonical)

    def test_br_10_role_floor(self) -> None:
        floor = _harness.ROLE_TOOL_FLOOR
        self.assertEqual(floor["orchestrator"], frozenset({"read_file", "run_command", "ask_question", "invoke_subagent"}))
        self.assertEqual(floor["verifier"], frozenset({"read_file", "run_command"}))
        self.assertEqual(floor["security"], frozenset({"read_file", "run_command"}))
        for agent in ("researcher", "architect", "designer", "developer", "operator"):
            self.assertEqual(floor[agent], frozenset({"read_file"}))
        self.assertEqual(_harness.role_floor("custom-agent"), frozenset({"read_file"}))

    def test_br_10_floor_natives_table(self) -> None:
        # Security 1: every floor tool has pinned core natives of its own class.
        floor_tools = set(_harness.DEFAULT_ROLE_FLOOR).union(*_harness.ROLE_TOOL_FLOOR.values())
        self.assertEqual(set(_harness.FLOOR_NATIVES), floor_tools)
        self.assertEqual({k: set(v) for k, v in _harness.FLOOR_NATIVES.items()}, {
            "read_file": {"Read"}, "ask_question": {"AskUserQuestion"},
            "run_command": {"Bash"}, "invoke_subagent": {"Agent"},
        })
        for tool, natives in _harness.FLOOR_NATIVES.items():
            for native in natives:
                self.assertEqual(_harness.NATIVE_CLASS[native], _harness.CANONICAL_CLASS[tool])

    def test_br_10_core_config_satisfies_floor(self) -> None:
        for name, spec in core_config()["agents"].items():
            with self.subTest(agent=name):
                self.assertEqual(_harness.check_canonical_tools(name, spec["tools"]), [])

    def test_br_6_read_only_copy(self) -> None:
        self.assertEqual(_harness.READ_ONLY, frozenset(_tuning.READ_ONLY_AGENTS))

    def test_br_6_check_canonical_tools(self) -> None:
        self.assertTrue(_harness.check_canonical_tools("verifier", ["read_file", "run_command", "edit_file"]))
        self.assertTrue(_harness.check_canonical_tools("researcher", ["read_file", "invoke_subagent"]))
        self.assertTrue(_harness.check_canonical_tools("orchestrator", ["read_file", "run_command", "invoke_subagent"]))
        self.assertTrue(_harness.check_canonical_tools("developer", ["read_file", "teleport"]))

    def test_br_6_check_native_tools(self) -> None:
        self.assertEqual(_harness.check_native_tools("verifier", ["Bash", "Glob", "Grep", "Read"]), [])
        self.assertTrue(_harness.check_native_tools("verifier", ["Bash", "Read", "Write"]))
        self.assertTrue(_harness.check_native_tools("security", ["Bash", "Read", "Agent"]))
        self.assertTrue(_harness.check_native_tools("developer", ["Read", "mcp__x__write"]))
        self.assertTrue(_harness.check_native_tools("orchestrator", ["Read", "Bash", "AskUserQuestion"]))  # no Agent
        self.assertTrue(_harness.check_native_tools("verifier", ["Read"]))  # no Bash
        # Security 1: a same-class native does not satisfy the floor; the overlay map cannot loosen it.
        self.assertTrue(_harness.check_native_tools("orchestrator", ["Read", "Bash", "Agent", "WebSearch"]))
        self.assertTrue(_harness.check_native_tools("verifier", ["Glob", "Grep", "Bash"]))  # no Read
        # R2-2: an install-style map ((natives, note) tuples, install.HARNESS_TOOL_MAPS) is read too.
        self.assertEqual(_harness._mapped_natives((("Read", "Glob"), "note")), ("Read", "Glob"))
        self.assertEqual(_harness._mapped_natives([["Bash", 3], "note"]), ("Bash",))
        self.assertEqual(_harness._mapped_natives(()), ())
        install_style = {"read_file": (("Read", "Glob"), "n"), "run_command": (("Bash",), "n")}
        self.assertEqual(_harness.check_native_tools("verifier", ["Bash", "Glob", "Read"], install_style), [])
        self.assertTrue(_harness.check_native_tools("verifier", ["Bash", "Read"], install_style))  # Glob mapped, missing
        loose = {"ask_question": {"native": ["Read"]}, "read_file": {"native": ["Read"]},
                 "run_command": {"native": ["Bash"]}, "invoke_subagent": {"native": ["Agent"]}}
        self.assertTrue(_harness.check_native_tools("orchestrator", ["Read", "Bash", "Agent"], loose))

    def test_br_6_installed_claude_agents_today(self) -> None:
        # `.claude/agents/` is a gitignored bootstrap output (U8): check the files the documented
        # install writes into a temp project (child process, temp HOME), never a skip in a fresh clone.
        with tempfile.TemporaryDirectory() as tmp:
            project, home = Path(tmp) / "project", Path(tmp) / "home"
            project.mkdir()
            home.mkdir()
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "install.py"), "claude-code", "--scope", "project",
                 "--project", str(project), "--only", "agents"],
                cwd=tmp, text=True, capture_output=True, check=False, env={**os.environ, "HOME": str(home)},
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            agents_dir = project / ".claude" / "agents"
            enabled = {f"{n}.md" for n, spec in core_config()["agents"].items() if spec.get("enabled", True)}
            self.assertEqual({p.name for p in agents_dir.glob("*.md")}, enabled)
            self._check_claude_agent_files(agents_dir)

    def _check_claude_agent_files(self, agents_dir: Path) -> None:
        for path in sorted(agents_dir.glob("*.md")):
            fm, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
            with self.subTest(agent=path.name):
                self.assertEqual(_harness.check_native_tools(fm["name"], fm["tools"]), [])
                self.assertEqual(_harness.check_agent_frontmatter("claude-code", fm, f".claude/agents/{path.name}"), [])


class ExecPolicy(unittest.TestCase):
    """Covers: BR-11 (D10)."""

    def test_br_11_bounds(self) -> None:
        for agent in ("researcher", "verifier", "security"):
            for ok in ("sandbox", "off"):
                self.assertEqual(_harness.check_exec_policy(agent, ok), (None, None))
            for bad in ("auto", "eager"):
                err, warn = _harness.check_exec_policy(agent, bad)
                self.assertIsNotNone(err)
                self.assertIn(agent, err)
                self.assertIn("sandbox, off", err)
        for agent in ("orchestrator", "developer", "custom-x"):
            self.assertEqual(_harness.check_exec_policy(agent, "sandbox"), (None, None))
            self.assertEqual(_harness.check_exec_policy(agent, "off"), (None, None))
            for warn_value in ("auto", "eager"):
                err, warn = _harness.check_exec_policy(agent, warn_value)
                self.assertIsNone(err)
                self.assertIn(warn_value, warn)
        for bad in ("yolo", None, True, 1):
            err, _ = _harness.check_exec_policy("developer", bad)
            self.assertIsNotNone(err)


class HookFloor(unittest.TestCase):
    """Covers: BR-9 (M2, both harnesses)."""

    def ag(self, data) -> list[str]:
        return keys_of(_harness.validate_hook_wiring("antigravity", data, AG_HOOKS_REL, None))

    def test_br_9_today_antigravity_hooks_pass(self) -> None:
        self.assertEqual(_harness.validate_hook_wiring("antigravity", antigravity_hooks_today(), AG_HOOKS_REL, None), [])

    def test_br_9_antigravity_command_constant(self) -> None:
        self.assertEqual(_harness.HOOK_FLOOR["antigravity"]["command"], "python3 ./scripts/hooks/gate_guard.py")

    def test_br_9_antigravity_violations(self) -> None:
        cases = {
            "gate-guard.enabled": lambda d: d["gate-guard"].__setitem__("enabled", False),
            "gate-guard.PreInvocation": lambda d: d["gate-guard"].pop("PreInvocation"),
            "gate-guard.SessionStart[0].timeout": lambda d: d["gate-guard"]["SessionStart"][0].__setitem__("timeout", 1),
            "gate-guard.SessionStart": lambda d: d["gate-guard"]["SessionStart"].append(dict(d["gate-guard"]["SessionStart"][0])),
            "gate-guard.PreInvocation[0].command": lambda d: d["gate-guard"]["PreInvocation"][0].__setitem__("command", "true"),
            "gate-guard.PreToolUse[0].matcher": lambda d: d["gate-guard"]["PreToolUse"][0].__setitem__("matcher", "write_file"),
            "gate-guard.PreToolUse[0].hooks": lambda d: d["gate-guard"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "x", "timeout": 10}),
            "other": lambda d: d.__setitem__("other", {}),
            "gate-guard.Stop": lambda d: d["gate-guard"].__setitem__("Stop", []),
        }
        for key, mutate in cases.items():
            with self.subTest(key=key):
                data = antigravity_hooks_today()
                mutate(data)
                issues = _harness.validate_hook_wiring("antigravity", data, AG_HOOKS_REL, None)
                self.assertIn(key, keys_of(issues))
                self.assertTrue(all(f == AG_HOOKS_REL for f, _ in issues))
        data = antigravity_hooks_today()
        data["gate-guard"]["enabled"] = "true"
        self.assertIn("gate-guard.enabled", self.ag(data))

    def _claude_hooks(self) -> dict:
        return json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]

    def test_br_9_tracked_claude_settings_hooks_pass(self) -> None:
        self.assertEqual(_harness.validate_hook_wiring("claude-code", self._claude_hooks(), ".claude/settings.json", SELF_COMMAND), [])

    def test_br_9_frozen_hooks_pass(self) -> None:
        # R2-1: hook wiring read back from a frozen (load_overlay-style) document is still valid.
        frozen = _harness._freeze
        self.assertEqual(_harness.validate_hook_wiring("antigravity", frozen(antigravity_hooks_today()), AG_HOOKS_REL, None), [])
        self.assertEqual(_harness.validate_hook_wiring("claude-code", frozen(self._claude_hooks()), ".claude/settings.json", SELF_COMMAND), [])
        overlay_hooks = {"timeout": 10, "events": [{"event": "SessionStart"},
                                                   {"event": "PreToolUse", "matcher": "Edit|Write|MultiEdit|NotebookEdit"}]}
        self.assertEqual(_harness.validate_hook_wiring("claude-code", overlay_hooks, "o.json", None), [])
        self.assertEqual(_harness.validate_hook_wiring("claude-code", frozen(overlay_hooks), "o.json", None), [])
        bad = frozen({**antigravity_hooks_today(), "other": {}})
        self.assertIn("other", keys_of(_harness.validate_hook_wiring("antigravity", bad, AG_HOOKS_REL, None)))

    def test_br_9_claude_installed_violations(self) -> None:
        cases = {
            "hooks.SessionStart[0].hooks[0].command": lambda h: h["SessionStart"][0]["hooks"][0].__setitem__("command", "true"),
            "hooks.PreToolUse[0].matcher": lambda h: h["PreToolUse"][0].__setitem__("matcher", ".*"),
            "hooks.Stop": lambda h: h.__setitem__("Stop", []),
            "hooks.SessionStart[0].matcher": lambda h: h["SessionStart"][0].__setitem__("matcher", "Edit"),
            "hooks.PreToolUse[0].hooks[0].timeout": lambda h: h["PreToolUse"][0]["hooks"][0].__setitem__("timeout", 0),
            "hooks.PreToolUse[0].hooks[0].type": lambda h: h["PreToolUse"][0]["hooks"][0].__setitem__("type", "prompt"),
            "hooks.PreToolUse": lambda h: h.pop("PreToolUse"),
        }
        for key, mutate in cases.items():
            with self.subTest(key=key):
                hooks = self._claude_hooks()
                mutate(hooks)
                self.assertIn(key, keys_of(_harness.validate_hook_wiring("claude-code", hooks, ".claude/settings.json", SELF_COMMAND)))

    def test_br_9_matcher_fullmatch_single_group_and_inner_keys(self) -> None:
        # Verifier F-1 (both harnesses) and F-3 (exactly one group, inner-hook allow-list).
        data = antigravity_hooks_today()
        data["gate-guard"]["PreToolUse"][0]["matcher"] = "write_file|edit_file|.*"
        self.assertIn("gate-guard.PreToolUse[0].matcher", self.ag(data))
        data = antigravity_hooks_today()
        data["gate-guard"]["SessionStart"][0]["async"] = True
        self.assertIn("gate-guard.SessionStart[0].async", self.ag(data))
        cases = {
            "hooks.PreToolUse[0].matcher": lambda h: h["PreToolUse"][0].__setitem__("matcher", "Edit|Write|MultiEdit|NotebookEdit|.*"),
            "hooks.PreToolUse": lambda h: h["PreToolUse"].append(json.loads(json.dumps(h["PreToolUse"][0]))),
            "hooks.PreToolUse[0].hooks[0].async": lambda h: h["PreToolUse"][0]["hooks"][0].__setitem__("async", True),
        }
        for key, mutate in cases.items():
            with self.subTest(key=key):
                hooks = self._claude_hooks()
                mutate(hooks)
                self.assertIn(key, keys_of(_harness.validate_hook_wiring("claude-code", hooks, ".claude/settings.json", SELF_COMMAND)))

    def test_br_9_unknown_harness(self) -> None:
        with self.assertRaises(ValueError):
            _harness.validate_hook_wiring("other", {}, "x", None)


class LoadedFileAllowLists(unittest.TestCase):
    """Covers: BR-14 (N2)."""

    def test_br_14_tables(self) -> None:
        self.assertEqual(
            _harness.PLUGIN_JSON_KEYS,
            frozenset({"$schema", "name", "displayName", "version", "description", "logo", "suggestedPrompts",
                       "author", "homepage", "repository", "license", "keywords"}),
        )
        self.assertEqual(_harness.PLUGIN_AUTHOR_KEYS, frozenset({"name", "url"}))
        self.assertEqual(_harness.CLAUDE_SETTINGS_KEYS, frozenset({"hooks", "permissions"}))
        self.assertEqual(_harness.CLAUDE_PERMISSIONS_KEYS, frozenset({"deny"}))
        self.assertEqual(_harness.ANTIGRAVITY_HARNESS_ENTRIES, ("agents", "hooks.json", "plugin.json"))
        self.assertEqual(_harness.FORBIDDEN_PLUGIN_FILES, frozenset({"mcp_config.json", "mcp.json", ".antigravity-plugin"}))
        ag_req, ag_opt = _harness.AGENT_FRONTMATTER_KEYS["antigravity"]
        self.assertEqual(len(ag_req), 10)
        self.assertEqual(ag_opt, frozenset())
        self.assertEqual(_harness.AGENT_FRONTMATTER_KEYS["claude-code"], (frozenset({"name", "description", "tools"}), frozenset({"model"})))

    def test_br_14_plugin_manifest(self) -> None:
        self.assertEqual(_harness.check_plugin_manifest(plugin_json_today(), "harnesses/antigravity/plugin.json"), [])
        cases = {
            "disabled": lambda d: d.__setitem__("disabled", True),
            "skills": lambda d: d.__setitem__("skills", []),
            "author.email": lambda d: d["author"].__setitem__("email", "x"),
            "name": lambda d: d.__setitem__("name", "other"),
            "version": lambda d: d.__setitem__("version", 1),
            "keywords[0]": lambda d: d["keywords"].__setitem__(0, {}),
        }
        for key, mutate in cases.items():
            with self.subTest(key=key):
                data = plugin_json_today()
                mutate(data)
                issues = _harness.check_plugin_manifest(data, "harnesses/antigravity/plugin.json")
                self.assertIn(key, keys_of(issues))
        self.assertTrue(_harness.check_plugin_manifest([], "p.json"))

    def test_br_14_antigravity_agent_frontmatter_today(self) -> None:
        files = antigravity_agent_files()
        self.assertTrue(files)
        for path in files:
            fm, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
            with self.subTest(agent=path.name):
                self.assertEqual(_harness.check_agent_frontmatter("antigravity", fm, path.name), [])

    def test_br_14_frontmatter_violations(self) -> None:
        fm, _ = parse_frontmatter(antigravity_agent_files()[0].read_text(encoding="utf-8"))
        verifier = next(p for p in antigravity_agent_files() if p.stem == "verifier")
        vfm, _ = parse_frontmatter(verifier.read_text(encoding="utf-8"))
        for key in ("hooks", "mcpServers", "permissionMode"):
            with self.subTest(key=key):
                bad = dict(vfm, **{key: "x"})
                self.assertIn(key, keys_of(_harness.check_agent_frontmatter("antigravity", bad, "verifier.md")))
        missing = {k: v for k, v in vfm.items() if k != "inheritMcp"}
        self.assertIn("inheritMcp", keys_of(_harness.check_agent_frontmatter("antigravity", missing, "verifier.md")))
        self.assertIn("commandExecutionPolicy", keys_of(_harness.check_agent_frontmatter("antigravity", dict(vfm, commandExecutionPolicy="eager"), "verifier.md")))
        self.assertIn("inheritCustomizations", keys_of(_harness.check_agent_frontmatter("antigravity", dict(vfm, inheritCustomizations="yes"), "verifier.md")))
        self.assertIn("tools", keys_of(_harness.check_agent_frontmatter("antigravity", dict(vfm, tools=["read_file", "run_command", "write_file"]), "verifier.md")))
        reordered = dict(reversed(list(fm.items())))
        self.assertTrue(_harness.check_agent_frontmatter("antigravity", reordered, "x.md"))
        claude = {"name": "verifier", "description": "d", "tools": ["Read", "Bash"]}
        self.assertEqual(_harness.check_agent_frontmatter("claude-code", claude, ".claude/agents/verifier.md"), [])
        self.assertEqual(_harness.check_agent_frontmatter("claude-code", dict(claude, model="opus"), ".claude/agents/verifier.md"), [])
        self.assertIn("permissionMode", keys_of(_harness.check_agent_frontmatter("claude-code", dict(claude, permissionMode="bypassPermissions"), ".claude/agents/verifier.md")))
        self.assertIn("tools", keys_of(_harness.check_agent_frontmatter("claude-code", {"name": "verifier", "description": "d"}, ".claude/agents/verifier.md")))
        self.assertIn("tools", keys_of(_harness.check_agent_frontmatter("claude-code", dict(claude, tools=["Read", "Bash", "Edit"]), ".claude/agents/verifier.md")))

    def test_br_14_frontmatter_name_must_match_expected_agent(self) -> None:
        # Security 2: checks run against the expected agent (file stem or expected_name), not the declared name.
        claude = {"name": "verifer", "description": "d", "tools": ["Read", "Bash", "Edit"]}
        for rel, expected in ((".claude/agents/verifier.md", None), ("x.md", "verifier")):
            with self.subTest(rel=rel):
                keys = keys_of(_harness.check_agent_frontmatter("claude-code", claude, rel, expected_name=expected))
                self.assertIn("name", keys)
                self.assertIn("tools", keys)
        verifier = next(p for p in antigravity_agent_files() if p.stem == "verifier")
        vfm, _ = parse_frontmatter(verifier.read_text(encoding="utf-8"))
        bad = dict(vfm, name="verifer", commandExecutionPolicy="eager", tools=list(vfm["tools"]) + ["edit_file"])
        keys = keys_of(_harness.check_agent_frontmatter("antigravity", bad, "verifier.md"))
        for key in ("name", "commandExecutionPolicy", "tools"):
            self.assertIn(key, keys)
        self.assertEqual(_harness.check_agent_frontmatter("antigravity", vfm, "verifier.md"), [])

    def test_br_10_frontmatter_tool_map_passthrough(self) -> None:
        # Verifier F-5: the validated overlay map can be passed to the Claude frontmatter check.
        claude_map = {"read_file": {"native": ["Read", "Glob", "Grep"]}, "run_command": {"native": ["Bash"]},
                      "ask_question": {"native": ["AskUserQuestion"]}, "invoke_subagent": {"native": ["Agent"]}}
        rel = ".claude/agents/orchestrator.md"
        fm = {"name": "orchestrator", "description": "d", "tools": ["Read", "Bash", "Agent", "AskUserQuestion"]}
        self.assertEqual(_harness.check_agent_frontmatter("claude-code", fm, rel), [])
        self.assertIn("tools", keys_of(_harness.check_agent_frontmatter("claude-code", fm, rel, tool_map=claude_map)))
        full = dict(fm, tools=["Read", "Glob", "Grep", "Bash", "Agent", "AskUserQuestion"])
        self.assertEqual(_harness.check_agent_frontmatter("claude-code", full, rel, tool_map=claude_map), [])
        no_ask = dict(full, tools=["Read", "Glob", "Grep", "Bash", "Agent"])
        self.assertIn("tools", keys_of(_harness.check_agent_frontmatter("claude-code", no_ask, rel)))

    def test_br_14_claude_settings(self) -> None:
        tracked = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        trusted = {"Agent(verifier)", "Skill(workflow)"}
        self.assertEqual(_harness.check_claude_settings(tracked, ".claude/settings.json", SELF_COMMAND, trusted, tracked=True), [])
        written = dict(tracked, permissions={"deny": ["Agent(verifier)"]})
        self.assertEqual(_harness.check_claude_settings(written, "s.json", SELF_COMMAND, trusted, tracked=False), [])
        self.assertIn("permissions", keys_of(_harness.check_claude_settings(written, "s.json", SELF_COMMAND, trusted, tracked=True)))
        cases = {
            "disableAllHooks": dict(tracked, disableAllHooks=True),
            "permissions.defaultMode": dict(tracked, permissions={"defaultMode": "bypassPermissions"}),
            "permissions.allow": dict(tracked, permissions={"allow": ["Bash"]}),
            "permissions.deny[0]": dict(tracked, permissions={"deny": ["Bash(rm:*)"]}),
        }
        for key, data in cases.items():
            with self.subTest(key=key):
                self.assertIn(key, keys_of(_harness.check_claude_settings(data, "s.json", SELF_COMMAND, trusted, tracked=False)))
        self.assertIn("hooks.SessionStart[0].hooks[0].command",
                      keys_of(_harness.check_claude_settings(tracked, "s.json", "python3 /x/gate_guard.py", trusted, tracked=False)))


class ArtifactPaths(unittest.TestCase):
    """Covers: BR-13 (a; M3, N12)."""

    AGENTS = {"architect", "verifier"}

    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)
        (self.repo / "harnesses" / "antigravity" / "agents").mkdir(parents=True)
        (self.repo / ".claude" / "agents").mkdir(parents=True)

    def check(self, harness, rel, kind="generated", value="x", names=None):
        return _harness.check_artifact_path(self.repo, harness, Path(rel), names or self.AGENTS, kind=kind, value=value)

    def test_br_13_allowed_paths(self) -> None:
        root = self.repo.resolve()
        self.assertEqual(self.check("antigravity", "harnesses/antigravity/agents/architect.md"), root / "harnesses/antigravity/agents/architect.md")
        self.assertEqual(self.check("antigravity", "harnesses/antigravity/agents/verifier.md", value=None), root / "harnesses/antigravity/agents/verifier.md")
        self.assertEqual(self.check("claude-code", ".claude/agents/verifier.md"), root / ".claude/agents/verifier.md")
        self.assertEqual(self.check("claude-code", ".claude/settings.json", value="{}"), root / ".claude/settings.json")
        self.assertEqual(self.check("claude-code", root / ".claude/agents/architect.md"), root / ".claude/agents/architect.md")
        self.assertEqual(self.check("claude-code", ".claude/agents/myagent.md", kind="custom_agent", names={"myagent"}), root / ".claude/agents/myagent.md")
        self.assertEqual(self.check("antigravity", "harnesses/antigravity/agents/myagent.md", kind="custom_agent", names={"myagent"}), root / "harnesses/antigravity/agents/myagent.md")

    def test_br_13_rejected_paths(self) -> None:
        bad = [
            ("claude-code", "scripts/state.py", "generated", "x", None),
            ("antigravity", "../x.md", "generated", "x", None),
            ("antigravity", "harnesses/antigravity/agents/../../../scripts/state.md", "generated", "x", None),
            ("antigravity", "harnesses/antigravity/agents/ghost.md", "generated", "x", None),
            ("antigravity", ".claude/agents/architect.md", "generated", "x", None),
            ("claude-code", "harnesses/antigravity/agents/architect.md", "generated", "x", None),
            ("claude-code", ".claude/settings.json", "generated", None, None),
            ("claude-code", ".claude/settings.json", "generated", ..., None),
            ("claude-code", ".claude/settings.json", "custom_agent", "x", {"myagent"}),
            ("claude-code", ".claude/agents/other.md", "custom_agent", "x", {"myagent"}),
            ("antigravity", "agents/myagent.md", "custom_agent", "x", {"myagent"}),
            ("claude-code", ".claude/agents/Bad_Name.md", "generated", "x", {"Bad_Name"}),
            ("claude-code", ".claude/agents/verifier.md", "weird", "x", None),
            ("other", ".claude/agents/verifier.md", "generated", "x", None),
            ("claude-code", "/etc/passwd", "generated", "x", None),
        ]
        for harness, rel, kind, value, names in bad:
            with self.subTest(harness=harness, rel=rel, kind=kind, value=value):
                with self.assertRaises(ValueError):
                    self.check(harness, rel, kind=kind, value=value, names=names)

    def test_br_13_symlinked_parent_or_file_rejected(self) -> None:
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        shutil.rmtree(self.repo / ".claude")
        os.symlink(outside, self.repo / ".claude")
        with self.assertRaises(ValueError):
            self.check("claude-code", ".claude/agents/verifier.md")
        target = outside / "a.md"
        target.write_text("x", encoding="utf-8")
        os.symlink(target, self.repo / "harnesses" / "antigravity" / "agents" / "architect.md")
        with self.assertRaises(ValueError):
            self.check("antigravity", "harnesses/antigravity/agents/architect.md")


    def test_br_13_in_repo_symlinks_rejected(self) -> None:
        # Verifier F-2: symlinks that stay inside the repository are refused by the component walk.
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "state.py").write_text("x", encoding="utf-8")
        os.symlink("../../scripts/state.py", self.repo / ".claude" / "agents" / "verifier.md")
        with self.assertRaises(ValueError):
            self.check("claude-code", ".claude/agents/verifier.md")
        (self.repo / "elsewhere").mkdir()
        shutil.rmtree(self.repo / "harnesses" / "antigravity" / "agents")
        os.symlink("../../elsewhere", self.repo / "harnesses" / "antigravity" / "agents")
        with self.assertRaises(ValueError):
            self.check("antigravity", "harnesses/antigravity/agents/architect.md")


class Immutability(unittest.TestCase):
    """Covers: BR-13 (b; N5), NFR-3."""

    TABLES = (
        "HARNESSES", "NATIVE_CLASS", "CANONICAL_CLASS", "ROLE_TOOL_FLOOR", "DEFAULT_ROLE_FLOOR", "HOOK_FLOOR",
        "READ_ONLY", "EXEC_POLICIES", "READ_ONLY_EXEC_POLICIES", "WARN_EXEC_POLICIES", "ARTIFACT_PATTERNS",
        "PLUGIN_JSON_KEYS", "PLUGIN_AUTHOR_KEYS", "AGENT_FRONTMATTER_KEYS", "ANTIGRAVITY_FRONTMATTER_ORDER",
        "CLAUDE_SETTINGS_KEYS", "CLAUDE_PERMISSIONS_KEYS", "ANTIGRAVITY_HARNESS_ENTRIES", "FORBIDDEN_PLUGIN_FILES",
        "OVERLAY_TOP_KEYS", "GOVERNANCE_WORDS", "GOVERNANCE_KEY_HINTS", "CORE_MODULES", "FLOOR_NATIVES",
    )

    def _walk(self, name: str, value) -> None:
        if isinstance(value, MappingProxyType):
            with self.assertRaises(TypeError, msg=name):
                value["__probe__"] = 1  # type: ignore[index]
            for k, v in value.items():
                self._walk(f"{name}[{k!r}]", v)
        elif isinstance(value, tuple):
            with self.assertRaises(TypeError, msg=name):
                value[0] = 1  # type: ignore[index]
            for i, v in enumerate(value):
                self._walk(f"{name}[{i}]", v)
        elif isinstance(value, frozenset):
            with self.assertRaises(TypeError, msg=name):
                value[0] = 1  # type: ignore[index]
            for v in value:
                self._walk(f"{name}{{}}", v)
        else:
            self.assertIsInstance(value, (str, int, bool, type(None)), msg=f"{name} is mutable: {type(value)}")

    def test_br_13_every_table_is_immutable_at_every_depth(self) -> None:
        for name in self.TABLES:
            with self.subTest(table=name):
                value = getattr(_harness, name)
                self.assertIsInstance(value, (MappingProxyType, tuple, frozenset))
                self._walk(name, value)

    def test_br_13_every_public_uppercase_name_is_listed(self) -> None:
        public = {n for n in vars(_harness) if n.isupper() and not n.startswith("_")}
        self.assertEqual(public - set(self.TABLES) - {"TOKEN_PATTERN", "AGENT_NAME_PATTERN", "SUITE_TIMEOUT_SECONDS", "SUITE_DRAIN_SECONDS"}, set())


if __name__ == "__main__":
    unittest.main()
