"""Unit U1: per-project tuning model (`scripts/_tuning.py`).

Covers: BR-1, BR-3, BR-4, BR-5, BR-7, FR-1, FR-2, FR-3, NFR-3.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _tuning  # noqa: E402
from _frontmatter import discover_skills  # noqa: E402


def load_cfg() -> dict:
    return json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))


KNOWN_SKILLS = discover_skills(REPO_ROOT)


def bound_skills(cfg: dict, *, exclude_agents: tuple[str, ...] = ()) -> list[str]:
    out: set[str] = set()
    for name, spec in cfg["agents"].items():
        if name in exclude_agents or not spec.get("enabled", True):
            continue
        out.update(spec.get("skills", []))
    return sorted(out)


class TempProjectMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestConstantsAndPath(unittest.TestCase):
    # Covers: FR-1, NFR-3
    def test_fr_1_constants(self) -> None:
        self.assertEqual(_tuning.TUNING_FILE, "tuning.json")
        self.assertEqual(_tuning.HISTORY_CAP, 50)
        self.assertTrue(issubclass(_tuning.TuningError, ValueError))

    def test_fr_1_tuning_path_is_sibling_of_profile(self) -> None:
        project = Path("/some/project")
        self.assertEqual(_tuning.tuning_path(project), project / ".aidlc" / "tuning.json")


class TestLoadTuning(TempProjectMixin, unittest.TestCase):
    # Covers: BR-1, FR-1
    def test_br_1_absent_file_returns_none(self) -> None:
        self.assertIsNone(_tuning.load_tuning(self.project))

    def test_fr_1_valid_object_is_returned(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"version": 1, "agents": {}}), encoding="utf-8")
        self.assertEqual(_tuning.load_tuning(self.project), {"version": 1, "agents": {}})

    def test_fr_1_malformed_json_raises(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_tuning(self.project)
        self.assertIn("tuning.json", str(ctx.exception))

    def test_fr_1_non_object_raises(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("[1, 2]", encoding="utf-8")
        with self.assertRaises(_tuning.TuningError):
            _tuning.load_tuning(self.project)

    def test_fr_1_non_utf8_file_raises_tuning_error(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"agents": "\xff\xfe"}')
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_tuning(self.project)
        self.assertIn("tuning.json", str(ctx.exception))

    def test_fr_1_directory_raises_tuning_error(self) -> None:
        _tuning.tuning_path(self.project).mkdir(parents=True)
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_tuning(self.project)
        self.assertIn("tuning.json", str(ctx.exception))

    def test_fr_1_unreadable_file_reports_read_error_not_json(self) -> None:
        # Covers: FR-1 (L-2 hardening)
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertRaises(_tuning.TuningError) as ctx:
                _tuning.load_tuning(self.project)
        message = str(ctx.exception)
        self.assertIn("tuning.json", message)
        self.assertIn("could not be read", message)
        self.assertNotIn("not valid JSON", message)
        self.assertIsInstance(ctx.exception.__cause__, PermissionError)

    def test_fr_1_deeply_nested_json_raises_tuning_error_not_recursion(self) -> None:
        # Covers: FR-1, BR-6 (hardening: RecursionError from json.loads)
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("[" * 200000, encoding="utf-8")
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_tuning(self.project)
        self.assertIn("tuning.json", str(ctx.exception))
        self.assertIn("too deeply nested", str(ctx.exception))

    def test_fr_3_deeply_nested_json_fails_load_effective(self) -> None:
        # Covers: FR-3, BR-6
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text('{"agents": ' + "[" * 200000, encoding="utf-8")
        with self.assertRaises(_tuning.TuningError):
            _tuning.load_effective(self.project, load_cfg(), REPO_ROOT)

    def test_fr_1_broken_symlink_raises_tuning_error(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.symlink_to(self.project / "missing-target.json")
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_tuning(self.project)
        self.assertIn("tuning.json", str(ctx.exception))

    def test_br_1_absent_with_existing_aidlc_dir_returns_none(self) -> None:
        _tuning.tuning_path(self.project).parent.mkdir(parents=True)
        self.assertIsNone(_tuning.load_tuning(self.project))

    def test_fr_1_valid_symlink_to_file_is_read(self) -> None:
        target = self.project / "real.json"
        target.write_text(json.dumps({"version": 1}), encoding="utf-8")
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.symlink_to(target)
        self.assertEqual(_tuning.load_tuning(self.project), {"version": 1})



class TestTuningPresenceIsStrict(TempProjectMixin, unittest.TestCase):
    """BR-6 (U3 round-2 hardening): an uncheckable tuning path is an error, never "untuned"."""

    def tearDown(self) -> None:
        aidlc = self.project / ".aidlc"
        if aidlc.is_dir():
            aidlc.chmod(0o755)
        super().tearDown()

    # Covers: BR-1
    def test_br_1_tuning_present_false_when_absent(self) -> None:
        self.assertFalse(_tuning.tuning_present(self.project))
        _tuning.tuning_path(self.project).parent.mkdir(parents=True)
        self.assertFalse(_tuning.tuning_present(self.project))

    # Covers: BR-1
    def test_br_1_aidlc_regular_file_counts_as_absent(self) -> None:
        (self.project / ".aidlc").write_text("", encoding="utf-8")  # lstat -> ENOTDIR
        self.assertFalse(_tuning.tuning_present(self.project))
        self.assertIsNone(_tuning.load_tuning(self.project))

    # Covers: BR-6, FR-1
    def test_br_6_tuning_present_true_for_file_dir_and_broken_symlink(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.symlink_to(self.project / "missing.json")
        self.assertTrue(_tuning.tuning_present(self.project))
        path.unlink()
        path.mkdir()
        self.assertTrue(_tuning.tuning_present(self.project))

    # Covers: BR-6, FR-1
    def test_br_6_lstat_permission_error_raises_tuning_error(self) -> None:
        with mock.patch.object(_tuning.os, "lstat", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(_tuning.TuningError) as ctx:
                _tuning.load_tuning(self.project)
            with self.assertRaises(_tuning.TuningError):
                _tuning.tuning_present(self.project)
        message = str(ctx.exception)
        self.assertIn("tuning.json", message)
        self.assertIn("could not be checked", message)
        self.assertIsInstance(ctx.exception.__cause__, PermissionError)

    # Covers: BR-6, FR-1
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses directory permissions")
    def test_br_6_untraversable_aidlc_raises_tuning_error(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("{}", encoding="utf-8")
        path.parent.chmod(0o000)
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_tuning(self.project)
        self.assertIn("could not be checked", str(ctx.exception))
        with self.assertRaises(_tuning.TuningError):
            _tuning.load_effective(self.project, load_cfg(), REPO_ROOT)


class TestValidateTuning(unittest.TestCase):
    # Covers: FR-3, BR-4, BR-5
    def setUp(self) -> None:
        self.cfg = load_cfg()

    def errors(self, data: dict) -> list[str]:
        return _tuning.validate_tuning(data, self.cfg, KNOWN_SKILLS)

    def assertOneErrorMentions(self, errors: list[str], *needles: str) -> None:
        self.assertTrue(errors, "expected at least one error")
        joined = "\n".join(errors)
        for needle in needles:
            self.assertIn(needle, joined)

    def test_fr_3_valid_example_from_design_has_no_errors(self) -> None:
        allow = bound_skills(self.cfg, exclude_agents=("operator",))
        data = {
            "version": 1,
            "agents": {
                "developer": {"model": "pro", "skills": ["tdd-implementation", "systematic-debugging"]},
                "operator": {"enabled": False},
            },
            "orchestration": {"max_parallel_subagents": 2},
            "skills": allow,
            "set_by": "cli",
            "updated_at": "2026-12-10T12:00:00+00:00",
            "history": [{"change": "x", "set_by": "cli", "at": "2026-12-10T12:00:00+00:00"}],
        }
        self.assertEqual(self.errors(data), [])

    def test_fr_3_empty_tuning_is_valid(self) -> None:
        self.assertEqual(self.errors({}), [])
        self.assertEqual(self.errors({"skills": None}), [])

    def test_fr_3_all_allowed_agent_fields_accepted(self) -> None:
        data = {
            "agents": {
                "developer": {
                    "enabled": True,
                    "model": "flash",
                    "tools": ["read_file", "edit_file"],
                    "skills": ["tdd-implementation"],
                    "custom_instructions": ["Be terse."],
                    "can_spawn_subagents": False,
                    "max_subagents": 0,
                }
            }
        }
        self.assertEqual(self.errors(data), [])

    def test_fr_3_all_allowed_orchestration_keys_accepted(self) -> None:
        data = {
            "orchestration": {
                "protocol": "swarm",
                "allow_dynamic_subagents": False,
                "max_nesting_depth": 5,
                "max_parallel_subagents": 12,
                "default_dynamic_subagent_model": "flash_lite",
                "max_review_rounds": 10,
                "workspace_isolation_for_parallel_authors": "branch",
                "context_rotation_threshold_pct": 20,
                "max_steps_before_handoff": 100,
                "fresh_subagent_per_unit": False,
            }
        }
        self.assertEqual(self.errors(data), [])

    def test_fr_3_unknown_top_level_key(self) -> None:
        self.assertOneErrorMentions(self.errors({"governance": {"mode": "strict"}}), "governance")

    def test_fr_3_bad_version(self) -> None:
        self.assertTrue(self.errors({"version": 2}))
        self.assertTrue(self.errors({"version": True}))

    def test_fr_3_sections_must_be_objects(self) -> None:
        self.assertOneErrorMentions(self.errors({"agents": []}), "agents")
        self.assertOneErrorMentions(self.errors({"orchestration": 3}), "orchestration")
        self.assertOneErrorMentions(self.errors({"agents": {"developer": "pro"}}), "developer")

    def test_fr_3_unknown_agent(self) -> None:
        self.assertOneErrorMentions(self.errors({"agents": {"ghost": {"model": "pro"}}}), "ghost")

    def test_fr_3_unknown_agent_field(self) -> None:
        errors = self.errors({"agents": {"developer": {"description": "x"}}})
        self.assertOneErrorMentions(errors, "developer", "description")
        errors = self.errors({"agents": {"developer": {"commandExecutionPolicy": "off"}}})
        self.assertOneErrorMentions(errors, "commandExecutionPolicy", "harnesses/antigravity/overlay.json agent_runtime")
        self.assertEqual(len(errors), 1, errors)

    def test_fr_3_unknown_model(self) -> None:
        self.assertOneErrorMentions(self.errors({"agents": {"developer": {"model": "gpt"}}}), "gpt")

    def test_fr_3_unknown_tool(self) -> None:
        errors = self.errors({"agents": {"developer": {"tools": ["read_file", "teleport"]}}})
        self.assertOneErrorMentions(errors, "teleport")

    def test_fr_3_unknown_skill_in_agent(self) -> None:
        errors = self.errors({"agents": {"developer": {"skills": ["no-such-skill"]}}})
        self.assertOneErrorMentions(errors, "no-such-skill")

    def test_fr_3_unknown_skill_in_allow_list(self) -> None:
        errors = self.errors({"skills": bound_skills(self.cfg) + ["no-such-skill"]})
        self.assertOneErrorMentions(errors, "no-such-skill")

    def test_fr_3_type_checks(self) -> None:
        bad_fields = [
            {"enabled": "yes"},
            {"enabled": 1},
            {"model": 3},
            {"tools": "read_file"},
            {"tools": ["read_file", 3]},
            {"skills": "tdd-implementation"},
            {"custom_instructions": "Be terse."},
            {"custom_instructions": ["ok", None]},
            {"can_spawn_subagents": 0},
            {"max_subagents": True},
            {"max_subagents": "2"},
            {"max_subagents": 2.0},
        ]
        for fields in bad_fields:
            with self.subTest(fields=fields):
                self.assertTrue(self.errors({"agents": {"developer": fields}}))
        self.assertTrue(self.errors({"skills": "workflow"}))
        self.assertTrue(self.errors({"skills": ["workflow", 1]}))
        self.assertTrue(self.errors({"set_by": 3}))
        self.assertTrue(self.errors({"updated_at": 3}))
        self.assertTrue(self.errors({"history": {}}))

    def test_fr_3_max_subagents_range(self) -> None:
        for value, ok in ((0, True), (12, True), (-1, False), (13, False)):
            with self.subTest(value=value):
                errs = self.errors({"agents": {"developer": {"max_subagents": value}}})
                self.assertEqual(errs == [], ok, errs)

    def test_fr_3_orchestration_ranges_and_choices(self) -> None:
        cases = [
            ("max_nesting_depth", 1, True), ("max_nesting_depth", 0, False), ("max_nesting_depth", 6, False),
            ("max_parallel_subagents", 1, True), ("max_parallel_subagents", 0, False),
            ("max_parallel_subagents", 13, False), ("max_parallel_subagents", True, False),
            ("max_review_rounds", 1, True), ("max_review_rounds", 0, False), ("max_review_rounds", 11, False),
            ("context_rotation_threshold_pct", 90, True), ("context_rotation_threshold_pct", 19, False),
            ("context_rotation_threshold_pct", 91, False),
            ("max_steps_before_handoff", 5, True), ("max_steps_before_handoff", 4, False),
            ("max_steps_before_handoff", 101, False),
            ("protocol", "hybrid", True), ("protocol", "mesh", False),
            ("default_dynamic_subagent_model", "pro", True), ("default_dynamic_subagent_model", "gpt", False),
            ("workspace_isolation_for_parallel_authors", "share", True),
            ("workspace_isolation_for_parallel_authors", "fork", False),
            ("allow_dynamic_subagents", True, True), ("allow_dynamic_subagents", "true", False),
            ("fresh_subagent_per_unit", 1, False),
        ]
        for key, value, ok in cases:
            with self.subTest(key=key, value=value):
                errs = self.errors({"orchestration": {key: value}})
                self.assertEqual(errs == [], ok, errs)

    def test_fr_3_unknown_orchestration_key(self) -> None:
        errs = self.errors({"orchestration": {"handoff_max_tokens": 900}})
        self.assertOneErrorMentions(errs, "handoff_max_tokens")

    def test_br_4_locked_orchestration_keys(self) -> None:
        for key in (
            "require_verifier_for_code_changes",
            "require_security_audit_for_sensitive_changes",
            "require_traceability_for_operation",
            "fast_track_conductor_may_author",
        ):
            for value in (True, False):
                with self.subTest(key=key, value=value):
                    errs = self.errors({"orchestration": {key: value}})
                    self.assertOneErrorMentions(errs, key)
                    self.assertRegex("\n".join(errs), r"(?i)locked|global-only")

    def test_br_4_orchestrator_and_verifier_cannot_be_disabled(self) -> None:
        for agent in ("orchestrator", "verifier"):
            with self.subTest(agent=agent):
                errs = self.errors({"agents": {agent: {"enabled": False}}})
                self.assertOneErrorMentions(errs, agent)
        self.assertEqual(self.errors({"agents": {"verifier": {"enabled": True}}}), [])

    def test_br_4_other_agents_can_be_disabled(self) -> None:
        self.assertEqual(self.errors({"agents": {"operator": {"enabled": False}}}), [])

    def test_br_4_read_only_roles_cannot_gain_write_tools(self) -> None:
        for agent in ("researcher", "verifier", "security"):
            for tool in ("edit_file", "write_file"):
                with self.subTest(agent=agent, tool=tool):
                    tools = list(self.cfg["agents"][agent]["tools"]) + [tool]
                    errs = self.errors({"agents": {agent: {"tools": tools}}})
                    self.assertOneErrorMentions(errs, agent, tool)

    def test_d16_read_only_roles_cannot_gain_spawn_tools(self) -> None:
        for agent in ("researcher", "verifier", "security"):
            for tool in ("invoke_subagent", "define_subagent", "run_workflow"):
                with self.subTest(agent=agent, tool=tool):
                    tools = list(self.cfg["agents"][agent]["tools"]) + [tool]
                    errs = self.errors({"agents": {agent: {"tools": tools}}})
                    self.assertOneErrorMentions(errs, agent, tool)

    def test_d16_existing_tuning_granting_security_invoke_subagent_is_rejected(self) -> None:
        errs = self.errors({"agents": {"security": {"tools": ["read_file", "run_command", "invoke_subagent"]}}})
        self.assertOneErrorMentions(errs, "security", "invoke_subagent")

    def test_d16_global_config_granting_spawn_tool_is_rejected(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"]["verifier"]["tools"].append("invoke_subagent")
        errs = _tuning.validate_tuning({}, cfg, KNOWN_SKILLS)
        self.assertOneErrorMentions(errs, "verifier", "invoke_subagent")
        self.assertEqual(_tuning.read_only_violations(cfg), errs)
        self.assertEqual(_tuning.read_only_violations(self.cfg), [])

    def test_br_4_read_only_check_uses_effective_tools(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"]["security"]["tools"].append("edit_file")
        # A tuning that leaves tools untouched still yields effective write tools -> error.
        errs = _tuning.validate_tuning({"agents": {"security": {"model": "pro"}}}, cfg, KNOWN_SKILLS)
        self.assertOneErrorMentions(errs, "security", "edit_file")
        # A tuning that sets a read-only list fixes it.
        errs = _tuning.validate_tuning(
            {"agents": {"security": {"tools": ["read_file"]}}}, cfg, KNOWN_SKILLS
        )
        self.assertEqual(errs, [])

    def test_br_4_writer_roles_may_drop_or_keep_write_tools(self) -> None:
        self.assertEqual(self.errors({"agents": {"developer": {"tools": ["read_file"]}}}), [])

    def test_br_5_allow_list_must_cover_enabled_agents_skills(self) -> None:
        allow = [s for s in bound_skills(self.cfg) if s != "tdd-implementation"]
        errs = self.errors({"skills": allow})
        self.assertOneErrorMentions(errs, "developer", "tdd-implementation")

    def test_br_5_disabled_agent_skills_need_not_be_listed(self) -> None:
        operator_only = set(self.cfg["agents"]["operator"]["skills"]) - set(
            bound_skills(self.cfg, exclude_agents=("operator",))
        )
        self.assertTrue(operator_only, "fixture assumption: operator has a unique skill")
        allow = bound_skills(self.cfg, exclude_agents=("operator",))
        self.assertTrue(self.errors({"skills": allow}))
        self.assertEqual(self.errors({"skills": allow, "agents": {"operator": {"enabled": False}}}), [])

    def test_br_5_uses_effective_agent_skills(self) -> None:
        # Pinned fixture: only an enabled developer binds "refactoring", whatever config.json holds.
        cfg = copy.deepcopy(self.cfg)
        for name, spec in cfg["agents"].items():
            skills = [s for s in spec.get("skills", []) if s != "refactoring"]
            spec["skills"] = skills + ["refactoring"] if name == "developer" else skills
        cfg["agents"]["developer"]["enabled"] = True
        allow = [s for s in bound_skills(cfg) if s != "refactoring"]
        # The global developer binds refactoring -> error until the override drops it.
        errs = _tuning.validate_tuning({"skills": allow}, cfg, KNOWN_SKILLS)
        self.assertOneErrorMentions(errs, "refactoring", "developer")
        dev_skills = [s for s in cfg["agents"]["developer"]["skills"] if s != "refactoring"]
        errs = _tuning.validate_tuning(
            {"skills": allow, "agents": {"developer": {"skills": dev_skills}}}, cfg, KNOWN_SKILLS
        )
        self.assertEqual(errs, [])

    def test_br_5_agent_skill_reenabled_must_be_listed(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"]["operator"]["enabled"] = False
        allow = bound_skills(cfg)
        errs = _tuning.validate_tuning(
            {"skills": allow, "agents": {"operator": {"enabled": True}}}, cfg, KNOWN_SKILLS
        )
        self.assertOneErrorMentions(errs, "operator")

    def test_fr_3_collects_all_errors(self) -> None:
        errs = self.errors(
            {
                "bogus": 1,
                "agents": {"ghost": {}, "developer": {"model": "gpt"}},
                "orchestration": {"require_verifier_for_code_changes": False},
            }
        )
        self.assertGreaterEqual(len(errs), 4)

    def test_fr_3_validate_does_not_mutate_inputs(self) -> None:
        data = {"agents": {"developer": {"model": "pro"}}, "skills": bound_skills(self.cfg)}
        before_data, before_cfg = copy.deepcopy(data), copy.deepcopy(self.cfg)
        self.errors(data)
        self.assertEqual(data, before_data)
        self.assertEqual(self.cfg, before_cfg)


class TestEffectiveConfig(unittest.TestCase):
    # Covers: FR-2, BR-1, BR-3, BR-7
    def setUp(self) -> None:
        self.cfg = load_cfg()

    def test_br_1_none_returns_equal_copy(self) -> None:
        out = _tuning.effective_config(self.cfg, None)
        self.assertEqual(out, self.cfg)
        self.assertIsNot(out, self.cfg)
        out["agents"]["developer"]["tools"].append("schedule")
        self.assertNotIn("schedule", self.cfg["agents"]["developer"]["tools"])

    def test_br_1_empty_tuning_equals_cfg(self) -> None:
        self.assertEqual(_tuning.effective_config(self.cfg, {}), self.cfg)
        self.assertEqual(
            _tuning.effective_config(self.cfg, {"agents": {}, "orchestration": {}, "skills": None}), self.cfg
        )

    def test_fr_2_overrides_applied_others_follow_global(self) -> None:
        tuning = {
            "agents": {"developer": {"model": "pro"}, "operator": {"enabled": False}},
            "orchestration": {"max_review_rounds": 5},
        }
        out = _tuning.effective_config(self.cfg, tuning)
        self.assertEqual(out["agents"]["developer"]["model"], "pro")
        self.assertFalse(out["agents"]["operator"]["enabled"])
        self.assertEqual(out["orchestration"]["max_review_rounds"], 5)
        expected = copy.deepcopy(self.cfg)
        expected["agents"]["developer"]["model"] = "pro"
        expected["agents"]["operator"]["enabled"] = False
        expected["orchestration"]["max_review_rounds"] = 5
        self.assertEqual(out, expected)

    def test_br_3_list_fields_replace_global(self) -> None:
        tuning = {
            "agents": {
                "developer": {
                    "tools": ["read_file"],
                    "skills": ["tdd-implementation"],
                    "custom_instructions": ["Only Python."],
                }
            }
        }
        out = _tuning.effective_config(self.cfg, tuning)
        dev = out["agents"]["developer"]
        self.assertEqual(dev["tools"], ["read_file"])
        self.assertEqual(dev["skills"], ["tdd-implementation"])
        self.assertEqual(dev["custom_instructions"], ["Only Python."])

    def test_fr_2_never_mutates_inputs(self) -> None:
        tuning = {"agents": {"developer": {"tools": ["read_file"]}}, "orchestration": {"max_parallel_subagents": 2}}
        cfg_before, tuning_before = copy.deepcopy(self.cfg), copy.deepcopy(tuning)
        out = _tuning.effective_config(self.cfg, tuning)
        self.assertEqual(self.cfg, cfg_before)
        self.assertEqual(tuning, tuning_before)
        out["agents"]["developer"]["tools"].append("edit_file")
        self.assertEqual(tuning, tuning_before)

    def test_br_7_tuning_parallel_cap_wins_over_global(self) -> None:
        out = _tuning.effective_config(self.cfg, {"orchestration": {"max_parallel_subagents": 2}})
        self.assertEqual(out["orchestration"]["max_parallel_subagents"], 2)
        self.assertEqual(out["governance"], self.cfg["governance"])
        self.assertEqual(out["volume"], self.cfg["volume"])

    def test_fr_2_only_agents_and_orchestration_change(self) -> None:
        tuning = {"skills": ["workflow"], "set_by": "cli", "history": [], "version": 1}
        out = _tuning.effective_config(self.cfg, tuning)
        self.assertEqual(out, self.cfg)
        self.assertNotIn("skills", out)

    def test_br_4_locked_keys_never_applied(self) -> None:
        tuning = {"orchestration": {"require_verifier_for_code_changes": False}}
        out = _tuning.effective_config(self.cfg, tuning)
        self.assertTrue(out["orchestration"]["require_verifier_for_code_changes"])

    def test_br_4_always_enabled_agents_cannot_be_disabled_in_effective_config(self) -> None:
        tuning = {"agents": {"orchestrator": {"enabled": False, "model": "pro"}, "verifier": {"enabled": False}}}
        out = _tuning.effective_config(self.cfg, tuning)
        for name in ("orchestrator", "verifier"):
            self.assertEqual(out["agents"][name].get("enabled"), self.cfg["agents"][name].get("enabled"), name)
        self.assertEqual(out["agents"]["orchestrator"]["model"], "pro")  # other fields still apply
        # Validation still reports the locked override.
        self.assertTrue(_tuning.validate_tuning(tuning, self.cfg, KNOWN_SKILLS))

    def test_br_4_read_only_roles_never_gain_write_tools_in_effective_config(self) -> None:
        for name in ("researcher", "verifier", "security"):
            with self.subTest(agent=name):
                tuning = {"agents": {name: {"tools": ["read_file", "edit_file", "write_file", "run_command"]}}}
                out = _tuning.effective_config(self.cfg, tuning)
                self.assertEqual(out["agents"][name]["tools"], ["read_file", "run_command"])
                self.assertTrue(_tuning.validate_tuning(tuning, self.cfg, KNOWN_SKILLS))

    def test_d16_read_only_roles_never_gain_spawn_tools_in_effective_config(self) -> None:
        for name in ("researcher", "verifier", "security"):
            with self.subTest(agent=name):
                tuning = {"agents": {name: {"tools": ["read_file", "invoke_subagent", "define_subagent",
                                                      "run_workflow", "run_command"]}}}
                out = _tuning.effective_config(self.cfg, tuning)
                self.assertEqual(out["agents"][name]["tools"], ["read_file", "run_command"])

    def test_br_4_always_enabled_lock_ignores_non_true_enabled_values(self) -> None:
        # Covers: BR-4 (M-1 hardening): any non-True `enabled` is ignored for locked agents.
        for name in ("orchestrator", "verifier"):
            for value in (None, 0, "", [], "false", False, {}, 0.0):
                with self.subTest(agent=name, value=value):
                    out = _tuning.effective_config(self.cfg, {"agents": {name: {"enabled": value, "model": "pro"}}})
                    self.assertEqual(
                        "enabled" in out["agents"][name], "enabled" in self.cfg["agents"][name]
                    )
                    self.assertEqual(out["agents"][name].get("enabled"), self.cfg["agents"][name].get("enabled"))
                    self.assertEqual(out["agents"][name]["model"], "pro")

    def test_br_4_always_enabled_lock_restores_absent_global_enabled(self) -> None:
        # Covers: BR-4 (M-1 hardening): a global spec without `enabled` stays without it.
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"]["verifier"].pop("enabled", None)
        for value in (None, 0, "false", False):
            with self.subTest(value=value):
                out = _tuning.effective_config(cfg, {"agents": {"verifier": {"enabled": value}}})
                self.assertNotIn("enabled", out["agents"]["verifier"])

    def test_br_4_always_enabled_lock_keeps_explicit_true(self) -> None:
        # Covers: BR-4: `enabled: true` is a valid override and is applied as-is.
        out = _tuning.effective_config(self.cfg, {"agents": {"verifier": {"enabled": True}}})
        self.assertIs(out["agents"]["verifier"]["enabled"], True)

    def test_br_4_read_only_lock_restores_global_tools_for_malformed_tools(self) -> None:
        # Covers: BR-4 (M-1 hardening): non-list / mixed-type tools fall back to global tools.
        for name in ("researcher", "verifier", "security"):
            for value in ("edit_file", ["read_file", 1, "edit_file"], ["edit_file", None], None, 5, {"edit_file": 1}):
                with self.subTest(agent=name, value=value):
                    out = _tuning.effective_config(self.cfg, {"agents": {name: {"tools": value}}})
                    self.assertEqual(out["agents"][name].get("tools"), self.cfg["agents"][name].get("tools"))
                    self.assertEqual("tools" in out["agents"][name], "tools" in self.cfg["agents"][name])

    def test_br_4_read_only_lock_drops_tools_when_global_has_none(self) -> None:
        # Covers: BR-4 (M-1 hardening): malformed tools with no global tools leave the key absent.
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"]["security"].pop("tools", None)
        out = _tuning.effective_config(cfg, {"agents": {"security": {"tools": "edit_file"}}})
        self.assertNotIn("tools", out["agents"]["security"])

    def test_br_4_writer_roles_keep_write_tools_in_effective_config(self) -> None:
        tuning = {"agents": {"developer": {"tools": ["read_file", "edit_file", "write_file"]}}}
        out = _tuning.effective_config(self.cfg, tuning)
        self.assertEqual(out["agents"]["developer"]["tools"], ["read_file", "edit_file", "write_file"])

    def test_br_4_effective_config_locks_do_not_mutate_tuning(self) -> None:
        tuning = {"agents": {"researcher": {"tools": ["read_file", "edit_file"]}, "verifier": {"enabled": False}}}
        before = copy.deepcopy(tuning)
        _tuning.effective_config(self.cfg, tuning)
        self.assertEqual(tuning, before)

    def test_br_1_untuned_identity_keeps_global_read_only_tools(self) -> None:
        # Locks only filter what tuning supplies; untuned output equals cfg exactly, even if the
        # global config itself were to grant a write tool to a read-only role.
        cfg = copy.deepcopy(self.cfg)
        cfg["agents"]["researcher"]["tools"] = ["read_file", "edit_file"]
        self.assertEqual(_tuning.effective_config(cfg, None), cfg)
        self.assertEqual(_tuning.effective_config(cfg, {}), cfg)
        self.assertEqual(_tuning.effective_config(cfg, {"agents": {"researcher": {"model": "pro"}}})["agents"]
                         ["researcher"]["tools"], ["read_file", "edit_file"])


class TestEffectiveSkillsAndOverridden(unittest.TestCase):
    # Covers: BR-3, BR-5, FR-1
    def test_br_5_effective_skills_all_when_untuned(self) -> None:
        self.assertEqual(_tuning.effective_skills(None, KNOWN_SKILLS), sorted(KNOWN_SKILLS))
        self.assertEqual(_tuning.effective_skills({}, KNOWN_SKILLS), sorted(KNOWN_SKILLS))
        self.assertEqual(_tuning.effective_skills({"skills": None}, KNOWN_SKILLS), sorted(KNOWN_SKILLS))

    def test_br_5_effective_skills_sorted_allow_list(self) -> None:
        out = _tuning.effective_skills({"skills": ["workflow", "code-review"]}, KNOWN_SKILLS)
        self.assertEqual(out, ["code-review", "workflow"])

    def test_br_5_effective_skills_drops_unknown(self) -> None:
        out = _tuning.effective_skills({"skills": ["workflow", "ghost", "workflow"]}, KNOWN_SKILLS)
        self.assertEqual(out, ["workflow"])

    def test_br_3_overridden_fields(self) -> None:
        tuning = {
            "agents": {"developer": {"model": "pro", "tools": ["read_file"]}, "operator": {"enabled": False}},
            "orchestration": {"max_parallel_subagents": 2},
            "skills": ["workflow", "code-review"],
            "set_by": "cli",
        }
        self.assertEqual(
            _tuning.overridden_fields(tuning),
            {
                "agents.developer": {"model", "tools"},
                "agents.operator": {"enabled"},
                "orchestration": {"max_parallel_subagents"},
                "skills": {"workflow", "code-review"},
            },
        )

    def test_br_3_overridden_fields_empty(self) -> None:
        self.assertEqual(_tuning.overridden_fields(None), {})
        self.assertEqual(_tuning.overridden_fields({}), {})
        self.assertEqual(
            _tuning.overridden_fields({"agents": {"developer": {}}, "orchestration": {}, "skills": None}), {}
        )


class TestWriteTuning(TempProjectMixin, unittest.TestCase):
    # Covers: FR-1, NFR-3, BR-3
    def test_fr_1_writes_sparse_data_with_metadata(self) -> None:
        data = {"agents": {"developer": {"model": "pro"}}}
        stored = _tuning.write_tuning(self.project, data, "cli", "tune-agent developer --model pro")
        on_disk = json.loads(_tuning.tuning_path(self.project).read_text(encoding="utf-8"))
        self.assertEqual(stored, on_disk)
        self.assertEqual(on_disk["version"], 1)
        self.assertEqual(on_disk["agents"], {"developer": {"model": "pro"}})
        self.assertNotIn("orchestration", on_disk)
        self.assertNotIn("skills", on_disk)
        self.assertEqual(on_disk["set_by"], "cli")
        self.assertIsInstance(on_disk["updated_at"], str)
        self.assertEqual(len(on_disk["history"]), 1)
        entry = on_disk["history"][0]
        self.assertEqual(entry["change"], "tune-agent developer --model pro")
        self.assertEqual(entry["set_by"], "cli")
        self.assertEqual(entry["at"], on_disk["updated_at"])
        self.assertEqual(
            set(on_disk), {"version", "agents", "set_by", "updated_at", "history"}
        )

    def test_fr_1_round_trip_with_load(self) -> None:
        data = {"orchestration": {"max_parallel_subagents": 2}, "skills": ["workflow"]}
        stored = _tuning.write_tuning(self.project, data, "cli", "x")
        self.assertEqual(_tuning.load_tuning(self.project), stored)
        self.assertEqual(stored["skills"], ["workflow"])
        self.assertEqual(stored["orchestration"], {"max_parallel_subagents": 2})

    def test_br_3_empty_agent_entries_dropped(self) -> None:
        stored = _tuning.write_tuning(
            self.project, {"agents": {"developer": {}, "operator": {"enabled": False}}}, "cli", "x"
        )
        self.assertEqual(stored["agents"], {"operator": {"enabled": False}})

    def test_fr_1_does_not_mutate_input(self) -> None:
        data = {"agents": {"developer": {"model": "pro"}}, "history": []}
        before = copy.deepcopy(data)
        _tuning.write_tuning(self.project, data, "cli", "x")
        self.assertEqual(data, before)

    def test_nfr_3_history_appends_and_caps(self) -> None:
        for i in range(_tuning.HISTORY_CAP + 5):
            stored = _tuning.write_tuning(self.project, {"orchestration": {"max_review_rounds": 3}}, "cli", f"c{i}")
        self.assertEqual(len(stored["history"]), _tuning.HISTORY_CAP)
        self.assertEqual(stored["history"][-1]["change"], f"c{_tuning.HISTORY_CAP + 4}")
        self.assertEqual(stored["history"][0]["change"], "c5")

    def test_nfr_3_history_survives_corrupt_existing_file(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("{broken", encoding="utf-8")
        stored = _tuning.write_tuning(self.project, {}, "cli", "fresh")
        self.assertEqual([h["change"] for h in stored["history"]], ["fresh"])

    def test_nfr_3_history_survives_non_utf8_existing_file(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"history": [{"change": "\xff\xfe"}]}')
        stored = _tuning.write_tuning(self.project, {}, "cli", "fresh")
        self.assertEqual([h["change"] for h in stored["history"]], ["fresh"])
        self.assertEqual(_tuning.load_tuning(self.project), stored)

    def test_fr_1_malformed_sections_rejected_before_writing(self) -> None:
        bad = [
            {"agents": []},
            {"agents": "developer"},
            {"agents": {"developer": ["model", "pro"]}},
            {"agents": {"developer": None}},
            {"orchestration": []},
            {"orchestration": "max_parallel_subagents=2"},
            {"skills": "workflow"},
            {"skills": ["workflow", 3]},
            {"skills": {"workflow": True}},
        ]
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(_tuning.TuningError):
                    _tuning.write_tuning(self.project, data, "cli", "x")
                self.assertFalse(_tuning.tuning_path(self.project).exists())

    def test_fr_1_null_and_absent_sections_accepted(self) -> None:
        stored = _tuning.write_tuning(
            self.project, {"agents": None, "orchestration": None, "skills": None}, "cli", "x"
        )
        self.assertEqual(set(stored), {"version", "set_by", "updated_at", "history"})

    def test_nfr_3_atomic_write_leaves_original_on_failure(self) -> None:
        _tuning.write_tuning(self.project, {"agents": {"developer": {"model": "pro"}}}, "cli", "first")
        path = _tuning.tuning_path(self.project)
        original = path.read_text(encoding="utf-8")
        with mock.patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                _tuning.write_tuning(self.project, {"agents": {"developer": {"model": "flash"}}}, "cli", "second")
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["tuning.json"])

    def test_nfr_3_no_tmp_left_after_success(self) -> None:
        _tuning.write_tuning(self.project, {}, "cli", "x")
        self.assertEqual(sorted(p.name for p in _tuning.tuning_path(self.project).parent.iterdir()), ["tuning.json"])

    def test_nfr_3_unique_temp_file_in_same_dir_and_cleaned_up(self) -> None:
        # Covers: NFR-3 (L-3 hardening): temp name is unique per write, never the fixed sibling,
        # lives next to tuning.json, and is removed after success and after failure.
        path = _tuning.tuning_path(self.project)
        seen: list[Path] = []
        real_replace = Path.replace

        def spy(src: Path, dst: Path) -> Path:
            seen.append(Path(src))
            self.assertTrue(Path(src).exists())
            return real_replace(src, dst)

        with mock.patch.object(Path, "replace", spy):
            _tuning.write_tuning(self.project, {}, "cli", "one")
            _tuning.write_tuning(self.project, {}, "cli", "two")
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0], seen[1])
        for tmp in seen:
            self.assertEqual(tmp.parent, path.parent)
            self.assertNotEqual(tmp.name, "tuning.json.tmp")
            self.assertFalse(tmp.exists())
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["tuning.json"])

        # A pre-existing legacy fixed-name temp file is neither used nor clobbered.
        legacy = path.parent / "tuning.json.tmp"
        legacy.write_text("other writer", encoding="utf-8")
        with mock.patch.object(Path, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                _tuning.write_tuning(self.project, {"agents": {"developer": {"model": "flash"}}}, "cli", "fail")
        self.assertEqual(legacy.read_text(encoding="utf-8"), "other writer")
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["tuning.json", "tuning.json.tmp"])

    def test_nfr_3_temp_file_removed_when_serialisation_fails(self) -> None:
        # Covers: NFR-3 (L-3 hardening): failure while writing the temp file leaves no leftovers.
        _tuning.write_tuning(self.project, {}, "cli", "first")
        path = _tuning.tuning_path(self.project)
        original = path.read_text(encoding="utf-8")
        with mock.patch.object(_tuning.json, "dump", side_effect=RuntimeError("boom")), \
                mock.patch.object(_tuning.json, "dumps", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                _tuning.write_tuning(self.project, {}, "cli", "second")
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["tuning.json"])

    def test_fr_1_non_object_rejected(self) -> None:
        with self.assertRaises(_tuning.TuningError):
            _tuning.write_tuning(self.project, [], "cli", "x")  # type: ignore[arg-type]
        self.assertFalse(_tuning.tuning_path(self.project).exists())


class TestDigestAndDescribe(unittest.TestCase):
    # Covers: FR-1, BR-3
    def test_fr_1_digest_none(self) -> None:
        self.assertIsNone(_tuning.tuning_digest(None))

    def test_fr_1_digest_is_sha256_hex(self) -> None:
        digest = _tuning.tuning_digest({"agents": {"developer": {"model": "pro"}}})
        self.assertRegex(digest or "", r"^[0-9a-f]{64}$")

    def test_fr_1_digest_ignores_metadata_and_key_order(self) -> None:
        a = {"agents": {"developer": {"model": "pro", "enabled": True}}, "set_by": "cli", "updated_at": "t1",
             "history": [{"change": "a"}], "version": 1}
        b = {"version": 1, "history": [], "updated_at": "t2", "set_by": "hook",
             "agents": {"developer": {"enabled": True, "model": "pro"}}}
        self.assertEqual(_tuning.tuning_digest(a), _tuning.tuning_digest(b))

    def test_fr_1_digest_changes_with_content(self) -> None:
        base = {"agents": {"developer": {"model": "pro"}}}
        variants = [
            {"agents": {"developer": {"model": "flash"}}},
            {**base, "orchestration": {"max_parallel_subagents": 2}},
            {**base, "skills": ["workflow"]},
        ]
        digests = {_tuning.tuning_digest(base)} | {_tuning.tuning_digest(v) for v in variants}
        self.assertEqual(len(digests), 4)

    def test_fr_1_digest_canonical_json(self) -> None:
        tuning = {"skills": ["workflow"], "agents": {"developer": {"model": "pro"}}, "orchestration": {}}
        payload = json.dumps(
            {"agents": {"developer": {"model": "pro"}}, "orchestration": {}, "skills": ["workflow"]},
            sort_keys=True,
            separators=(",", ":"),
        )
        self.assertEqual(_tuning.tuning_digest(tuning), hashlib.sha256(payload.encode("utf-8")).hexdigest())

    def test_fr_1_digest_ignores_skill_order_and_duplicates(self) -> None:
        a = {"skills": ["workflow", "code-review"]}
        self.assertEqual(_tuning.tuning_digest(a), _tuning.tuning_digest({"skills": ["code-review", "workflow"]}))
        self.assertEqual(
            _tuning.tuning_digest(a), _tuning.tuning_digest({"skills": ["code-review", "workflow", "code-review"]})
        )

    def test_fr_1_digest_ignores_empty_agent_entries_and_sections(self) -> None:
        base = {"agents": {"developer": {"model": "pro"}}}
        same = [
            {"agents": {"developer": {"model": "pro"}, "operator": {}}},
            {**base, "orchestration": {}},
            {**base, "skills": None},
        ]
        for variant in same:
            with self.subTest(variant=variant):
                self.assertEqual(_tuning.tuning_digest(variant), _tuning.tuning_digest(base))
        empty = _tuning.tuning_digest({})
        for variant in ({"agents": {}}, {"agents": {"developer": {}}}, {"orchestration": {}}, {"skills": None}):
            with self.subTest(variant=variant):
                self.assertEqual(_tuning.tuning_digest(variant), empty)

    def test_fr_1_digest_keeps_empty_allow_list_distinct_from_null(self) -> None:
        self.assertNotEqual(_tuning.tuning_digest({"skills": []}), _tuning.tuning_digest({"skills": None}))

    def test_fr_1_describe_none(self) -> None:
        self.assertEqual(_tuning.describe_tuning(None), "")

    def test_fr_1_describe_design_example(self) -> None:
        tuning = {
            "agents": {"operator": {"enabled": False}, "developer": {"model": "pro"}},
            "orchestration": {"max_parallel_subagents": 2},
            "skills": ["workflow", "subagent-orchestration", "tdd-implementation", "code-review"],
        }
        text = _tuning.describe_tuning(tuning)
        self.assertTrue(text.startswith("Project tuning:"))
        self.assertNotIn("\n", text)
        self.assertIn("2 agent override(s) (developer, operator off)", text)
        self.assertIn("max_parallel_subagents=2", text)
        self.assertIn("4 skills allowed", text)

    def test_fr_1_describe_partial(self) -> None:
        text = _tuning.describe_tuning({"orchestration": {"fresh_subagent_per_unit": False, "max_review_rounds": 5}})
        self.assertTrue(text.startswith("Project tuning:"))
        self.assertIn("fresh_subagent_per_unit=false", text)
        self.assertIn("max_review_rounds=5", text)
        self.assertNotIn("agent override", text)
        self.assertNotIn("allowed", text)

    def test_fr_1_describe_no_overrides(self) -> None:
        text = _tuning.describe_tuning({"set_by": "cli"})
        self.assertTrue(text.startswith("Project tuning:"))
        self.assertNotIn("\n", text)


    def test_fr_1_describe_never_raises_on_malformed_data(self) -> None:
        # Covers: FR-1 (L-1 hardening): the hook calls describe_tuning on unvalidated data.
        cases = [
            {"skills": [[1]]},
            {"skills": [{"a": 1}, "workflow", "workflow", 3, None]},
            {"skills": "workflow"},
            {"agents": [1, 2]},
            {"agents": "developer"},
            {"agents": {"developer": [1], "operator": None, "verifier": {"enabled": [1]}}},
            {"orchestration": [["max_review_rounds", 5]]},
            {"orchestration": "x"},
            {"orchestration": {"max_review_rounds": [1, {"a": None}]}},
            {"agents": None, "orchestration": None, "skills": None},
            [],
            [1, 2],
            "tuning",
            42,
            3.5,
            True,
            False,
        ]
        for value in cases:
            with self.subTest(value=value):
                text = _tuning.describe_tuning(value)  # type: ignore[arg-type]
                self.assertIsInstance(text, str)
                self.assertTrue(text.startswith("Project tuning:"))
                self.assertNotIn("\n", text)

    def test_fr_1_describe_counts_only_string_skills(self) -> None:
        # Covers: FR-1 (L-1 hardening)
        text = _tuning.describe_tuning({"skills": [[1], "workflow", "workflow", 3, "code-review"]})
        self.assertIn("2 skills allowed", text)
        self.assertIn("1 skill allowed", _tuning.describe_tuning({"skills": ["workflow", {"x": 1}]}))
        self.assertIn("0 skills allowed", _tuning.describe_tuning({"skills": [[1]]}))


class TestLoadEffective(TempProjectMixin, unittest.TestCase):
    # Covers: BR-1, FR-2, FR-3
    def setUp(self) -> None:
        super().setUp()
        self.cfg = load_cfg()

    def test_br_1_untuned_identity(self) -> None:
        eff, tuning = _tuning.load_effective(self.project, self.cfg, REPO_ROOT)
        self.assertIsNone(tuning)
        self.assertEqual(eff, self.cfg)
        self.assertIsNot(eff, self.cfg)
        self.assertFalse((self.project / ".aidlc").exists())

    def test_fr_2_valid_tuning_merged(self) -> None:
        _tuning.write_tuning(self.project, {"agents": {"developer": {"model": "pro"}}}, "cli", "x")
        eff, tuning = _tuning.load_effective(self.project, self.cfg, REPO_ROOT)
        self.assertEqual(eff["agents"]["developer"]["model"], "pro")
        self.assertEqual(tuning["agents"], {"developer": {"model": "pro"}})

    def test_fr_3_invalid_tuning_raises_with_all_errors(self) -> None:
        _tuning.write_tuning(
            self.project,
            {
                "agents": {"verifier": {"enabled": False}, "developer": {"skills": ["no-such-skill"]}},
                "orchestration": {"require_verifier_for_code_changes": False},
            },
            "cli",
            "x",
        )
        with self.assertRaises(_tuning.TuningError) as ctx:
            _tuning.load_effective(self.project, self.cfg, REPO_ROOT)
        msg = str(ctx.exception)
        for needle in ("verifier", "no-such-skill", "require_verifier_for_code_changes"):
            self.assertIn(needle, msg)

    def test_fr_3_malformed_file_raises(self) -> None:
        path = _tuning.tuning_path(self.project)
        path.parent.mkdir(parents=True)
        path.write_text("nope", encoding="utf-8")
        with self.assertRaises(_tuning.TuningError):
            _tuning.load_effective(self.project, self.cfg, REPO_ROOT)

    def test_fr_3_skills_validated_against_repo_root(self) -> None:
        _tuning.write_tuning(self.project, {"agents": {"developer": {"skills": ["tdd-implementation"]}}}, "cli", "x")
        with tempfile.TemporaryDirectory() as empty_repo:
            with self.assertRaises(_tuning.TuningError) as ctx:
                _tuning.load_effective(self.project, self.cfg, Path(empty_repo))
        self.assertIn("tdd-implementation", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
