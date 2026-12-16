"""U6 core cut-over: install, tune and validate dispatch through the harness adapters.

Every CLI run works on a temp copy of the repo with a temp HOME and a temp project; the real
repository, ~/.claude and ~/.gemini are never written.
"""

from __future__ import annotations

import copy
import hashlib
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
        env["PYTHONDONTWRITEBYTECODE"] = "1"  # tree-hash checks: no __pycache__ in the repo copy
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
        cfg_path = self.repo / "config/config.json"
        for keys in (("commandExecutionPolicy",), RUNTIME_KEYS):
            with self.subTest(keys=keys):
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                saved = copy.deepcopy(cfg)
                cfg["agents"]["developer"].update({k: ("sandbox" if k == "commandExecutionPolicy" else True) for k in keys})
                cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
                proc = self.run_cli("validate.py", "--repo-root", str(self.repo), "--json")  # R2-1: child
                errors = [f for f in json.loads(proc.stdout)["findings"] if f["severity"] == "error"]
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


def _module_constant(path: Path, name: str) -> object:
    """A module-level literal read with `ast` (the adapter is never imported in this process)."""
    import ast

    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {path}")


class TuneWriteSafetyTests(_RepoCopyCase):
    """FR-14 / verifier F-5, security M3, L2, F-6 and the post-plan rollback of `_commit_global`."""

    def test_f5_missing_committed_antigravity_agents_are_drift(self) -> None:
        shutil.rmtree(self.repo / "harnesses/antigravity/agents")
        check = self.tune("apply", "--check")
        self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
        self.assertIn("harnesses/antigravity/agents/developer.md", check.stderr)
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 1, val.stdout + val.stderr)
        self.assertTrue(any("harnesses/antigravity/agents/developer.md" in line
                            for line in val.stdout.splitlines() if "ERROR" in line), val.stdout)
        self.assertEqual(self.tune("apply").returncode, 0)
        self.assertTrue((self.repo / "harnesses/antigravity/agents/developer.md").is_file())
        self.assertEqual(self.tune("apply", "--check").returncode, 0)

    def test_m3_stray_file_in_antigravity_agents_is_reported(self) -> None:
        stray = self.repo / "harnesses/antigravity/agents/rogue-agent.md"
        stray.write_bytes((self.repo / "harnesses/antigravity/agents/developer.md").read_bytes())
        check = self.tune("apply", "--check")
        self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
        self.assertIn("harnesses/antigravity/agents/rogue-agent.md", check.stderr)
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 1, val.stdout + val.stderr)
        self.assertTrue(any("harnesses/antigravity/agents/rogue-agent.md" in line
                            for line in val.stdout.splitlines() if "ERROR" in line), val.stdout)

    def test_l2_atomic_writes_keep_the_file_mode(self) -> None:
        overlay, cfg = self.repo / AG_OVERLAY, self.repo / "config/config.json"
        for path in (overlay, cfg):
            os.chmod(path, 0o640)
        self.assertEqual(self.tune("tune-agent", "developer", "--exec-policy", "auto", "--model", "pro").returncode, 0)
        for path in (overlay, cfg):
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o640, path)

    def test_f6_create_agent_warns_for_auto_and_eager_like_tune_agent(self) -> None:
        for policy, name in (("auto", "perf-auditor"), ("eager", "load-tester")):
            with self.subTest(policy=policy):
                proc = self.tune("create-agent", name, "--description", "x y.", "--phase", "construction",
                                 "--exec-policy", policy)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertRegex(proc.stderr, rf"(?m)^Warning: .*commandExecutionPolicy '{policy}' for {name}")

    def test_failure_after_writing_restores_every_file(self) -> None:
        path = self.repo / _AG_ADAPTER_REL
        path.write_text(path.read_text(encoding="utf-8") + (
            "\n\n_ORIGINAL_GENERATED = generated_artifacts\n_CALLS = [0]\n"
            "def generated_artifacts(repo_root, cfg, overlay):\n"
            "    _CALLS[0] += 1\n"
            "    if _CALLS[0] > 1:\n"
            "        raise RuntimeError('planted second-call failure')\n"
            "    return _ORIGINAL_GENERATED(repo_root, cfg, overlay)\n"), encoding="utf-8")
        before = _tree_hash(self.repo.parent)
        proc = self.tune("create-agent", "perf-auditor", "--description", "x y.", "--phase", "construction")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("rolled back", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.repo.parent), before)

    def plant_late_failure(self, action: str) -> None:
        """The Antigravity adapter behaves until config.json on disk changed, i.e. after tune wrote it."""
        path = self.repo / _AG_ADAPTER_REL
        path.write_text(path.read_text(encoding="utf-8") + (
            "\n\n_LATE_ORIGINAL = generated_artifacts\n_LATE_CFG = []\n"
            "def generated_artifacts(repo_root, cfg, overlay):\n"
            "    out = dict(_LATE_ORIGINAL(repo_root, cfg, overlay))\n"
            "    now = (Path(repo_root) / 'config' / 'config.json').read_bytes()\n"
            "    _LATE_CFG.append(now)\n"
            "    if now == _LATE_CFG[0]:\n"
            "        return out\n"
            f"    {action}\n"), encoding="utf-8")

    def assert_rolled_back(self, before: str, *args: str) -> subprocess.CompletedProcess[str]:
        proc = self.tune(*args)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("every change was rolled back", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.repo.parent), before)
        return proc

    def assert_refused_before_writing(self, marker: str, *args: str) -> None:
        before = _tree_hash(self.repo.parent)
        proc = self.tune(*args)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stderr, r"(?m)^Error: ")
        self.assertIn(marker, proc.stderr)
        self.assertNotIn("rolled back", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.repo.parent), before)

    def test_r2_2_failure_while_writing_adapter_artifacts_restores_agents_gates_and_artifacts(self) -> None:
        """Verifier R2-2: the last Antigravity artifact cannot be encoded, after agents/, gates.md and
        earlier artifacts were written; every one is restored byte-exact."""
        self.plant_late_failure("out[max(out, key=str)] = 'x\\udc80\\n'\n    return out")
        self.assert_rolled_back(_tree_hash(self.repo.parent), "set-mode", "strict")

    def test_r2_2_failure_after_reset_removals_restores_the_removed_files(self) -> None:
        proc = self.tune("create-agent", "perf-auditor", "--description", "x y.", "--phase", "construction")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.plant_late_failure("raise RuntimeError('planted late failure')")
        self.assert_rolled_back(_tree_hash(self.repo.parent), "reset")
        self.assertTrue((self.repo / "agents/perf-auditor.md").is_file())

    def test_r2_3_directories_created_by_the_failed_write_are_removed(self) -> None:
        shutil.rmtree(self.repo / "harnesses/antigravity/agents")
        self.plant_late_failure("out[max(out, key=str)] = 'x\\udc80\\n'\n    return out")
        self.assert_rolled_back(_tree_hash(self.repo.parent), "set-mode", "strict")
        self.assertFalse(os.path.lexists(self.repo / "harnesses/antigravity/agents"))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_n1_failed_restore_reports_rollback_incomplete(self) -> None:
        config_dir = self.repo / "config"
        self.addCleanup(os.chmod, config_dir, 0o755)
        self.plant_late_failure("__import__('os').chmod(Path(repo_root) / 'config', 0o555)\n"
                                "    raise RuntimeError('planted late failure')")
        proc = self.tune("set-mode", "strict")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stderr, r"(?m)^Error: .*planted late failure.*rollback incomplete: config/config\.json")
        self.assertNotIn("every change was rolled back", proc.stderr)
        self.assertNotIn("nothing written", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_n1_read_only_config_and_gates_are_refused_before_writing(self) -> None:
        for rel in ("config/config.json", "rules/gates.md"):
            os.chmod(self.repo / rel, 0o444)
        self.assert_refused_before_writing("config/config.json: the file is not writable", "set-mode", "strict")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_n1_new_file_in_a_read_only_directory_is_refused_before_writing(self) -> None:
        agents = self.repo / "agents"
        self.addCleanup(os.chmod, agents, 0o755)
        os.chmod(agents, 0o555)
        self.assert_refused_before_writing(": agents is not a writable directory",
                                           "create-agent", "perf-auditor", "--description", "x y.",
                                           "--phase", "construction")

    def test_n1_n2_symlinked_targets_are_refused_before_writing(self) -> None:
        for rel in ("config/config.json", "agents/developer.md", "rules/gates.md"):
            with self.subTest(rel=rel):
                self.setUp()
                link = self.repo / rel
                outside = self.repo.parent / "outside.target"
                outside.write_bytes(link.read_bytes())
                link.unlink()
                link.symlink_to(outside)
                self.assert_refused_before_writing(f"{rel}: not a regular file", "set-mode", "strict")

    def test_plain_apply_refuses_symlinked_core_targets_before_writing(self) -> None:
        """Deviation 5 (security N2): plain `apply` never writes through a symlinked core target."""
        for rel in ("agents/developer.md", "rules/gates.md"):
            with self.subTest(rel=rel):
                self.setUp()
                link = self.repo / rel
                outside = self.repo.parent / "outside.target"
                outside.write_bytes(link.read_bytes() + b"drift\n")  # apply would rewrite it
                link.unlink()
                link.symlink_to(outside)
                self.assert_refused_before_writing(f"{rel}: not a regular file", "apply")
                self.assertTrue(outside.read_bytes().endswith(b"drift\n"))
                before = _tree_hash(self.repo.parent)
                check = self.tune("apply", "--check")  # --check stays read-only and only reports
                self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
                self.assertIn(rel, check.stderr)
                self.assertEqual(_tree_hash(self.repo.parent), before)

    def test_plain_apply_late_failure_rolls_back_every_file(self) -> None:
        cfg_path = self.repo / "config/config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["governance"]["mode"] = "strict"  # drift: apply rewrites agents/, gates.md and artifacts
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        path = self.repo / _AG_ADAPTER_REL
        path.write_text(path.read_text(encoding="utf-8") + (
            "\n\n_APPLY_ORIGINAL = generated_artifacts\n_APPLY_CALLS = [0]\n"
            "def generated_artifacts(repo_root, cfg, overlay):\n"
            "    out = dict(_APPLY_ORIGINAL(repo_root, cfg, overlay))\n"
            "    _APPLY_CALLS[0] += 1\n"
            "    if _APPLY_CALLS[0] > 1:\n"
            "        out[max(out, key=str)] = 'x\\udc80\\n'\n"
            "    return out\n"), encoding="utf-8")
        self.assert_rolled_back(_tree_hash(self.repo.parent), "apply")

    def test_r2_4_reset_refuses_a_non_regular_custom_agent_file(self) -> None:
        kinds = {"directory": os.mkdir}
        if hasattr(os, "mkfifo"):
            kinds["fifo"] = os.mkfifo
        for kind, make in kinds.items():
            with self.subTest(kind=kind):
                self.setUp()
                proc = self.tune("create-agent", "perf-auditor", "--description", "x y.", "--phase", "construction")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                target = self.repo / "harnesses/antigravity/agents/perf-auditor.md"
                target.unlink()
                make(target)
                before = _tree_hash(self.repo.parent)
                proc = self.tune("reset")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("refused to remove harnesses/antigravity/agents/perf-auditor.md: not a regular file",
                              proc.stderr)
                self.assertIn("nothing changed", proc.stderr)
                self.assertEqual(_tree_hash(self.repo.parent), before)


_AG_ADAPTER_REL = Path("harnesses/antigravity/adapter.py")


class PluginManifestCliTests(_RepoCopyCase):
    """FR-6 / BR-14 (verifier F-4): the core plugin.json allow-list via validate.py and install.py."""

    CASES = (
        ("disabled", lambda d: {**d, "disabled": True}),
        ("skills", lambda d: {**d, "skills": ["skills/workflow"]}),
        ("author.email", lambda d: {**d, "author": {**d.get("author", {}), "email": "x@example.invalid"}}),
        ("name", lambda d: {**d, "name": "other-plugin"}),
    )

    def test_each_bad_plugin_manifest_fails_validate_and_install(self) -> None:
        plugin = self.repo / AG_MANIFEST
        original = plugin.read_text(encoding="utf-8")
        for key, mutate in self.CASES:
            with self.subTest(key=key):
                plugin.write_text(json.dumps(mutate(json.loads(original)), indent=2) + "\n", encoding="utf-8")
                val = self.run_cli("validate.py", "--repo-root", str(self.repo))
                self.assertEqual(val.returncode, 1, val.stdout)
                errors = [line for line in val.stdout.splitlines() if "ERROR" in line]
                self.assertTrue(any(f"{AG_MANIFEST.as_posix()}: {key}:" in line for line in errors), val.stdout)
                before = _tree(self.project)
                proc = self.ag_install()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn(key, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(_tree(self.project), before)
        plugin.write_text(original, encoding="utf-8")

    def test_f7_validate_messages_do_not_repeat_the_file(self) -> None:
        plugin = self.repo / AG_MANIFEST
        plugin.write_text(json.dumps({**json.loads(plugin.read_text(encoding="utf-8")), "disabled": True}),
                          encoding="utf-8")
        overlay = self.repo / AG_OVERLAY
        overlay.write_text(json.dumps({**json.loads(overlay.read_text(encoding="utf-8")), "bogus": 1}),
                           encoding="utf-8")
        hooks = self.repo / AG_HOOKS
        data = json.loads(hooks.read_text(encoding="utf-8"))
        data["gate-guard"]["enabled"] = False
        hooks.write_text(json.dumps(data), encoding="utf-8")
        val = self.run_cli("validate.py", "--repo-root", str(self.repo), "--json")
        findings = json.loads(val.stdout)["findings"]
        for rel in (AG_MANIFEST, AG_OVERLAY, AG_HOOKS):
            mine = [f for f in findings if f["file"] == rel.as_posix()]
            self.assertTrue(mine, (rel, findings))
            for f in mine:
                self.assertNotIn(rel.as_posix(), f["message"], f)


class InstallComponentsTests(unittest.TestCase):
    def test_install_components_match_the_claude_code_adapter(self) -> None:
        expected = _module_constant(ROOT / "harnesses/claude-code/adapter.py", "INSTALL_COMPONENTS")
        self.assertEqual(tuple(install.INSTALL_COMPONENTS), tuple(expected))


class NoAdapterImportInCoreTestsTests(unittest.TestCase):
    """U6 contract (BR-13d): importing this core test module and its helpers loads no adapter."""

    def test_importing_this_module_loads_no_adapter(self) -> None:
        code = ("import sys; sys.path[:0] = [sys.argv[1], sys.argv[2]]; import test_core_cutover; "
                "print(sorted(m for m in sys.modules if m.startswith('_aidlc_adapter_')))")
        proc = subprocess.run([sys.executable, "-c", code, str(ROOT / "tests"), str(ROOT / "scripts")],
                              capture_output=True, text=True, env=H.git_env(), check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "[]")

    def test_running_this_module_loads_no_adapter_in_the_test_process(self) -> None:
        """Verifier R2-1: every other test of this module runs in one child; it loads no adapter."""
        code = (
            "import io, json, sys, unittest; sys.path[:0] = [sys.argv[1], sys.argv[2]]\n"
            "import test_core_cutover as m\n"
            "suite = unittest.TestSuite(t for s in unittest.defaultTestLoader.loadTestsFromModule(m) for t in s\n"
            "                           if not isinstance(t, m.NoAdapterImportInCoreTestsTests))\n"
            "res = unittest.TextTestRunner(stream=io.StringIO()).run(suite)\n"
            "print(json.dumps({'run': res.testsRun, 'failed': [str(t) for t, _ in res.failures + res.errors],\n"
            "                  'adapters': sorted(x for x in sys.modules if x.startswith('_aidlc_adapter_'))}))\n")
        proc = subprocess.run([sys.executable, "-c", code, str(ROOT / "tests"), str(ROOT / "scripts")],
                              capture_output=True, text=True, env=H.git_env(), check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(result["adapters"], [])
        self.assertGreater(result["run"], 40)
        self.assertEqual(result["failed"], [])


class DottedImportTests(unittest.TestCase):
    """Verifier R2-5: every test module imports by dotted name (`python -m unittest tests.<module>`)."""

    def test_every_test_module_imports_by_dotted_name(self) -> None:
        env = {k: v for k, v in H.git_env().items() if not k.startswith("PYTHON")}
        for name in sorted(p.stem for p in (ROOT / "tests").glob("test_*.py")):
            with self.subTest(module=name):  # one process each: an earlier import never helps a later one
                proc = subprocess.run([sys.executable, "-c", f"import tests.{name}"], cwd=ROOT,
                                      capture_output=True, text=True, env=env, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])


class ToolClassTablesTests(unittest.TestCase):
    """Security L4: the D16 lock tables in `_tuning` equal the core capability classes."""

    def test_spawn_and_write_tools_match_canonical_classes(self) -> None:
        import _harness
        import _tuning

        for cls, table in (("spawn", _tuning.SPAWN_TOOLS), ("write", _tuning.WRITE_TOOLS)):
            with self.subTest(cls=cls):
                expected = {tool for tool, c in _harness.CANONICAL_CLASS.items() if c == cls}
                self.assertEqual(set(table), expected)
                self.assertEqual(len(table), len(set(table)))


class ChildArgvTests(unittest.TestCase):
    """FR-18 / N10 (verifier F-11): every `all` child option is one `--opt=value` token."""

    def test_child_argv_uses_single_opt_equals_value_tokens(self) -> None:
        import argparse

        args = argparse.Namespace(scope="project", method="copy", dry_run=True, uninstall=False, force=True)
        project = Path("/tmp/-x y")
        argv = install._child_argv("antigravity", args, Path("/r -o"), project)
        self.assertEqual(argv[2:], ["antigravity", "--scope=project", f"--project={project}", "--method=copy",
                                    "--dry-run", "--force", "--repo-root=/r -o"])
        no_scope = argparse.Namespace(scope=None, method="symlink", dry_run=False, uninstall=True, force=False)
        self.assertEqual(install._child_argv("claude-code", no_scope, Path("/r"), None)[2:],
                         ["claude-code", "--method=symlink", "--uninstall", "--repo-root=/r"])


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
        # A child process: validate's adapter phase must never load adapter code here (BR-13, R2-1).
        proc = self.run_cli("validate.py", "--repo-root", str(self.repo), "--json")
        return [f for f in json.loads(proc.stdout)["findings"] if f["severity"] == "error"]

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
        import re as _re

        for key, pat, bad in (
            ("commandExecutionPolicy", r"commandExecutionPolicy: (?:sandbox|off|auto|eager)", "commandExecutionPolicy: eager"),
            ("inheritMcp", r"inheritMcp: (?:true|false)", "inheritMcp: maybe"),
            ("inheritCustomizations", r"inheritCustomizations: (?:true|false)", "inheritCustomizations: maybe"),
        ):
            with self.subTest(key=key):
                path = self.repo / "harnesses/antigravity/agents/verifier.md"
                original = path.read_text(encoding="utf-8")
                updated, count = _re.subn(pat, bad, original, count=1)
                self.assertEqual(count, 1, original)
                path.write_text(updated, encoding="utf-8")
                try:
                    hits = [e for e in self._errors() if e["file"] == "harnesses/antigravity/agents/verifier.md"
                            and e["message"].startswith(f"{key}:")]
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


def _tree_hash(path: Path) -> str:
    """sha256 over every entry below `path`: kind, file bytes and symlink targets (never followed)."""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            full = Path(dirpath, name)
            rel = full.relative_to(path).as_posix()
            if full.is_symlink():
                digest.update(f"L {rel} -> {os.readlink(full)}\n".encode())
            elif full.is_dir():
                digest.update(f"D {rel}\n".encode())
            elif not full.is_file():
                digest.update(f"S {rel}\n".encode())  # FIFO or other special file: never opened
            else:
                digest.update(f"F {rel} ".encode() + hashlib.sha256(full.read_bytes()).digest() + b"\n")
    return digest.hexdigest()


def _git(*args: str, cwd: Path | None = None) -> None:
    env = {**H.git_env(), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


class GitDirDestinationCliTests(unittest.TestCase):
    """D12 HIGH-1 (binding, U6): through the CLI, from a linked worktree, a destination that is the
    git common dir, one of its ancestors, or a directory containing `.git` exits 1 for every
    Antigravity mode (copy, symlink, uninstall, dry-run) and changes nothing (tree hash).

    Layout: `<tmp>/repo` is the main worktree whose separate git dir is
    `<tmp>/agent-skills/agent-skills` (so the plugin name `agent-skills` can equal the git common
    dir); the CLI runs from `<tmp>/wt` (`git worktree add`); `<tmp>/foreign/agent-skills` is a
    foreign clone.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name).resolve()
        repo = cls.tmp / "repo"
        shutil.copytree(ROOT, repo, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc", "worktrees"))
        (cls.tmp / "agent-skills").mkdir()
        cls.common = cls.tmp / "agent-skills" / "agent-skills"
        _git("init", "-q", f"--separate-git-dir={cls.common}", str(repo))
        _git("add", "-A", cwd=repo)
        _git("commit", "-q", "-m", "fixture", cwd=repo)
        cls.wt = cls.tmp / "wt"
        _git("worktree", "add", "-q", str(cls.wt), cwd=repo)
        foreign = cls.tmp / "foreign" / "agent-skills"
        foreign.mkdir(parents=True)
        _git("init", "-q", str(foreign))
        (foreign / "plugin.json").write_text("{}\n", encoding="utf-8")
        (cls.tmp / "home").mkdir()
        (cls.tmp / "project").mkdir()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def run_install(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in H.git_env().items() if not k.startswith("PYTHON")}
        env["HOME"] = str(self.tmp / "home")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, str(self.wt / "scripts/install.py"), *args],
                              capture_output=True, text=True, env=env, check=False, cwd=self.tmp)

    def assert_refused(self, *args: str, reason: str) -> None:
        before = _tree_hash(self.tmp)
        proc = self.run_install(*args)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn(reason, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.tmp), before, args)

    def test_antigravity_destinations_at_the_git_dir_are_refused_in_every_mode(self) -> None:
        cases = (
            ("git common dir", self.tmp / "agent-skills", "lies inside the git directory"),
            ("ancestor of the git common dir", self.tmp, "is the git directory"),
            ("dir containing .git", self.tmp / "foreign", "contains a .git entry"),
        )
        modes = (("--method=copy",), ("--method=symlink",), ("--uninstall",), ("--dry-run",),
                 ("--method=symlink", "--dry-run"), ("--uninstall", "--dry-run"))
        for label, target, reason in cases:
            for mode in modes:
                with self.subTest(destination=label, mode=mode):
                    self.assert_refused("antigravity", f"--target-dir={target}", *mode, reason=reason)

    def test_antigravity_user_scope_plugins_dir_at_the_git_dir_is_refused(self) -> None:
        plugins = self.tmp / "home/.gemini/config/plugins"
        plugins.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(self.common.parent, plugins)
        self.addCleanup(plugins.unlink)
        for mode in (("--method=copy",), ("--method=symlink",), ("--uninstall",)):
            with self.subTest(mode=mode):
                self.assert_refused("antigravity", "--scope=user", *mode, reason="lies inside the git directory")

    def test_claude_code_project_dot_claude_symlinked_to_the_git_dir_is_refused(self) -> None:
        link = self.tmp / "project/.claude"
        os.symlink(self.common, link)
        self.addCleanup(link.unlink)
        for mode in ((), ("--dry-run",), ("--uninstall",), ("--with-hooks",)):
            with self.subTest(mode=mode):
                self.assert_refused("claude-code", f"--project={self.tmp / 'project'}", *mode,
                                    reason="is a symlink or resolves outside")


class ClaudeCodeDestinationCliTests(unittest.TestCase):
    """D17 (U6 security r1 M1, U11): through the CLI, a Claude Code install base at the git common
    dir (user scope via a symlinked `~/.claude`, `--target-dir`, `--project`), an ancestor of it,
    the source repo root or a foreign repository root exits 1 in every mode (install, symlink,
    hooks, dry-run, uninstall) and changes nothing: one tree hash covers the destination and the
    source repo. Normal project (a git repo) and user installs still succeed.

    Layout: `<tmp>/repo` (main worktree, separate git dir `<tmp>/gitdirs/common`), the CLI runs
    from the linked worktree `<tmp>/wt`; `<tmp>/foreign` is a repo with tracked
    `agents/developer.md` and `skills/workflow/SKILL.md`.
    """

    MODES = ((), ("--method=symlink",), ("--with-hooks",), ("--dry-run",), ("--uninstall",),
             ("--uninstall", "--dry-run"), ("--uninstall", "--with-hooks"))

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name).resolve()
        repo = cls.tmp / "repo"
        shutil.copytree(ROOT, repo, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc", "worktrees"))
        (cls.tmp / "gitdirs").mkdir()
        cls.common = cls.tmp / "gitdirs" / "common"
        _git("init", "-q", f"--separate-git-dir={cls.common}", str(repo))
        _git("add", "-A", cwd=repo)
        _git("commit", "-q", "-m", "fixture", cwd=repo)
        cls.wt = cls.tmp / "wt"
        _git("worktree", "add", "-q", str(cls.wt), cwd=repo)
        cls.foreign = cls.tmp / "foreign"
        for rel in ("agents/developer.md", "skills/workflow/SKILL.md", "rules/aidlc.md"):
            path = cls.foreign / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"foreign {rel}\n", encoding="utf-8")
        _git("init", "-q", str(cls.foreign))
        _git("add", "-A", cwd=cls.foreign)
        _git("commit", "-q", "-m", "foreign", cwd=cls.foreign)
        (cls.tmp / "home").mkdir()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def run_cli(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in H.git_env().items() if not k.startswith("PYTHON")}
        env["HOME"] = str(self.tmp / "home")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, str(self.wt / "scripts" / script), *args],
                              capture_output=True, text=True, env=env, check=False, cwd=self.tmp)

    def assert_refused(self, *args: str, reason: str, script: str = "install.py") -> None:
        before = _tree_hash(self.tmp)
        proc = self.run_cli(script, *args)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn(reason, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.tmp), before, args)

    def assert_refused_in_every_mode(self, *args: str, reason: str) -> None:
        for mode in self.MODES:
            with self.subTest(args=args, mode=mode):
                self.assert_refused("claude-code", *args, *mode, reason=reason)

    def test_target_dir_git_common_dir_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--target-dir={self.common}", reason="git directory")

    def test_target_dir_ancestor_of_git_common_dir_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--target-dir={self.common.parent}", reason="git directory")

    def test_target_dir_source_repo_root_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--target-dir={self.wt}", reason="source repository")

    def test_target_dir_main_worktree_root_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--target-dir={self.tmp / 'repo'}", reason="contains a .git entry")

    def test_target_dir_foreign_repo_root_with_tracked_files_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--target-dir={self.foreign}", reason="contains a .git entry")
        self.assertEqual((self.foreign / "agents/developer.md").read_text(encoding="utf-8"),
                         "foreign agents/developer.md\n")

    def test_target_dir_foreign_git_dir_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--target-dir={self.foreign / '.git'}", reason="git directory")

    def test_project_git_common_dir_is_refused(self) -> None:
        self.assert_refused_in_every_mode(f"--project={self.common}", reason="git directory")

    def test_user_scope_dot_claude_symlinked_to_git_common_dir_is_refused(self) -> None:
        link = self.tmp / "home/.claude"
        os.symlink(self.common, link)
        self.addCleanup(link.unlink)
        self.assert_refused_in_every_mode("--scope=user", reason="git directory")

    def test_tune_apply_project_sync_at_git_dir_is_refused(self) -> None:
        dot = self.common / ".claude"
        dot.mkdir()
        self.addCleanup(shutil.rmtree, dot)
        (dot / "aidlc-managed.json").write_text(
            json.dumps({"components": ["agents"], "method": "copy"}) + "\n", encoding="utf-8")
        for mode in ((), ("--check",), ("--dry-run",)):
            with self.subTest(mode=mode):
                self.assert_refused("--repo-root", str(self.wt), "apply", f"--project={self.common}", *mode,
                                    reason="git directory", script="tune.py")

    def test_normal_project_and_user_installs_still_succeed(self) -> None:
        project = self.tmp / "normal-project"
        project.mkdir()
        _git("init", "-q", str(project))
        self.addCleanup(shutil.rmtree, project)
        user = self.tmp / "home/.claude"
        self.addCleanup(lambda: shutil.rmtree(user, ignore_errors=True))
        source_before = _tree_hash(self.wt)
        for args in ((f"--project={project}",), (f"--project={project}", "--with-hooks"),
                     (f"--project={project}", "--uninstall", "--with-hooks"),
                     ("--scope=user", "--with-hooks"), ("--scope=user", "--uninstall", "--with-hooks"),
                     (f"--target-dir={self.tmp / 'custom'}",)):
            with self.subTest(args=args):
                proc = self.run_cli("install.py", "claude-code", *args)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.tmp / "custom/agents/developer.md").is_file())
        self.assertEqual(_tree_hash(self.wt), source_before)
        self.assertTrue((self.tmp / "repo/.git").is_file())


class ClaudeCodeUserBaseD17aCliTests(unittest.TestCase):
    """D17a: the user-scope `~/.claude` may be a dotfiles git repo or contain the source repo
    (e.g. `~/.claude/plugins/x/agent-skills`); every write target under it is still checked, so a
    source repo at `~/.claude/skills/workflow` is refused with nothing written; `--target-dir`
    keeps the strict D17 rule."""

    MODES = ClaudeCodeDestinationCliTests.MODES

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.user = self.home / ".claude"
        self.user.mkdir(parents=True)

    def make_source(self, path: Path) -> Path:
        shutil.copytree(ROOT, path, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc", "worktrees"))
        _git("init", "-q", str(path))
        _git("add", "-A", cwd=path)
        _git("commit", "-q", "-m", "source", cwd=path)
        return path

    def run_install(self, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in H.git_env().items() if not k.startswith("PYTHON")}
        env["HOME"] = str(self.home)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, str(repo / "scripts/install.py"), "claude-code", *args],
                              capture_output=True, text=True, env=env, check=False, cwd=self.tmp)

    def assert_succeeds_in_every_mode(self, repo: Path) -> None:
        for mode in self.MODES:
            with self.subTest(mode=mode):
                proc = self.run_install(repo, "--scope=user", *mode)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def assert_refused_in_every_mode(self, repo: Path, *args: str, reason: str) -> None:
        for mode in self.MODES:
            with self.subTest(args=args, mode=mode):
                before = _tree_hash(self.tmp)
                proc = self.run_install(repo, *args, *mode)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn(reason, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(_tree_hash(self.tmp), before, (args, mode))

    def test_dotfiles_user_dot_claude_installs_and_keeps_its_tracked_files(self) -> None:
        repo = self.make_source(self.tmp / "src")
        tracked = {"CLAUDE.md": "mine\n", "agents/mine.md": "my agent\n", "skills/mine/SKILL.md": "my skill\n"}
        for rel, text in tracked.items():
            (self.user / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.user / rel).write_text(text, encoding="utf-8")
        _git("init", "-q", str(self.user))
        _git("add", "-A", cwd=self.user)
        _git("commit", "-q", "-m", "dotfiles", cwd=self.user)
        git_before, source_before = _tree_hash(self.user / ".git"), _tree_hash(repo)
        self.assert_succeeds_in_every_mode(repo)
        proc = self.run_install(repo, "--scope=user", "--with-hooks")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.user / "agents/developer.md").is_file())
        for rel, text in tracked.items():
            self.assertEqual((self.user / rel).read_text(encoding="utf-8"), text, rel)
        self.assertEqual(_tree_hash(self.user / ".git"), git_before)
        self.assertEqual(_tree_hash(repo), source_before)
        # --target-dir at the same directory keeps the strict D17 rule.
        self.assert_refused_in_every_mode(repo, f"--target-dir={self.user}", reason="contains a .git entry")

    def test_source_repo_under_user_dot_claude_plugins_installs(self) -> None:
        repo = self.make_source(self.user / "plugins/x/agent-skills")
        source_before = _tree_hash(repo)
        self.assert_succeeds_in_every_mode(repo)
        proc = self.run_install(repo, "--scope=user", "--method=symlink")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.user / "skills/workflow").is_symlink())
        self.assertEqual(_tree_hash(repo), source_before)
        self.assert_refused_in_every_mode(repo, f"--target-dir={self.user}", reason="git directory")

    def test_source_repo_at_a_user_skill_target_is_refused(self) -> None:
        repo = self.make_source(self.user / "skills/workflow")
        self.assert_refused_in_every_mode(repo, "--scope=user", reason="source repository")


class LegacyAndSelfInstallCliTests(_RepoCopyCase):
    """MEDIUM-1 (advisory, U6): legacy whole-repo symlink re-install, a plugins dir symlinked into
    `skills/`, and the self-install; `skills/` never gains an entry."""

    def plugins(self) -> Path:
        return self.project / ".agents" / "plugins"

    def test_reinstall_over_a_legacy_whole_repo_symlink_replaces_it(self) -> None:
        self.plugins().mkdir(parents=True)
        dst = self.plugins() / "agent-skills"
        os.symlink(self.repo, dst)
        before = _tree_hash(self.repo)
        proc = self.ag_install()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(dst.is_symlink())
        self.assertTrue(dst.is_dir())
        self.assertTrue((dst / "plugin.json").is_file())
        self.assertEqual(_tree_hash(self.repo), before)

    def test_plugins_dir_symlinked_into_skills_is_refused_and_creates_nothing(self) -> None:
        (self.project / ".agents").mkdir()
        os.symlink(self.repo / "skills", self.plugins())
        before = _tree_hash(self.repo)
        for mode in ((), ("--method=symlink",), ("--uninstall",), ("--dry-run",)):
            with self.subTest(mode=mode):
                proc = self.ag_install(*mode)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertFalse(os.path.lexists(self.repo / "skills" / "agent-skills"))
                self.assertEqual(_tree_hash(self.repo), before)

    def test_self_install_into_the_repo_is_allowed_and_leaves_skills_unchanged(self) -> None:
        skills_before = _tree_hash(self.repo / "skills")
        args = ("install.py", "antigravity", "--scope", "project", "--project", str(self.repo))
        for mode in ((), (), ("--method=symlink",), ("--uninstall",)):
            with self.subTest(mode=mode):
                proc = self.run_cli(*args, *mode)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                dst = self.repo / ".agents/plugins/agent-skills"
                if "--uninstall" in mode:
                    self.assertFalse(os.path.lexists(dst))
                else:
                    self.assertTrue((dst / "plugin.json").exists())
                self.assertEqual(_tree_hash(self.repo / "skills"), skills_before)


class RootManifestGuardCliTests(_RepoCopyCase):
    """FR-17: each forbidden root manifest makes `validate.py` exit 1 naming it."""

    def test_each_forbidden_root_manifest_is_an_error(self) -> None:
        for name in ("plugin.json", "hooks.json", ".antigravity-plugin", "mcp_config.json", "mcp.json"):
            with self.subTest(name=name):
                path = self.repo / name
                if name.startswith("."):
                    path.mkdir()
                else:
                    path.write_text("{}\n", encoding="utf-8")
                try:
                    proc = self.run_cli("validate.py", "--repo-root", str(self.repo))
                finally:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                errors = [line for line in proc.stdout.splitlines() if "ERROR" in line and name in line]
                self.assertEqual(len(errors), 1, proc.stdout)


class InstallAllCliTests(_RepoCopyCase):
    """FR-18: `install all` prints exactly the single-target runs, in registry order."""

    def install(self, target: str, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run_cli("install.py", target, *args)

    def test_all_stdout_equals_the_single_target_runs(self) -> None:
        import _harness

        for opts in (("--dry-run",), ("--dry-run", "--uninstall"), ("--method=symlink", "--dry-run")):
            with self.subTest(opts=opts):
                common = (f"--project={self.project}", *opts)
                every = self.install("all", *common)
                self.assertEqual(every.returncode, 0, every.stdout + every.stderr)
                singles = [self.install(t, *common) for t in _harness.HARNESSES]
                for proc in singles:
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(every.stdout, "".join(p.stdout for p in singles))

    def test_all_real_install_matches_single_runs_on_a_twin_project(self) -> None:
        import _harness

        twin = self.project.parent / "twin"
        twin.mkdir()
        every = self.install("all", f"--project={self.project}")
        self.assertEqual(every.returncode, 0, every.stdout + every.stderr)
        singles = "".join(self.install(t, f"--project={twin}").stdout for t in _harness.HARNESSES)
        self.assertEqual(every.stdout.replace(str(self.project), str(twin)), singles)
        self.assertEqual(_tree(self.project).keys(), _tree(twin).keys())

    def test_dash_project_value_is_a_value_not_a_flag(self) -> None:
        cwd = self.project.parent
        (cwd / "-x").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
        env["HOME"] = str(self.home)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        for target in ("claude-code", "antigravity", "all"):
            with self.subTest(target=target):
                proc = subprocess.run([sys.executable, str(self.repo / "scripts/install.py"), target,
                                       "--project=-x", "--dry-run"], capture_output=True, text=True,
                                      env=env, cwd=cwd, check=False)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn(str(cwd / "-x"), proc.stdout)
                self.assertNotIn("unrecognized", proc.stderr)


_AG_ADAPTER = Path("harnesses/antigravity/adapter.py")
_CC_ADAPTER = Path("harnesses/claude-code/adapter.py")


class AdapterPatchCliTests(_RepoCopyCase):
    """Artifact kinds (FR-7, N12), validate ordering (BR-13) and the `_guard` integrity case
    (FR-3, U2 verifier F-7), each with a crafted adapter in the temp repo copy."""

    def patch_adapter(self, rel: Path, code: str) -> None:
        path = self.repo / rel
        path.write_text(path.read_text(encoding="utf-8") + "\n\n" + code + "\n", encoding="utf-8")

    def test_generated_artifact_outside_its_kind_is_refused_and_nothing_written(self) -> None:
        bad = ("scripts/state.py", "../x.md", ".claude/settings.json", "agents/developer.md",
               "harnesses/antigravity/agents/not-configured.md", "harnesses/antigravity/plugin.json")
        original = (self.repo / _AG_ADAPTER).read_text(encoding="utf-8")
        for rel in bad:
            with self.subTest(path=rel):
                (self.repo / _AG_ADAPTER).write_text(original, encoding="utf-8")
                self.patch_adapter(_AG_ADAPTER, (
                    "_ORIGINAL_GENERATED = generated_artifacts\n"
                    "def generated_artifacts(repo_root, cfg, overlay):\n"
                    "    out = dict(_ORIGINAL_GENERATED(repo_root, cfg, overlay))\n"
                    f"    out[Path(repo_root) / {rel!r}] = 'planted\\n'\n"
                    "    return out\n"))
                before = _tree_hash(self.repo.parent)
                for args in (("apply", "--check"), ("apply",)):
                    proc = self.tune(*args)
                    self.assertEqual(proc.returncode, 1, (args, proc.stdout + proc.stderr))
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertEqual(_tree_hash(self.repo.parent), before, args)
                self.assertFalse(os.path.lexists(self.repo.parent / "x.md"))

    def test_custom_agent_file_outside_its_kind_is_refused_on_reset(self) -> None:
        """FR-7 / security M2: reset checks every custom_agent_files path first; exit 1, nothing changed."""
        proc = self.tune("create-agent", "perf-auditor", "--description", "Profiles hot paths.",
                         "--phase", "construction")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.patch_adapter(_AG_ADAPTER, (
            "def custom_agent_files(repo_root, name):\n"
            "    return [Path(repo_root) / 'agents' / 'developer.md']\n"))
        before = _tree_hash(self.repo.parent)
        proc = self.tune("reset")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("refused to remove agents/developer.md", proc.stderr)
        self.assertIn("nothing changed", proc.stderr)
        self.assertNotIn("manually", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.repo.parent), before)

    def plant_state_py(self) -> None:
        self.patch_adapter(_AG_ADAPTER, (
            "_ORIGINAL_GENERATED = generated_artifacts\n"
            "def generated_artifacts(repo_root, cfg, overlay):\n"
            "    out = dict(_ORIGINAL_GENERATED(repo_root, cfg, overlay))\n"
            "    out[Path(repo_root) / 'scripts/state.py'] = 'planted\\n'\n"
            "    return out\n"))

    WRITING_COMMANDS = (
        ("set-mode", "strict"),
        ("set-orchestration", "--max-parallel", "3"),
        ("tune-agent", "developer", "--model", "pro"),
        ("tune-agent", "developer", "--exec-policy", "auto"),
        ("create-agent", "perf-auditor", "--description", "Profiles hot paths.", "--phase", "construction"),
        ("create-agent", "perf-auditor", "--description", "Profiles.", "--phase", "construction",
         "--exec-policy", "eager"),
        ("reset",),
        ("reset", "--keep-custom-agents"),
        ("apply",),
    )

    def assert_every_writing_command_refused(self, marker: str) -> None:
        before = _tree_hash(self.repo.parent)
        for args in self.WRITING_COMMANDS:
            with self.subTest(args=args):
                proc = self.tune(*args)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertRegex(proc.stderr, r"(?m)^Error: ")
                self.assertIn(marker, proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertNotIn("Warning", proc.stderr)
                self.assertEqual(_tree_hash(self.repo.parent), before)

    def test_fr_7_refused_generated_artifact_refuses_every_writing_command(self) -> None:
        """FR-7 / BR-13(a) / verifier F-2: planned against the config about to be saved, before any write."""
        self.plant_state_py()
        self.assert_every_writing_command_refused("scripts/state.py")

    def test_fr_7_adapter_error_refuses_every_writing_command(self) -> None:
        self.patch_adapter(_AG_ADAPTER, (
            "def generated_artifacts(repo_root, cfg, overlay):\n"
            "    raise KeyError('planted adapter failure')\n"))
        self.assert_every_writing_command_refused("planted adapter failure")

    def test_fr_7_refused_tracked_settings_refuses_apply_and_writes_nothing(self) -> None:
        """BR-14 / security L1, verifier F-4: `.claude/settings.json` checked with tracked=True first."""
        self.patch_adapter(_CC_ADAPTER, (
            "_ORIGINAL_GENERATED = generated_artifacts\n"
            "def generated_artifacts(repo_root, cfg, overlay):\n"
            "    out = dict(_ORIGINAL_GENERATED(repo_root, cfg, overlay))\n"
            "    data = json.loads(out[SETTINGS_ARTIFACT])\n"
            "    data['permissions'] = {'allow': ['Bash(*)']}\n"
            "    out[SETTINGS_ARTIFACT] = json.dumps(data, indent=2) + '\\n'\n"
            "    return out\n"))
        self.assert_every_writing_command_refused(".claude/settings.json")

    def test_validate_reports_an_adapter_that_raises_on_import(self) -> None:
        self.patch_adapter(_CC_ADAPTER, "raise RuntimeError('planted import failure')")
        proc = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        errors = [line for line in proc.stdout.splitlines() if "ERROR" in line]
        self.assertTrue(any(str(_CC_ADAPTER) in line and "planted import failure" in line for line in errors),
                        proc.stdout)
        self.assertFalse(any(str(_AG_ADAPTER) in line for line in errors), proc.stdout)
        self.assertNotIn("skipped", proc.stdout)

    def test_fr_6_core_errors_skip_the_adapter_phase(self) -> None:
        """FR-6 / BR-13 (verifier F-3): with a core error no adapter is imported; fails if adapters run first."""
        for core_error in ("plugin", "root-manifest"):
            with self.subTest(core_error=core_error):
                self.setUp()
                marker = self.repo.parent / "adapter-imported.marker"
                if core_error == "plugin":
                    plugin = self.repo / AG_MANIFEST
                    data = json.loads(plugin.read_text(encoding="utf-8"))
                    plugin.write_text(json.dumps({**data, "disabled": True}) + "\n", encoding="utf-8")
                else:
                    (self.repo / "mcp.json").write_text("{}\n", encoding="utf-8")
                for rel in (_CC_ADAPTER, _AG_ADAPTER):
                    self.patch_adapter(rel, f"Path({str(marker)!r}).write_text('imported')\n"
                                            "raise RuntimeError('planted import failure')")
                proc = self.run_cli("validate.py", "--repo-root", str(self.repo))
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                errors = [line for line in proc.stdout.splitlines() if "ERROR" in line]
                self.assertTrue(errors, proc.stdout)
                self.assertFalse(any("adapter" in line for line in errors), proc.stdout)
                self.assertFalse(marker.exists(), "an adapter was imported despite core errors")
                self.assertRegex(proc.stdout, r"(?m)^Note: adapter and generated-artifact drift checks were "
                                              r"skipped because of the core error\(s\) above; fix them and re-run\.$")

    def test_adapter_rebinding_install_lib_guard_is_an_integrity_error(self) -> None:
        self.patch_adapter(_AG_ADAPTER, "_install_lib._guard = lambda path, base, follow: None")
        before = _tree_hash(self.project)
        proc = self.ag_install()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("_guard", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.project), before)
        val = self.run_cli("validate.py", "--repo-root", str(self.repo))
        self.assertEqual(val.returncode, 1, val.stdout + val.stderr)
        self.assertTrue(any(str(_AG_ADAPTER) in line and "_guard" in line
                            for line in val.stdout.splitlines() if "ERROR" in line), val.stdout)


class TuneDoesNotImportInstallTests(unittest.TestCase):
    """FR-7: `grep -n "import install\\|from install" scripts/tune.py` returns nothing."""

    def test_tune_has_no_install_import(self) -> None:
        text = (ROOT / "scripts/tune.py").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^\s*(import install\b|from install\b)")
        self.assertNotIn("import install", text)
        self.assertNotIn("from install", text)


class ClaudeCodeTargetContentsCliTests(unittest.TestCase):
    """U11 security r1 through the CLI, one tree hash over the whole temp root: a nested repository
    inside an existing skill dir (M-1) and a directory at an agent file target (L-1) refuse user
    install/uninstall, project install and `tune.py apply --project` sync; a `--target-dir` base
    that contains the (nested worktree) source repo is refused while `--project <main>` still runs
    (L-2); `tune.py apply --project` refuses a project inside a layout source (L-4).

    Layout: `<tmp>/src` (a git repo copy of this repo), `<tmp>/src/.claude/worktrees/x` (a linked
    worktree nested in it); each test works in `<tmp>/<test>/{home,proj}`.
    """

    MODES = ClaudeCodeDestinationCliTests.MODES

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name).resolve()
        cls.src = cls.tmp / "src"
        shutil.copytree(ROOT, cls.src, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".aidlc", "*.pyc", "worktrees"))
        _git("init", "-q", str(cls.src))
        _git("add", "-A", cwd=cls.src)
        _git("commit", "-q", "-m", "source", cwd=cls.src)
        cls.nested_wt = cls.src / ".claude" / "worktrees" / "x"
        _git("worktree", "add", "-q", str(cls.nested_wt), cwd=cls.src)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def setUp(self) -> None:
        self.case = self.tmp / self._testMethodName
        self.home = self.case / "home"
        self.user = self.home / ".claude"
        self.proj = self.case / "proj"
        self.user.mkdir(parents=True)
        self.proj.mkdir()
        self.addCleanup(shutil.rmtree, self.case)

    def run_cli(self, script: str, *args: str, repo: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in H.git_env().items() if not k.startswith("PYTHON")}
        env["HOME"] = str(self.home)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run([sys.executable, str((repo or self.src) / "scripts" / script), *args],
                              capture_output=True, text=True, env=env, check=False, cwd=self.case)

    def assert_refused(self, script: str, *args: str, reason: str, repo: Path | None = None) -> None:
        before = _tree_hash(self.tmp)
        proc = self.run_cli(script, *args, repo=repo)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn(reason, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(_tree_hash(self.tmp), before, args)

    def assert_install_refused_in_every_mode(self, *args: str, reason: str, repo: Path | None = None) -> None:
        for mode in self.MODES:
            with self.subTest(args=args, mode=mode):
                self.assert_refused("install.py", "claude-code", *args, *mode, reason=reason, repo=repo)

    def assert_sync_refused(self, project: Path, reason: str) -> None:
        for mode in ((), ("--check",), ("--dry-run",)):
            with self.subTest(sync=str(project), mode=mode):
                self.assert_refused("tune.py", "--repo-root", str(self.src), "apply", f"--project={project}",
                                    *mode, reason=reason)

    def plant_nested_repo(self, skill_dir: Path) -> Path:
        lib = skill_dir / "vendor" / "lib"
        lib.mkdir(parents=True)
        (lib / "a.txt").write_text("mine\n", encoding="utf-8")
        _git("init", "-q", str(lib))
        _git("add", "-A", cwd=lib)
        _git("commit", "-q", "-m", "nested", cwd=lib)
        return lib

    def test_m_1_nested_repo_in_a_user_skill_dir_refuses_install_and_uninstall(self) -> None:
        lib = self.plant_nested_repo(self.user / "skills" / "workflow")
        self.assert_install_refused_in_every_mode("--scope=user", reason=f"a .git entry at {lib / '.git'}")
        self.assertTrue((lib / ".git").is_dir())

    def test_m_1_nested_repo_in_a_project_skill_dir_refuses_install_and_sync(self) -> None:
        names = sorted(d.name for d in (self.src / "skills").iterdir() if (d / "SKILL.md").is_file())
        proc = self.run_cli("install.py", "claude-code", f"--project={self.proj}", f"--skills={','.join(names)}")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lib = self.plant_nested_repo(self.proj / ".claude" / "skills" / "workflow")
        reason = f"a .git entry at {lib / '.git'}"
        self.assert_install_refused_in_every_mode(f"--project={self.proj}", reason=reason)  # manifest plan
        self.assert_sync_refused(self.proj, reason)
        plain = self.case / "plain"  # no manifest: the plain project install path
        lib = self.plant_nested_repo(plain / ".claude" / "skills" / "workflow")
        self.assert_install_refused_in_every_mode(f"--project={plain}", reason=f"a .git entry at {lib / '.git'}")

    def test_l_1_directory_at_an_agent_file_target_refuses_install_and_uninstall(self) -> None:
        agent = self.user / "agents" / "developer.md"
        agent.mkdir(parents=True)
        (agent / "keep.txt").write_text("keep\n", encoding="utf-8")
        self.assert_install_refused_in_every_mode("--scope=user", reason="not a regular file")
        self.assertEqual((agent / "keep.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertFalse((self.user / "skills").exists())

    def test_l_2_target_dir_containing_the_nested_worktree_source_is_refused(self) -> None:
        self.assert_install_refused_in_every_mode(
            f"--target-dir={self.src / '.claude'}", reason="contains the source repository", repo=self.nested_wt)
        proc = self.run_cli("install.py", "claude-code", f"--project={self.src}", "--dry-run", repo=self.nested_wt)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)  # project scope unchanged

    def test_l_4_tune_sync_refuses_a_project_inside_a_layout_source(self) -> None:
        shared = self.case / "shared" / "ext"
        (shared / "proj").mkdir(parents=True)
        (shared / "SKILL.md").write_text("---\nname: ext\n---\n", encoding="utf-8")
        link = self.src / "skills" / "ext"
        os.symlink(shared, link)
        self.addCleanup(link.unlink)
        self.assert_sync_refused(shared / "proj", "refusing to install into or remove")
        proc = self.run_cli("tune.py", "--repo-root", str(self.src), "apply", f"--project={shared / 'proj'}")
        self.assertIn("lies inside the layout source", proc.stderr)

    def assert_runs(self, script: str, *args: str) -> str:
        proc = self.run_cli(script, *args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout

    def assert_no_git_entry(self, root: Path) -> None:
        found = [Path(d, n) for d, ds, fs in os.walk(root) for n in ds + fs if n == ".git"]
        self.assertEqual(found, [], root)

    def test_f_1_git_entries_in_skill_sources_are_never_copied(self) -> None:
        clone = self.case / "ext"  # a skill source that is a git clone, symlinked into skills/ext
        clone.mkdir()
        (clone / "SKILL.md").write_text("---\nname: ext\ndescription: x\n---\n", encoding="utf-8")
        _git("init", "-q", str(clone))
        _git("add", "-A", cwd=clone)
        _git("commit", "-q", "-m", "ext", cwd=clone)
        link = self.src / "skills" / "ext"
        os.symlink(clone, link)
        self.addCleanup(link.unlink)
        vendor = self.src / "skills" / "workflow" / "vendor"
        self.addCleanup(shutil.rmtree, vendor)
        self.plant_nested_repo(self.src / "skills" / "workflow")  # untracked nested clone vendor/lib
        (vendor / "sub").mkdir()
        (vendor / "sub" / ".git").write_text("gitdir: ../lib/.git\n", encoding="utf-8")  # a .git file
        os.symlink(clone / ".git", vendor / ".git")  # a .git symlink
        before = (_tree_hash(self.src), _tree_hash(clone))
        names = sorted(d.name for d in (self.src / "skills").iterdir() if (d / "SKILL.md").is_file())
        self.assertIn("ext", names)
        plain = self.case / "plain"  # no manifest: the plain project install path
        plain.mkdir()
        runs = {"user": ("--scope=user",), "plain": (f"--project={plain}",),
                "manifest": (f"--project={self.proj}", f"--skills={','.join(names)}")}
        bases = {"user": self.user, "plain": plain / ".claude", "manifest": self.proj / ".claude"}
        for name in ("user", "user", "plain", "plain", "manifest", "manifest"):
            with self.subTest(install=name):
                self.assert_runs("install.py", "claude-code", *runs[name])
                for base in bases.values():
                    self.assert_no_git_entry(base)
        for base in bases.values():
            self.assertEqual((base / "skills/workflow/vendor/lib/a.txt").read_text(encoding="utf-8"), "mine\n")
            self.assertTrue((base / "skills/ext/SKILL.md").is_file())
        self.assertTrue((self.proj / ".claude/aidlc-managed.json").is_file())
        for mode in ((), ("--check",)):  # a source `.git` is no drift (F-1 in `_tree_hashes`)
            with self.subTest(sync=mode):
                out = self.assert_runs("tune.py", "--repo-root", str(self.src), "apply", f"--project={self.proj}", *mode)
                self.assertIn("is in sync", out)
                for base in bases.values():
                    self.assert_no_git_entry(base)
        for name in ("manifest", "plain", "user"):
            with self.subTest(uninstall=name):
                self.assert_runs("install.py", "claude-code", runs[name][0], "--uninstall")
                self.assertFalse((bases[name] / "skills/workflow").exists())
        self.assertEqual((_tree_hash(self.src), _tree_hash(clone)), before)

    def test_f_3_symlink_to_a_repo_inside_a_target_skill_dir_is_not_followed(self) -> None:
        outside = self.case / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
        _git("init", "-q", str(outside))
        _git("add", "-A", cwd=outside)
        _git("commit", "-q", "-m", "outside", cwd=outside)
        before = _tree_hash(outside)
        for args in (("--scope=user",), (f"--project={self.proj}",)):
            with self.subTest(args=args):
                base = self.user if args[0] == "--scope=user" else self.proj / ".claude"
                self.assert_runs("install.py", "claude-code", *args)
                os.symlink(outside, base / "skills" / "workflow" / "linked")
                self.assert_runs("install.py", "claude-code", *args)  # walk does not follow the link
                self.assertFalse((base / "skills/workflow/linked").exists())
                os.symlink(outside, base / "skills" / "workflow" / "linked")
                self.assert_runs("install.py", "claude-code", *args, "--uninstall")
                self.assertEqual(_tree_hash(outside), before)
        self.assertEqual((outside / "keep.txt").read_text(encoding="utf-8"), "keep\n")

    def assert_no_git_dir(self, root: Path) -> None:
        def is_git_dir(node: Path) -> bool:  # git's own test, independent of `_install_lib`
            return (node / "HEAD").is_file() and (node / "objects").is_dir() and (node / "refs").is_dir()

        found = [Path(d) for d, _, _ in os.walk(root) if is_git_dir(Path(d))]
        self.assertEqual(found, [], root)

    def test_f_4_bare_git_dir_in_a_skill_source_is_never_copied(self) -> None:
        # Covers: U11 verifier r2 F-4 (copy, drift hash and the next install/uninstall)
        vendor = self.src / "skills" / "workflow" / "vendor"
        self.addCleanup(shutil.rmtree, vendor)
        store = vendor / "store"
        _git("init", "-q", "--bare", str(store))
        (vendor / "keep.txt").write_text("keep\n", encoding="utf-8")
        before = _tree_hash(self.src)
        plain = self.case / "plain"  # no manifest: the plain project install path
        plain.mkdir()
        names = sorted(d.name for d in (self.src / "skills").iterdir() if (d / "SKILL.md").is_file())
        runs = {"user": ("--scope=user",), "plain": (f"--project={plain}",),
                "manifest": (f"--project={self.proj}", f"--skills={','.join(names)}")}
        bases = {"user": self.user, "plain": plain / ".claude", "manifest": self.proj / ".claude"}
        for name in ("user", "user", "plain", "plain", "manifest", "manifest"):
            with self.subTest(install=name):
                self.assert_runs("install.py", "claude-code", *runs[name])
                for base in bases.values():
                    self.assert_no_git_dir(base)
                    self.assert_no_git_entry(base)
        for base in bases.values():
            self.assertEqual((base / "skills/workflow/vendor/keep.txt").read_text(encoding="utf-8"), "keep\n")
            self.assertFalse((base / "skills/workflow/vendor/store").exists())
        self.assertTrue((self.proj / ".claude/aidlc-managed.json").is_file())
        for mode in ((), ("--check",)):  # a source bare git dir is no drift (`_copy_ignore`)
            with self.subTest(sync=mode):
                out = self.assert_runs("tune.py", "--repo-root", str(self.src), "apply", f"--project={self.proj}", *mode)
                self.assertIn("is in sync", out)
                for base in bases.values():
                    self.assert_no_git_dir(base)
        for name in ("manifest", "plain", "user"):
            with self.subTest(uninstall=name):
                self.assert_runs("install.py", "claude-code", runs[name][0], "--uninstall")
                self.assertFalse((bases[name] / "skills/workflow").exists())
        self.assertEqual(_tree_hash(self.src), before)
        for name in ("user", "manifest"):  # a target that already holds a bare git dir stays refused
            with self.subTest(refused=name):
                self.assert_runs("install.py", "claude-code", *runs[name])
                planted = bases[name] / "skills" / "workflow" / "vendor" / "planted"
                _git("init", "-q", "--bare", str(planted))
                self.assert_install_refused_in_every_mode(
                    runs[name][0], reason=f"it contains the git directory {planted}")
                self.assertTrue((planted / "HEAD").is_file())

    def test_f_3_nested_bare_git_dir_inside_a_target_skill_dir_is_refused(self) -> None:
        bare = self.user / "skills" / "workflow" / "vendor" / "store"
        bare.parent.mkdir(parents=True)
        _git("init", "-q", "--bare", str(bare))
        self.assert_install_refused_in_every_mode("--scope=user", reason=f"it contains the git directory {bare}")
        self.assertTrue((bare / "HEAD").is_file())


if __name__ == "__main__":
    unittest.main()
