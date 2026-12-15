#!/usr/bin/env python3
"""U2: `tune.py --project` CLI (per-project tuning).

Covers BR-2 (global files never written), BR-6 (invalid tuning never silently ignored on a
write path), FR-4 (`show --project`), FR-5 (`tune-agent --project`), FR-6
(`set-orchestration --project`), FR-7 (`set-skills`) and FR-8 (`apply --project`,
`reset --project`). Every project is a temp dir and HOME is redirected, so the real
~/.claude is never used; every test asserts the global config, agents, rule and the repo's
`.claude/agents/` are byte-for-byte unchanged afterwards.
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

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402
from _frontmatter import parse_frontmatter  # noqa: E402

CFG = json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
ORCH = CFG["orchestration"]
REPO_SKILLS = sorted(p.name for p in (REPO_ROOT / "skills").iterdir() if (p / "SKILL.md").is_file())
NEEDED_ALL = sorted({s for a in CFG["agents"].values() if a["enabled"] for s in a["skills"]})
NEEDED_WITHOUT_OPERATOR = sorted(
    {s for n, a in CFG["agents"].items() if a["enabled"] and n != "operator" for s in a["skills"]}
)
OPERATOR_ONLY = sorted(set(NEEDED_ALL) - set(NEEDED_WITHOUT_OPERATOR))
DEV = CFG["agents"]["developer"]
UNBOUND_DEV_SKILL = next(s for s in REPO_SKILLS if s not in DEV["skills"])
OTHER_MODEL = "pro" if DEV["model"] != "pro" else "flash"
OTHER_PARALLEL = 2 if ORCH["max_parallel_subagents"] != 2 else 3
SELF_NOTE = H.cc().SELF_INSTALL_NOTE


# Pre-feature commit (on main, last before per-project tuning): the golden "old" baseline.
PRE_TUNING_BASELINE = "34d53f5"


def baseline_scripts(case: unittest.TestCase, dest: Path, names: tuple[str, ...]) -> None:
    """Write `scripts/<name>` from PRE_TUNING_BASELINE into `dest`, or skip the test."""
    if shutil.which("git") is None:
        case.skipTest("git not available")
    probe = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "cat-file", "-e", f"{PRE_TUNING_BASELINE}^{{commit}}"],
        capture_output=True, check=False, env=H.git_env(),
    )
    if probe.returncode != 0:
        case.skipTest(f"baseline commit {PRE_TUNING_BASELINE} not available (shallow clone?)")
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        shown = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", f"{PRE_TUNING_BASELINE}:scripts/{name}"],
            text=True, capture_output=True, check=False, env=H.git_env(),
        )
        if shown.returncode != 0:
            case.skipTest(f"scripts/{name} not readable at {PRE_TUNING_BASELINE}")
        (dest / name).write_text(shown.stdout, encoding="utf-8")


def global_snapshot(root: Path = REPO_ROOT) -> dict[str, bytes]:
    """Bytes of every global file per-project tuning must never write (BR-2)."""
    paths = [root / "config" / "config.json", root / "rules" / "gates.md"]
    paths += sorted((root / "agents").glob("*.md"))
    paths += sorted((root / ".claude" / "agents").glob("*.md"))
    return {str(p.relative_to(root)): p.read_bytes() for p in paths if p.is_file()}


def tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


class _CliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.tuning = self.proj / ".aidlc" / "tuning.json"
        self._global_before = global_snapshot()

    def tearDown(self) -> None:
        try:
            self.assertEqual(global_snapshot(), self._global_before, "BR-2: global files changed")
        finally:
            self._tmp.cleanup()

    def tune(self, *args: str, script: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {**H.git_env(), "HOME": str(self.home)}
        return subprocess.run(
            [sys.executable, str(script or SCRIPTS_DIR / "tune.py"), *args],
            cwd=str(self.tmp), env=env, text=True, capture_output=True, check=False,
        )

    def ok(self, *args: str) -> subprocess.CompletedProcess[str]:
        p = self.tune(*args)
        self.assertEqual(p.returncode, 0, msg=(args, p.stdout, p.stderr))
        return p

    def tune_fail(self, *args: str) -> subprocess.CompletedProcess[str]:
        before = tree(self.proj)
        p = self.tune(*args)
        self.assertEqual(p.returncode, 1, msg=(args, p.stdout, p.stderr))
        self.assertEqual(tree(self.proj), before, f"{args}: project files changed on failure")
        return p

    def data(self) -> dict:
        return json.loads(self.tuning.read_text(encoding="utf-8"))

    def write_raw(self, data: dict | str) -> None:
        self.tuning.parent.mkdir(parents=True, exist_ok=True)
        self.tuning.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def install_project(self) -> Path:
        """Project-aware install that records a manifest (needs a tuning or --skills)."""
        H.install_claude_code(
            repo_root=REPO_ROOT, scope="project", project=self.proj, target_dir=None,
            method="copy", dry_run=False, uninstall=False, force=True, components=None,
            skills=list(REPO_SKILLS),
        )
        base = self.proj / ".claude"
        self.assertTrue((base / H.cc().MANIFEST_FILE).is_file())
        return base


class TestTuneAgentProject(_CliCase):
    def test_fr_5_tune_agent_project_stores_only_changed_field(self) -> None:
        # Covers: FR-5, BR-2, BR-3
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        data = self.data()
        self.assertEqual(data["agents"], {"developer": {"model": OTHER_MODEL}})
        self.assertNotIn("orchestration", data)
        self.assertNotIn("skills", data)
        self.assertEqual(data["set_by"], "cli")
        self.assertEqual(len(data["history"]), 1)
        self.assertEqual(data["history"][0]["change"], f"tune-agent developer --model {OTHER_MODEL}")
        # No project install yet: tell the user how to install.
        self.assertIn(f"{SCRIPTS_DIR / 'install.py'} claude-code --project {self.proj}", p.stdout)

    def test_fr_5_value_equal_to_global_is_dropped(self) -> None:
        # Covers: FR-5, BR-3
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.ok("tune-agent", "architect", "--project", str(self.proj), "--max-subagents", "1")
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", DEV["model"])
        data = self.data()
        self.assertEqual(data["agents"], {"architect": {"max_subagents": 1}})
        self.assertEqual(len(data["history"]), 3)

    def test_fr_5_list_fields_stored_whole_and_dropped_when_back_to_global(self) -> None:
        # Covers: FR-5, BR-3 (D-2: a set list replaces the global list)
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--add-skill", UNBOUND_DEV_SKILL,
                "--remove-tool", "search_web")
        override = self.data()["agents"]["developer"]
        self.assertEqual(override["skills"], [*DEV["skills"], UNBOUND_DEV_SKILL])
        self.assertEqual(override["tools"], [t for t in DEV["tools"] if t != "search_web"])
        self.assertEqual(set(override), {"skills", "tools"})

        self.ok("tune-agent", "developer", "--project", str(self.proj), "--remove-skill", UNBOUND_DEV_SKILL,
                "--add-tool", "search_web")
        # tools differ in order from global (re-added at the end), so tools stay overridden.
        override = self.data().get("agents", {}).get("developer", {})
        self.assertNotIn("skills", override)

    def test_fr_5_enable_spawn_and_instruction_flags(self) -> None:
        # Covers: FR-5
        proj = str(self.proj)
        self.ok("tune-agent", "operator", "--project", proj, "--disable")
        self.ok("tune-agent", "developer", "--project", proj, "--can-spawn", "false", "--max-subagents", "1",
                "--instruction", "Prefer small commits.")
        agents = self.data()["agents"]
        self.assertEqual(agents["operator"], {"enabled": False})
        self.assertEqual(agents["developer"]["can_spawn_subagents"], False)
        self.assertEqual(agents["developer"]["max_subagents"], 1)
        self.assertEqual(agents["developer"]["custom_instructions"],
                         [*DEV.get("custom_instructions", []), "Prefer small commits."])

        self.ok("tune-agent", "developer", "--project", proj, "--clear-instructions")
        self.ok("tune-agent", "operator", "--project", proj, "--enable")
        agents = self.data()["agents"]
        self.assertNotIn("operator", agents)
        if not DEV.get("custom_instructions"):
            self.assertNotIn("custom_instructions", agents["developer"])

    def test_fr_5_reset_drops_only_that_agents_overrides(self) -> None:
        # Covers: FR-5
        proj = str(self.proj)
        self.ok("tune-agent", "developer", "--project", proj, "--model", OTHER_MODEL)
        self.ok("tune-agent", "architect", "--project", proj, "--max-subagents", "1")
        self.ok("set-orchestration", "--project", proj, "--max-parallel", str(OTHER_PARALLEL))
        self.ok("tune-agent", "developer", "--project", proj, "--reset")
        data = self.data()
        self.assertEqual(data["agents"], {"architect": {"max_subagents": 1}})
        self.assertEqual(data["orchestration"], {"max_parallel_subagents": OTHER_PARALLEL})
        self.assertEqual(data["history"][-1]["change"], "tune-agent developer --reset")

    def test_fr_5_reset_rejected_without_project_or_with_other_flags(self) -> None:
        # Covers: FR-5
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        p = self.tune_fail("tune-agent", "developer", "--project", str(self.proj), "--reset", "--model", "pro")
        self.assertIn("--reset", p.stderr)
        p = self.tune_fail("tune-agent", "developer", "--reset")
        self.assertIn("--project", p.stderr)

    def test_fr_5_global_only_agent_flags_rejected_with_project(self) -> None:
        # Covers: FR-5, BR-2
        for flags in (["--description", "x"], ["--exec-policy", "sandbox"], ["--main-agent", "true"],
                      ["--subagent", "false"]):
            p = self.tune_fail("tune-agent", "developer", "--project", str(self.proj), *flags)
            self.assertIn(flags[0], p.stderr)
            self.assertIn("global", p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_5_invalid_values_and_unknown_agent_rejected(self) -> None:
        # Covers: FR-5, BR-6
        proj = str(self.proj)
        cases = [
            (["developer", "--max-subagents", "13"], "--max-subagents must be between 0 and 12"),
            (["developer", "--add-skill", "no-such-skill"], "skill 'no-such-skill' not found"),
            (["developer", "--add-tool", "no_such_tool"], "invalid Antigravity tool 'no_such_tool'"),
            (["ghost", "--model", "pro"], "unknown agent 'ghost'"),
        ]
        for args, message in cases:
            p = self.tune_fail("tune-agent", *args[:1], "--project", proj, *args[1:])
            self.assertIn(message, p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_5_locked_agent_changes_rejected_listing_errors(self) -> None:
        # Covers: FR-5, BR-4, BR-6
        proj = str(self.proj)
        p = self.tune_fail("tune-agent", "verifier", "--project", proj, "--disable")
        self.assertIn("agents.verifier.enabled", p.stderr)
        p = self.tune_fail("tune-agent", "researcher", "--project", proj, "--add-tool", "edit_file",
                      "--add-tool", "write_file")
        self.assertIn("agents.researcher: read-only role cannot have edit_file, write_file", p.stderr)
        # Verifier F-8: the lock applies everywhere, so the message makes no "global-only" claim.
        self.assertIn("never get write- or spawn-class tools, globally or per project", p.stderr)
        self.assertNotIn("global-only", p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_5_no_change_writes_nothing(self) -> None:
        # Covers: FR-5, BR-3
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", DEV["model"])
        self.assertIn("No change", p.stdout)
        self.assertFalse(self.tuning.exists())

    def test_br_6_malformed_tuning_fails_every_write_path(self) -> None:
        # Covers: BR-6
        self.write_raw("{not json")
        proj = str(self.proj)
        for args in (
            ["tune-agent", "developer", "--project", proj, "--model", "pro"],
            ["tune-agent", "developer", "--project", proj, "--reset"],
            ["set-orchestration", "--project", proj, "--max-parallel", "2"],
            ["set-skills", "--project", proj, "--all"],
            ["show", "--project", proj],
        ):
            p = self.tune_fail(*args)
            self.assertIn("not valid JSON", p.stderr)

    def test_br_6_invalid_metadata_or_unknown_keys_are_not_silently_dropped(self) -> None:
        # Covers: BR-6
        for raw in ({"version": 1, "extra": True}, {"version": 2}):
            self.write_raw(raw)
            p = self.tune_fail("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
            self.assertIn("nothing written", p.stderr)

    def test_fr_5_history_omits_project_and_repo_root_paths(self) -> None:
        # Covers: FR-5, FR-1
        self.ok("--repo-root", str(REPO_ROOT), "tune-agent", "developer", f"--proj={self.proj}",
                "--model", OTHER_MODEL)
        self.ok("tune-agent", "architect", "--proj", str(self.proj), "--max-subagents", "1")
        changes = [h["change"] for h in self.data()["history"]]
        self.assertEqual(changes, [f"tune-agent developer --model {OTHER_MODEL}",
                                   "tune-agent architect --max-subagents 1"])

    def test_br_6_malformed_agent_entry_fails_without_crashing(self) -> None:
        # Covers: BR-6
        self.write_raw({"version": 1, "agents": {"developer": {"skills": "tdd-implementation"}}})
        p = self.tune_fail("tune-agent", "developer", "--project", str(self.proj), "--add-skill", "code-review")
        self.assertIn("agents.developer.skills", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        # --reset repairs it.
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--reset")
        self.assertNotIn("agents", self.data())


class TestSetOrchestrationProject(_CliCase):
    def test_fr_6_set_orchestration_project_stores_override(self) -> None:
        # Covers: FR-6, BR-2
        self.ok("set-orchestration", "--project", str(self.proj), "--max-parallel", str(OTHER_PARALLEL),
                "--protocol", ORCH["protocol"])
        data = self.data()
        self.assertEqual(data["orchestration"], {"max_parallel_subagents": OTHER_PARALLEL})
        self.assertNotIn("agents", data)
        self.assertEqual(data["history"][0]["change"],
                         f"set-orchestration --max-parallel {OTHER_PARALLEL} --protocol {ORCH['protocol']}")

    def test_fr_6_all_allowed_flags_map_to_tuning_keys(self) -> None:
        # Covers: FR-6
        self.ok("set-orchestration", "--project", str(self.proj),
                "--protocol", "swarm" if ORCH["protocol"] != "swarm" else "workflow",
                "--dynamic-subagents", str(not ORCH["allow_dynamic_subagents"]).lower(),
                "--max-depth", "1", "--max-parallel", "1", "--default-model", "flash",
                "--max-review-rounds", "1", "--workspace-isolation",
                "branch" if ORCH["workspace_isolation_for_parallel_authors"] != "branch" else "share",
                "--context-threshold-pct", "21", "--max-steps-handoff", "6",
                "--fresh-per-unit", str(not ORCH.get("fresh_subagent_per_unit", True)).lower())
        self.assertEqual(set(self.data()["orchestration"]), {
            "protocol", "allow_dynamic_subagents", "max_nesting_depth", "max_parallel_subagents",
            "default_dynamic_subagent_model", "max_review_rounds",
            "workspace_isolation_for_parallel_authors", "context_rotation_threshold_pct",
            "max_steps_before_handoff", "fresh_subagent_per_unit",
        })

    def test_fr_6_locked_flags_rejected_as_global_only(self) -> None:
        # Covers: FR-6, BR-4, BR-2
        proj = str(self.proj)
        for flag in ("--require-verifier", "--require-security", "--fast-track-self-author"):
            p = self.tune_fail("set-orchestration", "--project", proj, flag, "false", "--max-parallel", "2")
            self.assertIn(flag, p.stderr)
            self.assertIn("global-only", p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_6_ranges_match_global(self) -> None:
        # Covers: FR-6
        proj = str(self.proj)
        for flag, value, message in (
            ("--max-parallel", "13", "--max-parallel must be between 1 and 12."),
            ("--max-depth", "0", "--max-depth must be between 1 and 5."),
            ("--max-review-rounds", "11", "--max-review-rounds must be between 1 and 10."),
            ("--context-threshold-pct", "91", "--context-threshold-pct must be between 20 and 90."),
            ("--max-steps-handoff", "4", "--max-steps-handoff must be between 5 and 100."),
        ):
            p = self.tune_fail("set-orchestration", "--project", proj, flag, value)
            self.assertIn(message, p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_6_value_equal_to_global_is_dropped(self) -> None:
        # Covers: FR-6, BR-3
        proj = str(self.proj)
        self.ok("set-orchestration", "--project", proj, "--max-parallel", str(OTHER_PARALLEL))
        self.ok("tune-agent", "developer", "--project", proj, "--model", OTHER_MODEL)
        self.ok("set-orchestration", "--project", proj, "--max-parallel", str(ORCH["max_parallel_subagents"]))
        self.assertNotIn("orchestration", self.data())


class TestSetSkills(_CliCase):
    def test_fr_7_set_skills_stores_allow_list_and_all_clears_it(self) -> None:
        # Covers: FR-7, BR-5
        proj = str(self.proj)
        chosen = [*reversed(NEEDED_ALL), NEEDED_ALL[0]]
        self.ok("set-skills", "--project", proj, "--skills", ",".join(chosen))
        self.assertEqual(self.data()["skills"], NEEDED_ALL)
        self.ok("set-skills", "--project", proj, "--all")
        self.assertNotIn("skills", self.data())

    def test_fr_7_missing_bound_skill_names_agent_and_skill(self) -> None:
        # Covers: FR-7, BR-5
        proj = str(self.proj)
        p = self.tune_fail("set-skills", "--project", proj, "--skills", ",".join(NEEDED_WITHOUT_OPERATOR))
        self.assertIn("operator", p.stderr)
        for skill in OPERATOR_ONLY:
            self.assertIn(skill, p.stderr)
        # Disable the agent first, then the narrower allow-list is valid...
        self.ok("tune-agent", "operator", "--project", proj, "--disable")
        self.ok("set-skills", "--project", proj, "--skills", ",".join(NEEDED_WITHOUT_OPERATOR))
        # ...and re-enabling it (or resetting it) is refused while the allow-list lacks its skills.
        self.tune_fail("tune-agent", "operator", "--project", proj, "--enable")
        self.tune_fail("tune-agent", "operator", "--project", proj, "--reset")

    def test_fr_7_unknown_or_empty_skills_rejected(self) -> None:
        # Covers: FR-7
        proj = str(self.proj)
        p = self.tune_fail("set-skills", "--project", proj, "--skills", ",".join([*NEEDED_ALL, "nope"]))
        self.assertIn("nope", p.stderr)
        p = self.tune_fail("set-skills", "--project", proj, "--skills", " , ")
        self.assertIn("at least one skill", p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_7_requires_project_and_one_selector(self) -> None:
        # Covers: FR-7
        for args in (["set-skills", "--all"], ["set-skills", "--project", str(self.proj)],
                     ["set-skills", "--project", str(self.proj), "--all", "--skills", "workflow"]):
            p = self.tune(*args)
            self.assertNotEqual(p.returncode, 0, msg=args)
        self.assertFalse(self.tuning.exists())


class TestShowProject(_CliCase):
    def test_fr_4_untuned_show_equals_global_plus_none_line(self) -> None:
        # Covers: FR-4, BR-1
        plain = self.ok("show").stdout
        project = self.ok("show", "--project", str(self.proj)).stdout
        self.assertEqual(project, plain + f"Project tuning: none ({self.tuning})\n")

    def test_fr_4_tuned_show_marks_overridden_fields(self) -> None:
        # Covers: FR-4, BR-3
        proj = str(self.proj)
        self.ok("tune-agent", "operator", "--project", proj, "--disable")
        self.ok("tune-agent", "developer", "--project", proj, "--model", OTHER_MODEL,
                "--add-skill", UNBOUND_DEV_SKILL)
        self.ok("set-orchestration", "--project", proj, "--max-parallel", str(OTHER_PARALLEL))
        self.ok("set-skills", "--project", proj, "--skills", ",".join(REPO_SKILLS))
        out = self.ok("show", "--project", proj).stdout
        header = out.splitlines()[0]
        self.assertIn(str(REPO_ROOT / "config" / "config.json"), header)
        self.assertIn(str(self.tuning), header)
        self.assertIn(f"max_parallel={OTHER_PARALLEL}*", out)
        self.assertIn(f"max_depth={ORCH['max_nesting_depth']},", out)
        self.assertIn("- operator [OFF*]", out)
        dev_line = next(line for line in out.splitlines() if line.startswith("- developer "))
        self.assertIn(f"model={OTHER_MODEL}*", dev_line)
        self.assertIn(f"skills*: {', '.join([*DEV['skills'], UNBOUND_DEV_SKILL])}", out)
        arch_line = next(line for line in out.splitlines() if line.startswith("- architect "))
        self.assertNotIn("*", arch_line)
        self.assertIn(f"Skill allow-list* : {', '.join(REPO_SKILLS)}", out)
        self.assertIn("Project tuning: 2 agent override(s) (developer, operator off)", out)

    def test_fr_4_show_invalid_tuning_prints_errors_and_exits_1(self) -> None:
        # Covers: FR-4, BR-6
        self.write_raw({"version": 1, "agents": {"verifier": {"enabled": False}, "ghost": {}},
                        "orchestration": {"require_verifier_for_code_changes": False}})
        p = self.tune_fail("show", "--project", str(self.proj))
        errors = [line for line in p.stderr.splitlines() if line.strip().startswith("- ")]
        self.assertGreaterEqual(len(errors), 3, p.stderr)
        self.assertIn("agents.verifier.enabled", p.stderr)
        self.assertIn("unknown agent 'ghost'", p.stderr)
        self.assertIn("orchestration.require_verifier_for_code_changes", p.stderr)


class TestApplyAndResetProject(_CliCase):
    def test_fr_8_apply_project_without_manifest_reports_and_writes_nothing(self) -> None:
        # Covers: FR-8
        for flags in ([], ["--check"], ["--dry-run"]):
            p = self.ok("apply", "--project", str(self.proj), *flags)
            self.assertIn("no AI-DLC project install manifest", p.stdout)
        self.assertEqual(tree(self.proj), {})

    def test_fr_8_apply_project_check_dry_run_and_sync(self) -> None:
        # Covers: FR-8, BR-2
        base = self.install_project()
        proj = str(self.proj)
        p = self.ok("apply", "--project", proj, "--check")
        self.assertIn("in sync", p.stdout)

        self.write_raw({"version": 1, "agents": {"developer": {"model": "flash"}}})
        snapshot = tree(base)
        p = self.tune_fail("apply", "--project", proj, "--check")
        self.assertIn(".claude/agents/developer.md", p.stderr)
        p = self.ok("apply", "--project", proj, "--dry-run")
        self.assertIn("Would update", p.stdout)
        self.assertIn(".claude/agents/developer.md", p.stdout)
        self.assertEqual(tree(base), snapshot)

        p = self.ok("apply", "--project", proj)
        self.assertIn(".claude/agents/developer.md", p.stdout)
        fm, _ = parse_frontmatter((base / "agents" / "developer.md").read_text(encoding="utf-8"))
        self.assertEqual(fm.get("model"), "haiku")
        self.ok("apply", "--project", proj, "--check")

    def test_fr_8_apply_project_invalid_tuning_exits_1(self) -> None:
        # Covers: FR-8, BR-6
        self.install_project()
        self.write_raw({"version": 1, "agents": {"verifier": {"enabled": False}}})
        p = self.tune_fail("apply", "--project", str(self.proj), "--check")
        self.assertIn("verifier", p.stderr)

    def test_fr_8_project_write_resyncs_existing_install(self) -> None:
        # Covers: FR-8, FR-5
        base = self.install_project()
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", "flash")
        fm, _ = parse_frontmatter((base / "agents" / "developer.md").read_text(encoding="utf-8"))
        self.assertEqual(fm.get("model"), "haiku")
        self.assertIn(".claude/agents/developer.md", p.stdout)
        self.assertNotIn("install.py claude-code", p.stdout)
        self.ok("apply", "--project", str(self.proj), "--check")

    def test_fr_8_reset_project_requires_yes_and_deletes_tuning(self) -> None:
        # Covers: FR-8
        proj = str(self.proj)
        self.ok("tune-agent", "developer", "--project", proj, "--model", OTHER_MODEL)
        p = self.tune_fail("reset", "--project", proj)
        self.assertIn("--yes", p.stderr)
        self.assertTrue(self.tuning.is_file())
        self.ok("reset", "--project", proj, "--yes")
        self.assertFalse(self.tuning.exists())
        p = self.ok("reset", "--project", proj, "--yes")
        self.assertIn("nothing to reset", p.stdout)

    def test_fr_8_reset_project_resyncs_existing_install(self) -> None:
        # Covers: FR-8
        base = self.install_project()
        untuned = (base / "agents" / "developer.md").read_bytes()
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", "flash")
        self.assertNotEqual((base / "agents" / "developer.md").read_bytes(), untuned)
        self.ok("reset", "--project", str(self.proj), "--yes")
        self.assertEqual((base / "agents" / "developer.md").read_bytes(), untuned)

    def test_fr_8_apply_project_rejects_config_option(self) -> None:
        # Covers: FR-8, BR-2
        p = self.tune_fail("apply", "--project", str(self.proj), "--config", str(REPO_ROOT / "config" / "config.json"))
        self.assertIn("--config", p.stderr)


UNTRACKED = "are not tracked by an install manifest; re-run `python3 "
NO_INSTALL = "No AI-DLC project install recorded"
UNLISTED_SKILL = next((s for s in REPO_SKILLS if s not in NEEDED_ALL), None)


class TestHardening(_CliCase):
    """Post-review hardening: M1 untracked installs, M2 validate-before-no-change, M3/L1/L2 sync failures."""

    def plain_install(self) -> Path:
        """Untuned project install: BR-1 records no manifest."""
        H.install_claude_code(
            repo_root=REPO_ROOT, scope="project", project=self.proj, target_dir=None,
            method="copy", dry_run=False, uninstall=False, force=True, components=None,
        )
        base = self.proj / ".claude"
        self.assertTrue((base / "agents" / "developer.md").is_file())
        self.assertFalse((base / H.cc().MANIFEST_FILE).exists())
        return base

    def untracked_message(self) -> str:
        return (
            f"AI-DLC files in {self.proj / '.claude'} are not tracked by an install manifest; re-run "
            f"`python3 {REPO_ROOT / 'scripts' / 'install.py'} claude-code --project {self.proj}` "
            "to apply the project tuning."
        )

    def test_fr_8_write_after_untracked_install_says_reinstall(self) -> None:
        # Covers: FR-8, FR-5, BR-1 (M1)
        self.plain_install()
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.assertIn(self.untracked_message(), p.stdout)
        self.assertNotIn(NO_INSTALL, p.stdout)
        p = self.ok("set-orchestration", "--project", str(self.proj), "--max-parallel", str(OTHER_PARALLEL))
        self.assertIn(self.untracked_message(), p.stdout)

    def test_fr_8_apply_check_fails_for_tuned_untracked_install(self) -> None:
        # Covers: FR-8, BR-1 (M1)
        proj = str(self.proj)
        base = self.plain_install()
        p = self.ok("apply", "--project", proj, "--check")  # untuned: consistent, exit 0
        self.assertNotIn(UNTRACKED, p.stdout + p.stderr)
        self.ok("tune-agent", "developer", "--project", proj, "--model", OTHER_MODEL)
        snapshot = tree(base)
        p = self.tune_fail("apply", "--project", proj, "--check")
        self.assertIn(self.untracked_message(), p.stderr)
        for flags in ([], ["--dry-run"]):
            p = self.ok("apply", "--project", proj, *flags)
            self.assertIn(self.untracked_message(), p.stdout)
        self.assertEqual(tree(base), snapshot)
        self.ok("reset", "--project", proj, "--yes")
        self.ok("apply", "--project", proj, "--check")

    def test_fr_8_projects_without_aidlc_files_keep_install_hint(self) -> None:
        # Covers: FR-8 (M1: only AI-DLC agent names count)
        agents = self.proj / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "my-own-agent.md").write_text("x", encoding="utf-8")
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.assertIn(NO_INSTALL, p.stdout)
        self.assertNotIn(UNTRACKED, p.stdout)
        p = self.ok("apply", "--project", str(self.proj), "--check")
        self.assertIn("no AI-DLC project install manifest", p.stdout)

    def test_fr_8_symlinked_claude_or_agents_dir_is_not_followed(self) -> None:
        # Covers: FR-8, BR-2 (M1: detection never follows symlinks out of the project)
        outside = self.tmp / "outside"
        (outside / "agents").mkdir(parents=True)
        (outside / "agents" / "developer.md").write_text("x", encoding="utf-8")
        link = self.proj / ".claude"
        link.symlink_to(outside, target_is_directory=True)
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.assertNotIn(UNTRACKED, p.stdout)
        link.unlink()
        link.mkdir()
        (link / "agents").symlink_to(outside / "agents", target_is_directory=True)
        p = self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", DEV["model"])
        self.assertNotIn(UNTRACKED, p.stdout)
        self.assertEqual((outside / "agents" / "developer.md").read_text(encoding="utf-8"), "x")

    def test_br_6_no_change_still_validates_existing_tuning(self) -> None:
        # Covers: BR-6, FR-5, FR-7 (M2)
        proj = str(self.proj)
        self.write_raw({"version": 1, "agents": {"verifier": {"enabled": False}}})
        for args in (
            ["tune-agent", "developer", "--project", proj, "--model", DEV["model"]],
            ["set-orchestration", "--project", proj, "--max-parallel", str(ORCH["max_parallel_subagents"])],
            ["set-skills", "--project", proj, "--all"],
        ):
            p = self.tune_fail(*args)
            self.assertIn("verifier", p.stderr)
            self.assertNotIn("No change", p.stdout)

    def test_br_5_add_skill_outside_allow_list_rejected(self) -> None:
        # Covers: BR-5, FR-5 (M3)
        if UNLISTED_SKILL is None:
            self.skipTest("every repo skill is bound to an enabled agent")
        proj = str(self.proj)
        self.ok("set-skills", "--project", proj, "--skills", ",".join(NEEDED_ALL))
        p = self.tune_fail("tune-agent", "developer", "--project", proj, "--add-skill", UNLISTED_SKILL)
        self.assertIn("developer", p.stderr)
        self.assertIn(UNLISTED_SKILL, p.stderr)
        self.assertIn("nothing written", p.stderr)

    def break_manifest(self) -> None:
        base = self.install_project()
        (base / H.cc().MANIFEST_FILE).write_text("{not json", encoding="utf-8")

    def test_fr_8_sync_failure_after_write_keeps_tuning_and_exits_1(self) -> None:
        # Covers: FR-8, FR-5 (M3)
        self.break_manifest()
        p = self.tune("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.assertEqual(p.returncode, 1, msg=(p.stdout, p.stderr))
        self.assertIn("Error: tuning saved, but syncing the project install failed:", p.stderr)
        self.assertIn("not valid JSON", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(self.data()["agents"]["developer"]["model"], OTHER_MODEL)

    def test_fr_8_reset_sync_failure_says_tuning_removed(self) -> None:
        # Covers: FR-8 (L1)
        self.ok("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.break_manifest()
        p = self.tune("reset", "--project", str(self.proj), "--yes")
        self.assertEqual(p.returncode, 1, msg=(p.stdout, p.stderr))
        self.assertIn("Error: tuning removed, but syncing the project install failed:", p.stderr)
        self.assertNotIn("tuning saved", p.stderr)
        self.assertFalse(self.tuning.exists())

    def test_fr_8_sync_os_error_reported_without_traceback(self) -> None:
        # Covers: FR-8 (L2)
        import contextlib
        import io
        from unittest import mock

        import tune

        self.install_project()
        err = io.StringIO()
        with mock.patch.object(H.adapter(), "sync_project", side_effect=PermissionError("denied")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = tune._sync_after_write(REPO_ROOT, self.proj)
        self.assertEqual(code, 1)
        self.assertIn("Error: tuning saved, but syncing the project install failed: denied", err.getvalue())


class TestUncheckablePaths(_CliCase):
    """MEDIUM-1: an untraversable `.claude` / `.aidlc` is an error, never "absent"."""

    def deny_lstat_under(self, blocked: Path):
        """Patch os.lstat to raise PermissionError for paths inside `blocked` only."""
        from unittest import mock

        real = os.lstat

        def fake(path, *args, **kwargs):
            if Path(path).parent == blocked or blocked in Path(path).parents:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *args, **kwargs)

        return mock.patch("os.lstat", side_effect=fake)

    def lock(self, directory: Path) -> None:
        """chmod 000 `directory` (restored on cleanup); skip when permissions are not enforced."""
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        directory.chmod(0)
        self.locked.append(directory)

    def setUp(self) -> None:
        super().setUp()
        self.locked: list[Path] = []

    def tearDown(self) -> None:
        for directory in self.locked:  # before the temp dir is removed
            directory.chmod(0o755)
        super().tearDown()

    def call(self, func, *args, **kwargs) -> tuple[int, str, str]:
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = func(*args, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def test_fr_8_sync_after_write_uncheckable_manifest_is_an_error(self) -> None:
        # Covers: FR-8, BR-6 (MEDIUM-1, mocked lstat)
        import tune

        (self.proj / ".claude").mkdir()
        with self.deny_lstat_under(self.proj / ".claude"):
            code, out, err = self.call(tune._sync_after_write, REPO_ROOT, self.proj)
        self.assertEqual(code, 1, msg=(out, err))
        self.assertIn("Error: tuning saved, but syncing the project install failed:", err)
        self.assertIn("could not be checked", err)
        self.assertNotIn(NO_INSTALL, out)
        self.assertNotIn(UNTRACKED, out)

    def test_fr_8_reset_project_uncheckable_tuning_is_an_error(self) -> None:
        # Covers: FR-8, BR-6 (MEDIUM-1, mocked lstat)
        import argparse

        import tune

        self.write_raw({"version": 1, "agents": {"developer": {"model": OTHER_MODEL}}})
        args = argparse.Namespace(yes=True, project=str(self.proj))
        with self.deny_lstat_under(self.proj / ".aidlc"):
            code, out, err = self.call(tune._reset_project, REPO_ROOT, args)
        self.assertEqual(code, 1, msg=(out, err))
        self.assertIn("could not be checked", err)
        self.assertNotIn("nothing to reset", out)
        self.assertTrue(self.tuning.is_file())

    def test_fr_8_untraversable_claude_dir_write_exits_1_without_traceback(self) -> None:
        # Covers: FR-8, FR-5, BR-6 (MEDIUM-1, real chmod 000)
        claude = self.proj / ".claude"
        claude.mkdir()
        self.lock(claude)
        p = self.tune("tune-agent", "developer", "--project", str(self.proj), "--model", OTHER_MODEL)
        self.assertEqual(p.returncode, 1, msg=(p.stdout, p.stderr))
        self.assertIn("Error: tuning saved, but syncing the project install failed:", p.stderr)
        self.assertIn("could not be checked", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertNotIn(NO_INSTALL, p.stdout)
        self.assertEqual(self.data()["agents"]["developer"]["model"], OTHER_MODEL)

    def test_fr_8_untraversable_aidlc_dir_reset_exits_1_without_traceback(self) -> None:
        # Covers: FR-8, BR-6 (MEDIUM-1, real chmod 000)
        self.write_raw({"version": 1, "agents": {"developer": {"model": OTHER_MODEL}}})
        self.lock(self.proj / ".aidlc")
        p = self.tune("reset", "--project", str(self.proj), "--yes")
        self.assertEqual(p.returncode, 1, msg=(p.stdout, p.stderr))
        self.assertIn("could not be checked", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertNotIn("nothing to reset", p.stdout)
        (self.proj / ".aidlc").chmod(0o755)
        self.assertTrue(self.tuning.is_file())


    def test_fr_8_reset_project_undeletable_tuning_exits_1_without_traceback(self) -> None:
        # Covers: FR-8 (MEDIUM-1 follow-up: unlink failure is an error message, not a traceback)
        self.write_raw({"version": 1, "agents": {"developer": {"model": OTHER_MODEL}}})
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        aidlc = self.proj / ".aidlc"
        aidlc.chmod(0o555)
        self.locked.append(aidlc)
        p = self.tune("reset", "--project", str(self.proj), "--yes")
        self.assertEqual(p.returncode, 1, msg=(p.stdout, p.stderr))
        self.assertIn(f"Error: could not delete {self.tuning}", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertTrue(self.tuning.is_file())

class TestGlobalOnlyAndUnchanged(_CliCase):
    def test_br_2_set_mode_and_create_agent_reject_project(self) -> None:
        # Covers: BR-2
        p = self.tune_fail("set-mode", "strict", "--project", str(self.proj))
        self.assertIn("state.py volume", p.stderr)
        p = self.tune_fail("create-agent", "helper-x", "--description", "x", "--project", str(self.proj))
        self.assertIn("global", p.stderr)

    def test_br_2_missing_project_dir_is_rejected(self) -> None:
        # Covers: BR-2
        missing = self.tmp / "missing"
        p = self.tune("tune-agent", "developer", "--project", str(missing), "--model", "pro")
        self.assertEqual(p.returncode, 1)
        self.assertFalse(missing.exists())

    def test_br_2_global_show_and_apply_match_baseline(self) -> None:
        # Covers: BR-2, BR-1 — global commands are byte-identical to the pre-change CLI
        # (PRE_TUNING_BASELINE tune.py with the baseline modules it imports).
        old = self.tmp / "old" / "scripts"
        baseline_scripts(self, old, ("tune.py", "_volume.py", "_frontmatter.py", "install.py"))
        # ADR-007: the baseline CLI reads a PHASE1-format copy; its paths are rebased onto REPO_ROOT.
        legacy_repo = H.phase1_repo_copy(self.tmp / "legacy-repo", REPO_ROOT)
        for args in (["show"], ["apply", "--dry-run"], ["apply", "--check"]):
            p_old = self.tune("--repo-root", str(legacy_repo), *args, script=old / "tune.py")
            p_new = self.tune(*args)
            self.assertEqual((p_new.returncode, p_new.stdout, p_new.stderr),
                             H.rebase_paths((p_old.returncode, p_old.stdout, p_old.stderr), legacy_repo, REPO_ROOT),
                             msg=args)


class TestReadOnlySpawnLockGlobal(_CliCase):
    """D16: read-only roles never get spawn-class tools in the global config either."""

    def _copy(self) -> Path:
        copy = self.tmp / "aidlc-home"
        shutil.copytree(REPO_ROOT, copy, ignore=shutil.ignore_patterns(
            ".git", ".aidlc", "worktrees", "__pycache__", "*.pyc"))
        return copy

    def test_d16_global_tune_agent_rejects_spawn_tool_for_read_only_role(self) -> None:
        copy = self._copy()
        before = global_snapshot(copy)
        for agent in ("researcher", "verifier", "security"):
            with self.subTest(agent=agent):
                p = self.tune("tune-agent", agent, "--add-tool", "invoke_subagent",
                              script=copy / "scripts" / "tune.py")
                self.assertEqual(p.returncode, 1, msg=(p.stdout, p.stderr))
                self.assertIn(f"agents.{agent}: read-only role cannot have invoke_subagent", p.stderr)
                self.assertEqual(global_snapshot(copy), before)

    def test_d16_validate_reports_spawn_tool_in_global_config(self) -> None:
        copy = self._copy()
        cfg_path = copy / "config" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["agents"]["security"]["tools"].append("invoke_subagent")
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        p = subprocess.run([sys.executable, str(copy / "scripts" / "validate.py")], cwd=str(self.tmp),
                           env={**H.git_env(), "HOME": str(self.home)}, text=True, capture_output=True,
                           check=False)
        self.assertEqual(p.returncode, 1, msg=p.stdout)
        self.assertIn("agents.security: read-only role cannot have invoke_subagent", p.stdout + p.stderr)


class TestSelfInstallProject(_CliCase):
    def test_br_2_tuning_the_aidlc_home_prints_note_and_keeps_globals(self) -> None:
        # Covers: BR-2 (design Addendum: project tuning is not applied to the AI-DLC home)
        copy = self.tmp / "aidlc-home"
        shutil.copytree(REPO_ROOT, copy, ignore=shutil.ignore_patterns(
            ".git", ".aidlc", "worktrees", "__pycache__", "*.pyc"))
        before = global_snapshot(copy)
        p = self.tune("tune-agent", "developer", "--project", str(copy), "--model", OTHER_MODEL,
                      script=copy / "scripts" / "tune.py")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn(SELF_NOTE, p.stdout)
        self.assertNotIn("install.py claude-code", p.stdout)
        self.assertTrue((copy / ".aidlc" / "tuning.json").is_file())
        self.assertEqual(global_snapshot(copy), before)
        p = self.tune("apply", "--project", str(copy), "--check", script=copy / "scripts" / "tune.py")
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertIn(SELF_NOTE, p.stdout)
        self.assertEqual(global_snapshot(copy), before)


if __name__ == "__main__":
    unittest.main()
