"""U6 core cut-over: install, tune and validate dispatch through the harness adapters.

Every CLI run works on a temp copy of the repo with a temp HOME and a temp project; the real
repository, ~/.claude and ~/.gemini are never written.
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
