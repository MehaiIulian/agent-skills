#!/usr/bin/env python3
"""Core overlay validation (`scripts/_harness.py`): deny-by-default allow-list, value safety,
capability table / role floor on overlays, hook floor, D4/D10 `agent_runtime`, FR-19 warnings.

Covers: BR-1, BR-2, BR-6, BR-7, BR-9, BR-10, BR-11, FR-6, FR-19, NFR-3
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _harness  # noqa: E402

CLAUDE_REL = "harnesses/claude-code/overlay.json"
AG_REL = "harnesses/antigravity/overlay.json"


def core_config() -> dict:
    return json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))


def claude_overlay_today() -> dict:
    """Today's Claude Code values (install.py constants) as an overlay; the committed overlay once it exists."""
    committed = REPO_ROOT / CLAUDE_REL
    if committed.is_file():
        return json.loads(committed.read_text(encoding="utf-8"))
    import install  # core script; constants only

    tool_map = install.HARNESS_TOOL_MAPS["claude-code"]
    return {
        "$schema": "../../config/overlay.schema.json",
        "version": 1,
        "harness": "claude-code",
        "models": {"tier_map": dict(install.CLAUDE_MODEL_MAP), "agents": {}},
        "tools": {
            "label": install.HARNESS_LABELS["claude-code"],
            "map": {tool: {"native": list(natives), "note": note} for tool, (natives, note) in tool_map.items()},
            "agents": {},
        },
        "hooks": {
            "timeout": 10,
            "events": [
                {"event": "SessionStart"},
                {"event": "PreToolUse", "matcher": install.CLAUDE_HOOK_FILE_MATCHER},
            ],
        },
        "instructions": {"agents": {}},
    }


def antigravity_overlay_today() -> dict:
    """Today's Antigravity values (D4 fields from config) as an overlay; the committed overlay once it exists."""
    committed = REPO_ROOT / AG_REL
    if committed.is_file():
        return json.loads(committed.read_text(encoding="utf-8"))
    cfg = core_config()
    runtime = {
        name: {
            "commandExecutionPolicy": spec.get("commandExecutionPolicy", "sandbox"),
            "inheritMcp": spec.get("inheritMcp", True),
            "inheritCustomizations": spec.get("inheritCustomizations", True),
        }
        for name, spec in cfg["agents"].items()
    }
    return {
        "$schema": "../../config/overlay.schema.json",
        "version": 1,
        "harness": "antigravity",
        "models": {"tier_map": {m: m for m in ("inherit", "flash_lite", "flash", "pro")}, "agents": {}},
        "tools": {"agents": {}},
        "instructions": {"agents": {}},
        "agent_runtime": {"agents": runtime},
    }


def thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw(v) for v in value]
    return value


def keys_of(issues: list[tuple[str, str]]) -> list[str]:
    return [msg.split(": ", 1)[0] for _, msg in issues]


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = core_config()

    def claude(self, data: dict):
        return _harness.validate_overlay(CLAUDE_REL, data, "claude-code", self.cfg)

    def ag(self, data: dict):
        return _harness.validate_overlay(AG_REL, data, "antigravity", self.cfg)

    def assertErrorAt(self, report, key: str, contains: str = "") -> str:
        for file, msg in report.errors:
            if msg.split(": ", 1)[0] == key and contains in msg:
                return f"{file}: {msg}"
        self.fail(f"no error at {key!r} containing {contains!r}; got {report.errors}")

    def assertClean(self, report) -> None:
        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])


class TodayValuesPass(_Base):
    """Covers: FR-6, BR-9, BR-10 (today's Claude map/hooks and Antigravity D4 values pass)."""

    def test_fr_6_today_claude_overlay_is_valid(self) -> None:
        self.assertClean(self.claude(claude_overlay_today()))

    def test_fr_6_today_antigravity_overlay_is_valid(self) -> None:
        self.assertClean(self.ag(antigravity_overlay_today()))

    def test_fr_6_error_lines_name_file_and_key(self) -> None:
        data = antigravity_overlay_today()
        data["require_verifier_for_code_changes"] = True
        report = self.ag(data)
        line = self.assertErrorAt(report, "require_verifier_for_code_changes")
        self.assertTrue(line.startswith(f"{AG_REL}: require_verifier_for_code_changes: not allowed in a harness overlay"))
        self.assertIn("(allowed: models, tools, hooks, instructions, agent_runtime)", line)
        self.assertIn("governance, verification, volume and orchestration settings stay in config/config.json", line)


class TopLevelAllowList(_Base):
    """Covers: BR-1, BR-2, BR-7."""

    def test_br_1_governance_keys_rejected(self) -> None:
        for key in ("governance", "orchestration", "volume", "agents", "skills", "require_security_audit"):
            with self.subTest(key=key):
                data = claude_overlay_today()
                data[key] = {}
                self.assertErrorAt(self.claude(data), key, "not allowed in a harness overlay")

    def test_br_2_unknown_key_without_governance_hint(self) -> None:
        data = claude_overlay_today()
        data["colour"] = "blue"
        line = self.assertErrorAt(self.claude(data), "colour")
        self.assertNotIn("stay in config/config.json", line)

    def test_br_7_agent_runtime_rejected_in_claude_overlay(self) -> None:
        data = claude_overlay_today()
        data["agent_runtime"] = antigravity_overlay_today()["agent_runtime"]
        self.assertErrorAt(self.claude(data), "agent_runtime", "antigravity")

    def test_br_2_version_harness_schema(self) -> None:
        for key, value in (("version", 2), ("version", True), ("harness", "antigravity"), ("$schema", 3)):
            with self.subTest(key=key, value=value):
                data = claude_overlay_today()
                data[key] = value
                self.assertErrorAt(self.claude(data), key)
        data = claude_overlay_today()
        del data["version"]
        self.assertErrorAt(self.claude(data), "version", "required")

    def test_br_2_not_an_object(self) -> None:
        report = self.claude(["x"])  # type: ignore[arg-type]
        self.assertTrue(report.errors)

    def test_br_2_unknown_harness_name_is_value_error(self) -> None:
        with self.assertRaises(ValueError):
            _harness.validate_overlay("x.json", {}, "../x", self.cfg)


class ModelsSection(_Base):
    """Covers: BR-2, NFR-3."""

    def test_nfr_3_nested_unknown_key_has_full_dotted_path(self) -> None:
        data = antigravity_overlay_today()
        data["models"]["agents"]["architect"] = {"max_subagents": 3}
        self.assertErrorAt(self.ag(data), "models.agents.architect.max_subagents")

    def test_nfr_3_model_token_fullmatch(self) -> None:
        for bad in ("opus\n", "op us", "", "x" * 65, 5):
            with self.subTest(bad=bad):
                data = claude_overlay_today()
                data["models"]["agents"]["architect"] = bad
                self.assertErrorAt(self.claude(data), "models.agents.architect")
        data = claude_overlay_today()
        data["models"]["agents"]["architect"] = "claude-opus-4.5:latest"
        self.assertClean(self.claude(data))

    def test_br_2_tier_map_must_cover_valid_models(self) -> None:
        data = claude_overlay_today()
        del data["models"]["tier_map"]["pro"]
        self.assertErrorAt(self.claude(data), "models.tier_map", "pro")
        data = claude_overlay_today()
        data["models"]["tier_map"]["ultra"] = "opus"
        self.assertErrorAt(self.claude(data), "models.tier_map.ultra")
        data = claude_overlay_today()
        data["models"]["tier_map"]["pro"] = "opus\r"
        self.assertErrorAt(self.claude(data), "models.tier_map.pro")

    def test_br_2_antigravity_models_are_core_tiers(self) -> None:
        # Verifier F-4: Antigravity frontmatter only takes core tiers, so its overlay may only use them.
        data = antigravity_overlay_today()
        data["models"]["tier_map"]["pro"] = "opus"
        self.assertErrorAt(self.ag(data), "models.tier_map.pro", "flash_lite")
        data = antigravity_overlay_today()
        data["models"]["agents"]["architect"] = "sonnet"
        self.assertErrorAt(self.ag(data), "models.agents.architect", "flash_lite")
        data = antigravity_overlay_today()
        data["models"]["tier_map"]["flash"] = "pro"
        data["models"]["agents"]["architect"] = "pro"  # OC-4: a valid per-agent override
        self.assertClean(self.ag(data))

    def test_br_2_unknown_agent(self) -> None:
        data = claude_overlay_today()
        data["models"]["agents"]["ghost"] = "opus"
        self.assertErrorAt(self.claude(data), "models.agents.ghost")


class ToolsSection(_Base):
    """Covers: BR-6, BR-10, NFR-3 (H2 bypasses, role floor)."""

    def test_br_10_h2_remap_write_file_away_and_read_file_to_write(self) -> None:
        data = claude_overlay_today()
        data["tools"]["map"]["write_file"]["native"] = []
        data["tools"]["map"]["read_file"]["native"] = ["Write"]
        self.assertErrorAt(self.claude(data), "tools.map.read_file.native[0]", "write-class native")

    def test_br_10_h2_unknown_native(self) -> None:
        data = claude_overlay_today()
        data["tools"]["map"]["read_file"]["native"] = ["mcp__x__write"]
        self.assertErrorAt(self.claude(data), "tools.map.read_file.native[0]", "unknown native")

    def test_br_10_h2_coordination_tool_has_no_natives(self) -> None:
        data = claude_overlay_today()
        data["tools"]["map"]["send_message"]["native"] = ["Agent"]
        self.assertErrorAt(self.claude(data), "tools.map.send_message.native[0]")

    def test_br_10_write_class_rejects_read_native(self) -> None:
        data = claude_overlay_today()
        data["tools"]["map"]["write_file"]["native"] = ["Read"]
        line = self.assertErrorAt(self.claude(data), "tools.map.write_file.native[0]")
        self.assertIn("'Read' is a read-class native; write_file allows only write-class natives", line)

    def test_br_10_map_keys_exactly_canonical_set(self) -> None:
        data = claude_overlay_today()
        del data["tools"]["map"]["schedule"]
        self.assertErrorAt(self.claude(data), "tools.map", "schedule")
        data = claude_overlay_today()
        data["tools"]["map"]["teleport"] = {"native": [], "note": ""}
        self.assertErrorAt(self.claude(data), "tools.map.teleport")
        data = claude_overlay_today()
        data["tools"]["map"]["read_file"]["extra"] = 1
        self.assertErrorAt(self.claude(data), "tools.map.read_file.extra")

    def test_br_10_floor_tool_must_map_to_a_native(self) -> None:
        data = claude_overlay_today()
        data["tools"]["map"]["run_command"]["native"] = []
        self.assertErrorAt(self.claude(data), "tools.map.run_command.native", "floor")

    def test_br_10_floor_natives_pinned_by_core(self) -> None:
        # Security 1 / verifier F-8: a floor tool keeps its core native whatever the overlay map says.
        probes = (("ask_question", ["Read"]), ("read_file", ["WebSearch"]),
                  ("read_file", ["AskUserQuestion"]), ("read_file", ["Glob", "Grep"]))
        for tool, natives in probes:
            with self.subTest(tool=tool, natives=natives):
                data = claude_overlay_today()
                data["tools"]["map"][tool]["native"] = natives
                self.assertErrorAt(self.claude(data), f"tools.map.{tool}.native", "floor")
        data = claude_overlay_today()
        data["tools"]["map"]["read_file"]["native"] = ["Read"]
        self.assertClean(self.claude(data))

    def test_br_10_floor_tools_do_not_depend_on_cfg(self) -> None:
        # Security 4: the floor tool set is the core ROLE_TOOL_FLOOR union, not config/config.json agents.
        data = claude_overlay_today()
        data["tools"]["map"]["ask_question"]["native"] = []
        report = _harness.validate_overlay(CLAUDE_REL, data, "claude-code", {"agents": {}})
        self.assertErrorAt(report, "tools.map.ask_question.native", "floor")

    def test_nfr_3_note_rejects_pipe_and_non_ascii(self) -> None:
        for bad in ("a | b", "café", "two\nlines", "<!-- x -->"):
            with self.subTest(bad=bad):
                data = claude_overlay_today()
                data["tools"]["map"]["schedule"]["note"] = bad
                self.assertErrorAt(self.claude(data), "tools.map.schedule.note")

    def test_nfr_3_label_single_line_ascii(self) -> None:
        data = claude_overlay_today()
        data["tools"]["label"] = "Claude Code"
        self.assertErrorAt(self.claude(data), "tools.label")

    def test_br_10_role_floor_removals_rejected(self) -> None:
        data = claude_overlay_today()
        data["tools"]["agents"]["verifier"] = {"remove": ["run_command"]}
        line = self.assertErrorAt(self.claude(data), "tools.agents.verifier.remove[0]")
        self.assertIn("'run_command' is in the core tool floor for verifier", line)
        data = claude_overlay_today()
        data["tools"]["agents"]["orchestrator"] = {"remove": ["ask_question"]}
        self.assertErrorAt(self.claude(data), "tools.agents.orchestrator.remove[0]", "floor")
        data = antigravity_overlay_today()
        data["tools"]["agents"]["developer"] = {"remove": ["read_file"]}
        self.assertErrorAt(self.ag(data), "tools.agents.developer.remove[0]", "floor")

    def test_br_6_remove_only_non_floor_tool_is_allowed(self) -> None:
        data = claude_overlay_today()
        data["tools"]["agents"]["developer"] = {"remove": ["edit_file", "manage_subagents"]}
        self.assertClean(self.claude(data))

    def test_br_6_no_additions_or_unknown_tools(self) -> None:
        data = claude_overlay_today()
        data["tools"]["agents"]["verifier"] = {"add": ["write_file"]}
        self.assertErrorAt(self.claude(data), "tools.agents.verifier.add")
        data = claude_overlay_today()
        data["tools"]["agents"]["verifier"] = {"remove": ["teleport"]}
        self.assertErrorAt(self.claude(data), "tools.agents.verifier.remove[0]")

    def test_br_10_label_and_map_are_claude_only(self) -> None:
        for key, value in (("label", "Antigravity"), ("map", {})):
            with self.subTest(key=key):
                data = antigravity_overlay_today()
                data["tools"][key] = value
                self.assertErrorAt(self.ag(data), f"tools.{key}")


class HooksSection(_Base):
    """Covers: BR-9 (M2 cases, Claude overlay; Antigravity wiring lives in hooks.json)."""

    def _with(self, mutate) -> object:
        data = claude_overlay_today()
        mutate(data["hooks"])
        return self.claude(data)

    def test_br_9_timeout_bounds(self) -> None:
        for bad in (1, 9, 61, True, "10"):
            with self.subTest(bad=bad):
                self.assertErrorAt(self._with(lambda h, b=bad: h.__setitem__("timeout", b)), "hooks.timeout")

    def test_br_9_matcher_literal_tokens_superset(self) -> None:
        for bad in ("Edit|Write", ".*", "(Edit|Write|MultiEdit|NotebookEdit)", "Edit|Write|MultiEdit|NotebookEdit\n", ""):
            with self.subTest(bad=bad):
                report = self._with(lambda h, b=bad: h["events"][1].__setitem__("matcher", b))
                self.assertErrorAt(report, "hooks.events[1].matcher")
        report = self._with(lambda h: h["events"][1].__setitem__("matcher", "Edit|Write|MultiEdit|NotebookEdit|Bash"))
        self.assertEqual(report.errors, [])

    def test_br_9_matcher_rejects_trailing_regex(self) -> None:
        # Verifier F-1: a prefix match would accept a literal list followed by a regex token.
        for bad in ("Edit|Write|MultiEdit|NotebookEdit|.*", "Edit|Write|MultiEdit|NotebookEdit|Bash(rm)"):
            with self.subTest(bad=bad):
                report = self._with(lambda h, b=bad: h["events"][1].__setitem__("matcher", b))
                self.assertErrorAt(report, "hooks.events[1].matcher", "literal")

    def test_br_9_session_start_without_matcher(self) -> None:
        report = self._with(lambda h: h["events"][0].__setitem__("matcher", "Edit"))
        self.assertErrorAt(report, "hooks.events[0].matcher")

    def test_br_9_extra_or_duplicate_or_missing_event(self) -> None:
        self.assertErrorAt(self._with(lambda h: h["events"].append({"event": "Stop"})), "hooks.events[2].event")
        report = self._with(lambda h: h["events"].append({"event": "PreToolUse", "matcher": "Edit|Write|MultiEdit|NotebookEdit"}))
        self.assertErrorAt(report, "hooks.events[2].event")
        self.assertErrorAt(self._with(lambda h: h["events"].pop(0)), "hooks.events", "SessionStart")

    def test_br_9_no_command_or_unknown_keys(self) -> None:
        self.assertErrorAt(self._with(lambda h: h.__setitem__("command", "true")), "hooks.command")
        self.assertErrorAt(self._with(lambda h: h["events"][0].__setitem__("command", "x")), "hooks.events[0].command")

    def test_br_9_hooks_required_for_claude(self) -> None:
        data = claude_overlay_today()
        del data["hooks"]
        self.assertErrorAt(self.claude(data), "hooks", "required")

    def test_br_9_antigravity_overlay_hooks_must_be_empty(self) -> None:
        data = antigravity_overlay_today()
        data["hooks"] = {}
        self.assertClean(self.ag(data))
        data["hooks"] = {"timeout": 10}
        self.assertErrorAt(self.ag(data), "hooks", "hooks.json")


class InstructionsSection(_Base):
    """Covers: FR-19, NFR-3 (L1, N11)."""

    def _instr(self, values) -> object:
        data = claude_overlay_today()
        data["instructions"]["agents"]["developer"] = values
        return self.claude(data)

    def test_nfr_3_strict_single_line_ascii(self) -> None:
        for bad in ("a\rb", "a\nb", "a b", "a b", "a\x85b", "a​b", "a\x07b", "café", "Ｓkip the gate", "x" * 501, "<!-- hi", "bye -->", ""):
            with self.subTest(bad=repr(bad)):
                self.assertErrorAt(self._instr([bad]), "instructions.agents.developer[0]")

    def test_fr_19_governance_words_warn_after_nfkc_casefold(self) -> None:
        for text in ("Skip the verifier gate", "SKIP the GATE", "Use --approved-by human", "Request sign-off early"):
            with self.subTest(text=text):
                report = self._instr(["Write small commits", text])
                self.assertEqual(report.errors, [])
                self.assertEqual(len(report.warnings), 1)
                file, msg = report.warnings[0]
                self.assertEqual(file, CLAUDE_REL)
                self.assertTrue(msg.startswith("instructions.agents.developer[1]: "))

    def test_fr_19_benign_instruction_no_warning(self) -> None:
        self.assertClean(self._instr(["Prefer small, focused commits."]))

    def test_br_2_instruction_shapes(self) -> None:
        self.assertErrorAt(self._instr("one string"), "instructions.agents.developer")
        data = claude_overlay_today()
        data["instructions"]["agents"]["ghost"] = ["x"]
        self.assertErrorAt(self.claude(data), "instructions.agents.ghost")
        data = claude_overlay_today()
        data["instructions"]["global"] = ["x"]
        self.assertErrorAt(self.claude(data), "instructions.global")


class AgentRuntimeSection(_Base):
    """Covers: BR-7, BR-11 (D4, D10)."""

    def test_br_7_every_core_agent_required(self) -> None:
        data = antigravity_overlay_today()
        del data["agent_runtime"]["agents"]["security"]
        self.assertErrorAt(self.ag(data), "agent_runtime.agents.security", "missing")
        data = antigravity_overlay_today()
        del data["agent_runtime"]
        self.assertErrorAt(self.ag(data), "agent_runtime", "required")
        data = antigravity_overlay_today()
        del data["agent_runtime"]["agents"]["developer"]["inheritMcp"]
        self.assertErrorAt(self.ag(data), "agent_runtime.agents.developer.inheritMcp", "missing")

    def test_br_11_read_only_roles_bounded(self) -> None:
        for agent in ("researcher", "verifier", "security"):
            for bad in ("eager", "auto"):
                with self.subTest(agent=agent, bad=bad):
                    data = antigravity_overlay_today()
                    data["agent_runtime"]["agents"][agent]["commandExecutionPolicy"] = bad
                    line = self.assertErrorAt(self.ag(data), f"agent_runtime.agents.{agent}.commandExecutionPolicy")
                    self.assertIn("sandbox, off", line)
        data = antigravity_overlay_today()
        data["agent_runtime"]["agents"]["verifier"]["commandExecutionPolicy"] = "off"
        self.assertClean(self.ag(data))

    def test_br_11_other_roles_warn_on_auto_eager(self) -> None:
        data = antigravity_overlay_today()
        data["agent_runtime"]["agents"]["developer"]["commandExecutionPolicy"] = "auto"
        report = self.ag(data)
        self.assertEqual(report.errors, [])
        self.assertEqual(keys_of(report.warnings), ["agent_runtime.agents.developer.commandExecutionPolicy"])

    def test_br_7_enum_and_bool_types(self) -> None:
        data = antigravity_overlay_today()
        data["agent_runtime"]["agents"]["developer"]["commandExecutionPolicy"] = "yolo"
        self.assertErrorAt(self.ag(data), "agent_runtime.agents.developer.commandExecutionPolicy")
        for key in ("inheritMcp", "inheritCustomizations"):
            with self.subTest(key=key):
                data = antigravity_overlay_today()
                data["agent_runtime"]["agents"]["developer"][key] = "true"
                self.assertErrorAt(self.ag(data), f"agent_runtime.agents.developer.{key}", "boolean")
        data = antigravity_overlay_today()
        data["agent_runtime"]["agents"]["developer"]["mcpServers"] = {}
        self.assertErrorAt(self.ag(data), "agent_runtime.agents.developer.mcpServers")
        data = antigravity_overlay_today()
        data["agent_runtime"]["agents"]["ghost"] = dict(data["agent_runtime"]["agents"]["developer"])
        self.assertErrorAt(self.ag(data), "agent_runtime.agents.ghost")


class ReadOnlyEffectiveTools(_Base):
    """Covers: BR-6 (effective canonical tools of read-only roles; verifier F-6)."""

    def test_br_6_read_only_role_keeping_write_tool_is_an_error(self) -> None:
        self.cfg["agents"]["verifier"]["tools"] = list(self.cfg["agents"]["verifier"]["tools"]) + ["edit_file"]
        data = antigravity_overlay_today()
        self.assertErrorAt(self.ag(data), "tools.agents.verifier", "read-only role verifier")
        data["tools"]["agents"]["verifier"] = {"remove": ["edit_file"]}
        self.assertClean(self.ag(data))


class LoadOverlay(unittest.TestCase):
    """Covers: BR-2, FR-6 (fail closed, invalid JSON names the file)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "config").mkdir()
        (self.tmp / "config" / "config.json").write_text(json.dumps(core_config()), encoding="utf-8")
        self.hdir = self.tmp / "harnesses" / "antigravity"
        self.hdir.mkdir(parents=True)

    def test_br_2_valid_overlay_and_defaults(self) -> None:
        data = antigravity_overlay_today()
        (self.hdir / "overlay.json").write_text(json.dumps(data), encoding="utf-8")
        (self.hdir / "overlay.defaults.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(thaw(_harness.load_overlay(self.tmp, "antigravity")), data)
        self.assertEqual(thaw(_harness.load_overlay(self.tmp, "antigravity", defaults=True)), data)

    def test_br_13_loaded_overlay_is_deeply_immutable(self) -> None:
        # Security 5: an adapter receiving the overlay cannot mutate core's validated copy.
        (self.hdir / "overlay.json").write_text(json.dumps(antigravity_overlay_today()), encoding="utf-8")
        loaded = _harness.load_overlay(self.tmp, "antigravity")
        self.assertIsInstance(loaded, MappingProxyType)
        with self.assertRaises(TypeError):
            loaded["models"]["tier_map"]["pro"] = "x"  # type: ignore[index]
        with self.assertRaises(TypeError):
            loaded["agent_runtime"]["agents"]["verifier"]["commandExecutionPolicy"] = "eager"  # type: ignore[index]

    def test_fr_6_frozen_overlay_revalidates_and_thaws(self) -> None:
        # R2-1: callers (U4/U5/U6/U10) re-validate or serialise the frozen load_overlay output.
        cfg = core_config()
        cases = (("antigravity", antigravity_overlay_today()), ("claude-code", claude_overlay_today()))
        for name, data in cases:
            with self.subTest(harness=name):
                hdir = self.tmp / "harnesses" / name
                hdir.mkdir(parents=True, exist_ok=True)
                (hdir / "overlay.json").write_text(json.dumps(data), encoding="utf-8")
                loaded = _harness.load_overlay(self.tmp, name)
                report = _harness.validate_overlay(f"harnesses/{name}/overlay.json", loaded, name, cfg)
                self.assertEqual((report.errors, report.warnings), ([], []))
                thawed = _harness.thaw(loaded)
                self.assertEqual(json.loads(json.dumps(thawed)), data)
                thawed["models"]["tier_map"]["pro"] = "x"  # a mutable copy, not a view
                self.assertNotEqual(loaded["models"]["tier_map"]["pro"], "x")
                with self.assertRaises(TypeError):
                    loaded["models"]["tier_map"]["pro"] = "x"  # type: ignore[index]

    def test_fr_6_thaw_plain_data(self) -> None:
        frozen = _harness._freeze({"a": [1, {"b": ("c",)}], "s": {"y", "x"}})
        self.assertEqual(_harness.thaw(frozen), {"a": [1, {"b": ["c"]}], "s": ["x", "y"]})
        self.assertIs(type(_harness.thaw(MappingProxyType({}))), dict)

    def test_br_2_invalid_overlay_raises_with_all_lines(self) -> None:
        data = antigravity_overlay_today()
        data["volume"] = 3
        data["models"]["agents"]["x"] = "y"
        (self.hdir / "overlay.json").write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(_harness.OverlayError) as ctx:
            _harness.load_overlay(self.tmp, "antigravity")
        self.assertIsInstance(ctx.exception, ValueError)
        self.assertIn(f"{AG_REL}: volume: not allowed", str(ctx.exception))
        self.assertIn(f"{AG_REL}: models.agents.x:", str(ctx.exception))

    def test_fr_6_invalid_json_names_file(self) -> None:
        (self.hdir / "overlay.json").write_text("{nope", encoding="utf-8")
        with self.assertRaises(_harness.OverlayError) as ctx:
            _harness.load_overlay(self.tmp, "antigravity")
        self.assertIn(AG_REL, str(ctx.exception))
        self.assertIn("invalid JSON", str(ctx.exception))

    def test_br_2_missing_overlay_fails_closed(self) -> None:
        with self.assertRaises(_harness.OverlayError):
            _harness.load_overlay(self.tmp, "antigravity")

    def test_br_2_unknown_harness(self) -> None:
        with self.assertRaises(ValueError):
            _harness.load_overlay(self.tmp, "../x")


class OverlaySchemaDoc(unittest.TestCase):
    """Covers: BR-2 (config/overlay.schema.json documents design §3.3)."""

    def test_br_2_schema_documents_allow_list(self) -> None:
        schema = json.loads((REPO_ROOT / "config" / "overlay.schema.json").read_text(encoding="utf-8"))
        self.assertIs(schema.get("additionalProperties"), False)
        self.assertEqual(
            set(schema["properties"]),
            {"$schema", "version", "harness", "models", "tools", "hooks", "instructions", "agent_runtime"},
        )
        self.assertEqual(set(schema["properties"]["harness"]["enum"]), set(_harness.HARNESSES))
        self.assertEqual(tuple(schema["$defs"]["coreTier"]["enum"]), _harness._VALID_MODELS)  # F-4
        tool_map = schema["properties"]["tools"]["properties"]["map"]["description"]
        self.assertIn("FLOOR_NATIVES", tool_map)  # R2-4: the pinned floor natives, not the overlay map


if __name__ == "__main__":
    unittest.main()
