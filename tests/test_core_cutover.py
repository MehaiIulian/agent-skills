"""U6 core cut-over: install, tune and validate dispatch through the harness adapters.

Every CLI run works on a temp copy of the repo with a temp HOME and a temp project; the real
repository, ~/.claude and ~/.gemini are never written.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import _install_helpers as H  # noqa: E402
import install  # noqa: E402

AG_OVERLAY = Path("harnesses/antigravity/overlay.json")
AG_HOOKS = Path("harnesses/antigravity/hooks.json")
AG_MANIFEST = Path("harnesses/antigravity/plugin.json")


def _tree(path: Path) -> dict[str, bytes]:
    if not path.exists():
        return {}
    return {
        p.relative_to(path).as_posix(): (p.read_bytes() if p.is_file() and not p.is_symlink() else b"<dir>")
        for p in sorted(path.rglob("*"))
    }


class _RepoCopyCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.repo = tmp / "repo"
        shutil.copytree(ROOT, self.repo, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc", "worktrees"))
        self.home = tmp / "home"
        self.home.mkdir()
        self.project = tmp / "project"
        self.project.mkdir()

    def run_cli(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
        env["HOME"] = str(self.home)
        return subprocess.run([sys.executable, str(self.repo / "scripts" / script), *args],
                              capture_output=True, text=True, env=env, check=False)

    def tune(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run_cli("tune.py", "--repo-root", str(self.repo), *args)

    def ag_install(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return self.run_cli("install.py", "antigravity", "--scope", "project", "--project", str(self.project), *extra)

    def overlay_runtime(self) -> dict:
        return json.loads((self.repo / AG_OVERLAY).read_text(encoding="utf-8"))["agent_runtime"]["agents"]


class CreateAgentRuntimeOverlayTests(_RepoCopyCase):
    """N-BR7: every configured agent has an Antigravity `agent_runtime` entry."""

    def create(self, name: str = "perf-auditor", *extra: str) -> subprocess.CompletedProcess[str]:
        return self.tune("create-agent", name, "--description", "Profiles hot paths.", "--phase",
                         "construction", *extra)

    def test_create_agent_writes_runtime_entry_and_validates(self) -> None:
        proc = self.create("perf-auditor", "--exec-policy", "sandbox")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.overlay_runtime()["perf-auditor"],
                         {"commandExecutionPolicy": "sandbox", "inheritMcp": True, "inheritCustomizations": True})
        spec = json.loads((self.repo / "config/config.json").read_text(encoding="utf-8"))["agents"]["perf-auditor"]
        self.assertFalse(set(RUNTIME_KEYS) & set(spec), "D4: create-agent writes runtime fields to the overlay only")
        defaults = (self.repo / "harnesses/antigravity/overlay.defaults.json").read_text(encoding="utf-8")
        self.assertNotIn("perf-auditor", defaults)
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

    def test_create_agent_refuses_when_overlay_is_invalid_and_writes_nothing(self) -> None:
        overlay = self.repo / AG_OVERLAY
        data = json.loads(overlay.read_text(encoding="utf-8"))
        data["not-allowed"] = True
        overlay.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        cfg_before = (self.repo / "config/config.json").read_bytes()
        overlay_before = overlay.read_bytes()
        proc = self.create()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("not created", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual((self.repo / "config/config.json").read_bytes(), cfg_before)
        self.assertEqual(overlay.read_bytes(), overlay_before)
        self.assertFalse((self.repo / "agents/perf-auditor.md").exists())

    def test_reset_restores_runtime_from_defaults_and_drops_removed_custom(self) -> None:
        self.assertEqual(self.create().returncode, 0)
        entry = self.overlay_runtime()["developer"]
        overlay = self.repo / AG_OVERLAY
        data = json.loads(overlay.read_text(encoding="utf-8"))
        data["agent_runtime"]["agents"]["developer"] = {**entry, "inheritMcp": not entry["inheritMcp"]}
        overlay.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

        proc = self.tune("reset")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        defaults = json.loads((self.repo / "harnesses/antigravity/overlay.defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(self.overlay_runtime(), defaults["agent_runtime"]["agents"])
        self.assertFalse((self.repo / "harnesses/antigravity/agents/perf-auditor.md").exists())
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

    def test_reset_keep_custom_agents_keeps_its_runtime_entry(self) -> None:
        self.assertEqual(self.create("perf-auditor", "--exec-policy", "sandbox").returncode, 0)
        proc = self.tune("reset", "--keep-custom-agents")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("perf-auditor", self.overlay_runtime())
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

    def test_reset_removes_antigravity_generated_custom_agent_file(self) -> None:
        self.assertEqual(self.create().returncode, 0)
        ag_file = self.repo / "harnesses/antigravity/agents/perf-auditor.md"
        self.assertTrue(ag_file.is_file())
        proc = self.tune("reset")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Removed custom agent file harnesses/antigravity/agents/perf-auditor.md", proc.stdout)
        self.assertFalse(ag_file.exists())


PHASE1_BASE = "5e3f3386675c5f232d5f78b95ddbf91105f893f1"
RUNTIME_KEYS = ("commandExecutionPolicy", "inheritMcp", "inheritCustomizations")
D4_POINTER = "harnesses/antigravity/overlay.json agent_runtime"


class TuneAgentExecPolicyOverlayTests(_RepoCopyCase):
    """FR-8 / BR-11 / D10: `tune-agent --exec-policy` edits the Antigravity overlay `agent_runtime`
    (bounded by `_harness.check_exec_policy`); `show` reads the policy from there."""

    def changed(self, before: dict[str, bytes]) -> list[str]:
        after = _tree(self.repo)
        return sorted(p for p in set(before) | set(after)
                      if before.get(p) != after.get(p) and "__pycache__" not in p)

    def test_fr_8_developer_auto_changes_only_overlay_and_ag_agent_with_a_warning(self) -> None:
        before = _tree(self.repo)
        proc = self.tune("tune-agent", "developer", "--exec-policy", "auto")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout + proc.stderr, r"(?m)^Warning: .*commandExecutionPolicy 'auto' for developer")
        self.assertEqual(self.overlay_runtime()["developer"]["commandExecutionPolicy"], "auto")
        self.assertEqual(self.changed(before),
                         ["harnesses/antigravity/agents/developer.md", AG_OVERLAY.as_posix()])
        self.assertIn("commandExecutionPolicy: auto",
                      (self.repo / "harnesses/antigravity/agents/developer.md").read_text(encoding="utf-8"))
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

    def test_br_11_read_only_role_outside_bound_is_refused_and_writes_nothing(self) -> None:
        for role, policy in (("verifier", "eager"), ("researcher", "auto"), ("security", "eager")):
            with self.subTest(role=role):
                before = _tree(self.repo)
                proc = self.tune("tune-agent", role, "--exec-policy", policy, "--model", "pro")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn(role, proc.stderr)
                self.assertIn("sandbox, off", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(self.changed(before), [])

    def test_br_11_read_only_role_inside_bound_is_accepted_without_warning(self) -> None:
        proc = self.tune("tune-agent", "verifier", "--exec-policy", "off")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("Warning", proc.stderr)
        self.assertEqual(self.overlay_runtime()["verifier"]["commandExecutionPolicy"], "off")

    def test_symlinked_or_non_regular_overlay_is_refused_and_writes_nothing(self) -> None:
        overlay = self.repo / AG_OVERLAY
        real = self.repo.parent / "real-overlay.json"
        shutil.copyfile(overlay, real)
        overlay.unlink()
        overlay.symlink_to(real)
        for case in ("symlink", "directory"):
            with self.subTest(case=case):
                if case == "directory":
                    overlay.unlink()
                    overlay.mkdir()
                before = _tree(self.repo)
                real_before = real.read_bytes()
                proc = self.tune("tune-agent", "developer", "--exec-policy", "eager")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("overlay.json", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(self.changed(before), [])
                self.assertEqual(real.read_bytes(), real_before)

    def test_invalid_overlay_is_refused_and_writes_nothing(self) -> None:
        overlay = self.repo / AG_OVERLAY
        data = json.loads(overlay.read_text(encoding="utf-8"))
        data["not-allowed"] = True
        overlay.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        before = _tree(self.repo)
        proc = self.tune("tune-agent", "developer", "--exec-policy", "eager")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(self.changed(before), [])

    def test_show_reads_policy_from_the_overlay(self) -> None:
        overlay = self.repo / AG_OVERLAY
        data = json.loads(overlay.read_text(encoding="utf-8"))
        data["agent_runtime"]["agents"]["developer"]["commandExecutionPolicy"] = "eager"
        overlay.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        proc = self.tune("show")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"(?m)^- developer \[ON\] .* policy=eager ")

    def test_show_matches_phase1_base_output_for_the_default_config(self) -> None:
        archive = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", PHASE1_BASE, "scripts"],
                                 capture_output=True, check=False)
        if archive.returncode != 0:
            self.skipTest("PHASE1_BASE commit not available (shallow clone)")
        import io
        import tarfile

        legacy = self.repo.parent / "phase1"
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(legacy, filter="data")
        p1repo = self.repo.parent / "p1repo"
        shutil.copytree(self.repo, p1repo, symlinks=True)
        H.to_phase1_format(p1repo)
        old = subprocess.run([sys.executable, "-I", str(legacy / "scripts" / "tune.py"), "--repo-root", str(p1repo),
                              "show"], capture_output=True, text=True, check=False, env={"HOME": str(self.home)})
        self.assertEqual(old.returncode, 0, old.stderr)
        new = self.tune("show")
        self.assertEqual(new.returncode, 0, new.stderr)
        self.assertEqual(new.stdout, old.stdout.replace(str(p1repo), str(self.repo)))


class ConfigRuntimeFieldsMovedD4Tests(_RepoCopyCase):
    """D4 / FR-8 / BR-7: the Antigravity runtime fields exist only in the Antigravity overlay."""

    def test_d4_config_defaults_and_schema_carry_no_runtime_fields(self) -> None:
        for name in ("config.json", "defaults.json"):
            agents = json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))["agents"]
            for agent, spec in agents.items():
                with self.subTest(file=name, agent=agent):
                    self.assertFalse(set(RUNTIME_KEYS) & set(spec))
        agent_schema = json.loads((ROOT / "config/config.schema.json").read_text(encoding="utf-8"))["$defs"]["agentSpec"]
        self.assertFalse(set(RUNTIME_KEYS) & (set(agent_schema["required"]) | set(agent_schema["properties"])))

    def test_d4_runtime_field_in_global_config_is_exactly_one_error_pointing_to_the_overlay(self) -> None:
        import validate

        cfg_path = self.repo / "config/config.json"
        for keys in (("commandExecutionPolicy",), RUNTIME_KEYS):
            with self.subTest(keys=keys):
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                saved = copy.deepcopy(cfg)
                cfg["agents"]["developer"].update({k: ("sandbox" if k == "commandExecutionPolicy" else True) for k in keys})
                cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
                errors = [f for f in validate.run_validation(self.repo).findings if f["severity"] == "error"]
                cfg_path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
                self.assertEqual(len(errors), 1, errors)
                self.assertEqual(errors[0]["file"], "config/config.json")
                self.assertIn(D4_POINTER, errors[0]["message"])
                self.assertIn("developer", errors[0]["message"])

    def test_d4_runtime_field_in_project_tuning_is_exactly_one_error_pointing_to_the_overlay(self) -> None:
        import _tuning

        cfg = json.loads((ROOT / "config/config.json").read_text(encoding="utf-8"))
        for override in ({"commandExecutionPolicy": "off"}, {"inheritMcp": False, "inheritCustomizations": True}):
            with self.subTest(override=override):
                errors = _tuning.validate_tuning({"version": 1, "agents": {"verifier": override}}, cfg, set())
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(D4_POINTER, errors[0])

    def test_reset_keeps_custom_agent_without_overlay_entry_as_sandbox_with_a_warning(self) -> None:
        proc = self.tune("create-agent", "perf-auditor", "--description", "Profiles hot paths.",
                         "--phase", "construction", "--exec-policy", "off")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        overlay = self.repo / AG_OVERLAY
        data = json.loads(overlay.read_text(encoding="utf-8"))
        del data["agent_runtime"]["agents"]["perf-auditor"]
        overlay.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        proc = self.tune("reset", "--keep-custom-agents")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.overlay_runtime()["perf-auditor"],
                         {"commandExecutionPolicy": "sandbox", "inheritMcp": True, "inheritCustomizations": True})
        self.assertIn("perf-auditor", proc.stderr)
        self.assertIn("sandbox", proc.stderr)


class TuneSkipsAbsentHarnessDirsTests(_RepoCopyCase):
    """Accepted: tune never creates an adapter artifact whose parent dir is absent (no .claude/)."""

    def test_apply_and_reset_without_dot_claude_create_nothing_there(self) -> None:
        shutil.rmtree(self.repo / ".claude")
        self.assertEqual(self.tune("create-agent", "perf-auditor", "--description", "x y.",
                                   "--phase", "construction").returncode, 0)
        for args in (("apply",), ("reset",)):
            proc = self.tune(*args)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(os.path.lexists(self.repo / ".claude"), args)


class InstallComponentsTests(unittest.TestCase):
    def test_install_components_match_the_claude_code_adapter(self) -> None:
        self.assertEqual(tuple(install.INSTALL_COMPONENTS), tuple(H.adapter(H.CLAUDE).INSTALL_COMPONENTS))


class AntigravityHookFloorInstallTests(_RepoCopyCase):
    """U5 security r1 #2/#3: a weakened gate-guard in hooks.json refuses the install."""

    def assert_refused(self, mutate) -> None:
        hooks = self.repo / AG_HOOKS
        data = json.loads(hooks.read_text(encoding="utf-8"))
        mutate(data["gate-guard"])
        hooks.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        before = _tree(self.project)
        proc = self.ag_install()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree(self.project), before)

    def test_gate_guard_enabled_false_refuses_install(self) -> None:
        self.assert_refused(lambda g: g.__setitem__("enabled", False))

    def test_gate_guard_disabled_key_refuses_install(self) -> None:
        self.assert_refused(lambda g: g.__setitem__("disabled", True))

    def test_uninstall_works_with_a_broken_plugin_manifest(self) -> None:
        proc = self.ag_install()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        plugin = self.project / ".agents/plugins/agent-skills"
        self.assertTrue(plugin.is_dir())
        (self.repo / AG_MANIFEST).write_text("{broken", encoding="utf-8")
        proc = self.ag_install("--uninstall")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(os.path.lexists(plugin))


def _outside_tuning_block(text: str) -> str:
    from _frontmatter import TUNING_END_MARKER, TUNING_START_MARKER, parse_frontmatter

    _, body = parse_frontmatter(text)
    start = body.index(TUNING_START_MARKER)
    end = body.index(TUNING_END_MARKER) + len(TUNING_END_MARKER)
    return body[:start] + body[end:]


class CoreNeutralAgentsTests(unittest.TestCase):
    """ADR-007 / U6: root agents/*.md are core role files; the prose outside the tuning markers is
    byte-identical to the Antigravity files (which equal PHASE1_BASE agents/*.md, goldens)."""

    def setUp(self) -> None:
        self.cfg = json.loads((ROOT / "config/config.json").read_text(encoding="utf-8"))

    def test_root_agents_have_core_frontmatter_and_no_runtime_line(self) -> None:
        import _render
        from _frontmatter import parse_frontmatter

        for name, spec in self.cfg["agents"].items():
            with self.subTest(agent=name):
                text = (ROOT / "agents" / f"{name}.md").read_text(encoding="utf-8")
                fm, body = parse_frontmatter(text)
                self.assertEqual(list(fm), list(_render.CORE_AGENT_KEYS))
                self.assertNotIn("Execution Policy", body)
                self.assertEqual(text, _render.render_core_agent_document(name, spec, self.cfg, existing_text=text))

    def test_root_agent_prose_outside_tuning_markers_is_unchanged(self) -> None:
        for name in self.cfg["agents"]:
            with self.subTest(agent=name):
                root = (ROOT / "agents" / f"{name}.md").read_text(encoding="utf-8")
                ag = (ROOT / "harnesses/antigravity/agents" / f"{name}.md").read_text(encoding="utf-8")
                self.assertEqual(_outside_tuning_block(root), _outside_tuning_block(ag))


class CoreNeutralAgentsValidationTests(_RepoCopyCase):
    """ADR-007 / U6: validate.py rejects runtime keys in root agents and checks the Antigravity
    runtime frontmatter on the generated harnesses/antigravity/agents/*.md (core check)."""

    def _errors(self) -> list[dict]:
        import validate

        return [f for f in validate.run_validation(self.repo).findings if f["severity"] == "error"]

    def test_repo_copy_is_clean(self) -> None:
        self.assertEqual(self._errors(), [])

    def test_runtime_key_in_root_agent_is_an_error(self) -> None:
        path = self.repo / "agents" / "developer.md"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("\ntools:\n", "\ncommandExecutionPolicy: sandbox\ntools:\n", 1), encoding="utf-8")
        hits = [e for e in self._errors() if e["file"] == "agents/developer.md" and "commandExecutionPolicy" in e["message"]]
        self.assertEqual(len(hits), 1, self._errors())
        self.assertIn("harnesses/antigravity/overlay.json", hits[0]["message"])

    def test_invalid_runtime_value_in_antigravity_agent_is_an_error(self) -> None:
        for key, bad in (("commandExecutionPolicy: sandbox", "commandExecutionPolicy: eager"),
                         ("inheritMcp: true", "inheritMcp: maybe"),
                         ("inheritCustomizations: true", "inheritCustomizations: maybe")):
            with self.subTest(key=key):
                path = self.repo / "harnesses/antigravity/agents/verifier.md"
                original = path.read_text(encoding="utf-8")
                self.assertIn(key, original)
                path.write_text(original.replace(key, bad, 1), encoding="utf-8")
                try:
                    field = key.split(":", 1)[0]
                    hits = [e for e in self._errors() if e["file"] == "harnesses/antigravity/agents/verifier.md"
                            and e["message"].startswith(f"{field}:")]
                    self.assertEqual(len(hits), 1, self._errors())
                finally:
                    path.write_text(original, encoding="utf-8")


class UntrackedAgentsOverlayErrorTests(unittest.TestCase):
    def test_broken_overlay_is_not_a_traceback(self) -> None:
        import tune
        import _harness
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".claude/agents").mkdir(parents=True)
            (project / ".claude/agents/developer.md").write_text("x\n", encoding="utf-8")
            with mock.patch.object(tune, "_claude_adapter", side_effect=_harness.OverlayError("bad")):
                self.assertFalse(tune._has_untracked_aidlc_agents(ROOT, project))


if __name__ == "__main__":
    unittest.main()
