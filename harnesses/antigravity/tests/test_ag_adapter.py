"""Antigravity adapter tests (U5: BR-3, BR-7, BR-11, BR-12, BR-14, FR-4, FR-8, NFR-5, NFR-6).

Run in a child process by core (`tests/test_harness_suites.py`) or directly:
    python3 -m unittest discover -s harnesses/antigravity/tests -t .

Every install runs on a temp copy of the repo (named `agent-skills`, with `plugin.json` and
`hooks.json` moved under `harnesses/antigravity/` as in U6) and is compared with today's
`install.py antigravity` output of an unmoved temp copy. Temp dirs only.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _harness  # noqa: E402

PLUGIN = "agent-skills"
HARNESS_FILES = ("plugin.json", "hooks.json")
LINK_LINE = f"Antigravity link: [AI-DLC Agent Skills](customization://{PLUGIN})"


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    return env


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, env=_git_env()
    ).stdout


def _copy_tree(dst: Path) -> None:
    """Tracked + untracked-not-ignored files of the repo (symlinks recreated, never followed)."""
    listing = _git(REPO, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for rel in sorted({p for p in os.fsdecode(listing).split("\0") if p}):
        src, out = REPO / rel, dst / rel
        if not os.path.lexists(src):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        if os.path.islink(src):
            os.symlink(os.readlink(src), out)
        else:
            shutil.copy2(src, out)


def tree_hash(root: Path) -> str:
    """sha256 over every dir path, file bytes and symlink target (os.readlink) under `root`."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        h.update(b"D" + os.fsencode(rel_dir) + b"\0")
        for name in sorted(dirnames + filenames):
            path = os.path.join(dirpath, name)
            rel = os.fsencode(os.path.join(rel_dir, name))
            if os.path.islink(path):
                h.update(b"L" + rel + b"\0" + os.fsencode(os.readlink(path)) + b"\0")
            elif os.path.isfile(path):
                with open(path, "rb") as f:
                    h.update(b"F" + rel + b"\0" + hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def manifest(root: Path) -> dict[str, tuple[str, str]]:
    """relpath -> ("file", sha256) | ("symlink", target) for everything under `root`."""
    out: dict[str, tuple[str, str]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            path = Path(dirpath, name)
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ("symlink", os.readlink(path))
            elif path.is_file():
                out[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
    return out


def setUpModule() -> None:
    global TMP, ROOT, BASE, BASE_OUT, ADAPTER, CFG, OVERLAY
    TMP = Path(tempfile.mkdtemp(prefix="ag-adapter-")).resolve()
    ROOT = TMP / "repo" / PLUGIN  # parent named agent-skills holds the repo (N1 case)
    BASE = TMP / "base" / "repo"
    for dst in (ROOT, BASE):
        dst.mkdir(parents=True)
        _copy_tree(dst)
    _git(ROOT, "init", "-q")
    for name in HARNESS_FILES:
        os.replace(ROOT / name, ROOT / "harnesses" / "antigravity" / name)
    _git(ROOT, "add", "-A", "-f")
    # Today's output (before the cutover): install.py antigravity on the unmoved copy.
    BASE_OUT = TMP / "base-out"
    subprocess.run(
        [sys.executable, str(BASE / "scripts" / "install.py"), "antigravity",
         "--target-dir", str(BASE_OUT)],
        check=True, capture_output=True, env={**_git_env(), "HOME": str(TMP / "base-home")},
    )
    ADAPTER = _harness.load_adapter(ROOT, "antigravity")
    CFG = json.loads((ROOT / "config" / "config.json").read_text(encoding="utf-8"))
    OVERLAY = _harness.load_overlay(ROOT, "antigravity", cfg=CFG)


def tearDownModule() -> None:
    shutil.rmtree(TMP, ignore_errors=True)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="case-", dir=TMP))
        self.target = self.work / "plugins"
        self.dst = self.target / PLUGIN

    def install(self, **kw):
        fields = {"repo_root": ROOT, "scope": "user", "target_dir": self.target,
                  "overlay": OVERLAY, "cfg": CFG}
        fields.update(kw)
        return ADAPTER.install(_harness.InstallRequest(**fields))


class ModuleContractTest(unittest.TestCase):
    def test_identity(self) -> None:
        self.assertEqual(ADAPTER.NAME, "antigravity")
        self.assertEqual(ADAPTER.LABEL, "Antigravity")
        self.assertEqual(ADAPTER.CLI_FEATURES, frozenset())

    def test_adapter_source_names_no_other_harness_and_no_overlay_file(self) -> None:
        # BR-3 / NFR-5 / FR-18 (A) smoke check; the core static test is authoritative.
        text = (REPO / "harnesses" / "antigravity" / "adapter.py").read_text(encoding="utf-8")
        for needle in ("claude-code", "gate_guard.py", "overlay.json", "load_adapter", "sys.path",
                       "importlib", "__import__"):
            self.assertFalse(needle in text, f"adapter.py mentions {needle!r}")


class OverlayTest(unittest.TestCase):
    """BR-7, BR-11, FR-8: overlays validate; runtime values equal today's config values."""

    def _expected(self, cfg_file: str) -> dict:
        cfg = json.loads((REPO / "config" / cfg_file).read_text(encoding="utf-8"))
        return {n: {k: a[k] for k in ("commandExecutionPolicy", "inheritMcp", "inheritCustomizations")}
                for n, a in cfg["agents"].items()}

    def test_overlays_valid_and_match_config(self) -> None:
        for defaults, cfg_file in ((False, "config.json"), (True, "defaults.json")):
            with self.subTest(defaults=defaults):
                data = _harness.load_overlay(REPO, "antigravity", defaults=defaults)
                self.assertEqual(_harness.thaw(data["agent_runtime"]["agents"]), self._expected(cfg_file))
                tier_map = _harness.thaw(data["models"]["tier_map"])
                self.assertEqual(tier_map, {t: t for t in ("inherit", "flash_lite", "flash", "pro")})
                self.assertNotIn("hooks", data)

    def test_overlay_defaults_equal_overlay(self) -> None:
        a = json.loads((REPO / "harnesses/antigravity/overlay.json").read_text(encoding="utf-8"))
        b = json.loads((REPO / "harnesses/antigravity/overlay.defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(a, b)


class RenderTest(unittest.TestCase):
    """ADR-007: generated agents equal today's agents/*.md; runtime comes from the overlay."""

    def test_render_agent_equals_core_agents(self) -> None:
        for name in CFG["agents"]:
            with self.subTest(agent=name):
                today = (REPO / "agents" / f"{name}.md").read_text(encoding="utf-8")
                self.assertEqual(ADAPTER.render_agent(ROOT, name, CFG, OVERLAY), today)

    def test_committed_generated_agents_byte_equal(self) -> None:
        gen = REPO / "harnesses" / "antigravity" / "agents"
        self.assertEqual(sorted(p.name for p in gen.iterdir()), sorted(f"{n}.md" for n in CFG["agents"]))
        for name in CFG["agents"]:
            with self.subTest(agent=name):
                self.assertEqual((gen / f"{name}.md").read_bytes(), (REPO / "agents" / f"{name}.md").read_bytes())

    def test_missing_runtime_entry_raises(self) -> None:
        data = _harness.thaw(OVERLAY)
        del data["agent_runtime"]["agents"]["developer"]
        with self.assertRaises(ValueError):
            ADAPTER.render_agent(ROOT, "developer", CFG, data)

    def test_overlay_runtime_and_model_are_rendered(self) -> None:
        data = _harness.thaw(OVERLAY)
        data["agent_runtime"]["agents"]["developer"]["commandExecutionPolicy"] = "auto"
        data["agent_runtime"]["agents"]["developer"]["inheritMcp"] = False
        data["models"]["agents"]["developer"] = "pro"
        text = ADAPTER.render_agent(ROOT, "developer", CFG, data)
        self.assertIn("\ncommandExecutionPolicy: auto\n", text)
        self.assertIn("\ninheritMcp: false\n", text)
        self.assertIn("\nmodel: pro\n", text)
        self.assertIn("- **Execution Policy**: `auto`", text)

    def test_overlay_tool_removal_applies(self) -> None:
        data = _harness.thaw(OVERLAY)
        data["tools"]["agents"]["developer"] = {"remove": ["search_web"]}
        text = ADAPTER.render_agent(ROOT, "developer", CFG, data)
        self.assertNotIn("  - search_web\n", text.split("---", 2)[1])

    def test_generated_artifacts_paths_allowed_and_values_rendered(self) -> None:
        arts = ADAPTER.generated_artifacts(ROOT, CFG, OVERLAY)
        expected = {ROOT / "harnesses" / "antigravity" / "agents" / f"{n}.md" for n in CFG["agents"]}
        self.assertEqual({Path(p) if Path(p).is_absolute() else ROOT / p for p in arts}, expected)
        for path, value in arts.items():
            _harness.check_artifact_path(ROOT, "antigravity", Path(path), CFG["agents"], value=value)
            self.assertEqual(value, (ROOT / path).read_text(encoding="utf-8"))

    def test_custom_agent_files(self) -> None:
        files = ADAPTER.custom_agent_files(ROOT, "my-agent")
        self.assertEqual([ROOT / p for p in files], [ROOT / "harnesses/antigravity/agents/my-agent.md"])
        for path in files:
            _harness.check_artifact_path(ROOT, "antigravity", Path(path), {"my-agent"}, kind="custom_agent")
        with self.assertRaises(ValueError):
            ADAPTER.custom_agent_files(ROOT, "../x")


class LayoutTest(unittest.TestCase):
    def test_plugin_layout(self) -> None:
        import _install_lib

        layout = ADAPTER.plugin_layout(ROOT)
        names = [d for d, _ in layout]
        self.assertEqual(names, sorted(names))
        src = dict(layout)
        hdir = ROOT / "harnesses" / "antigravity"
        self.assertEqual(src["plugin.json"], hdir / "plugin.json")
        self.assertEqual(src["hooks.json"], hdir / "hooks.json")
        self.assertEqual(src["agents"], hdir / "agents")
        self.assertEqual(set(names), set(_install_lib.pass_through_entries(ROOT)) | {"agents", "hooks.json", "plugin.json"})
        for bad in ("harnesses", ".agents", ".claude", "CLAUDE.md", "tests", ".git"):
            self.assertNotIn(bad, names)


class CopyInstallTest(_Base):
    """FR-4 / N9: copy output equals today's output (minus the excluded harnesses/ dir)."""

    def test_copy_equals_today(self) -> None:
        lines = self.install(method="copy")
        self.assertEqual(lines, [f"copy: {self.dst}", LINK_LINE])
        new = manifest(self.dst)
        base = {k: v for k, v in manifest(BASE_OUT / PLUGIN).items()
                if k != "harnesses" and not k.startswith("harnesses/")}
        self.assertEqual(set(new), set(base))
        self.assertEqual(new, base)
        self.assertFalse(self.dst.is_symlink())
        for loaded in ("plugin.json", "hooks.json", "agents/developer.md", "skills", "rules", "assets"):
            self.assertTrue((self.dst / loaded).exists(), loaded)
        self.assertFalse((self.dst / "harnesses").exists())
        self.assertFalse((self.dst / ".agents").exists())
        hooks = json.loads((self.dst / "hooks.json").read_text(encoding="utf-8"))
        cmd = hooks["gate-guard"]["SessionStart"][0]["command"].split()[1]
        self.assertTrue((self.dst / cmd).is_file())

    def test_untracked_env_not_copied(self) -> None:
        for rel in (".env", "config/.env"):
            (ROOT / rel).write_text("SECRET=1\n", encoding="utf-8")
            self.addCleanup((ROOT / rel).unlink)
        self.install(method="copy")
        self.assertFalse((self.dst / ".env").exists())
        self.assertFalse((self.dst / "config" / ".env").exists())
        self.assertTrue((self.dst / "config" / "config.json").is_file())

    def test_outside_source_symlink_refused_before_any_write(self) -> None:
        outside = self.work / "outside"
        outside.mkdir()
        link = ROOT / "docs" / "evil"
        os.symlink(outside, link)
        self.addCleanup(link.unlink)
        _git(ROOT, "add", "docs/evil")
        self.addCleanup(_git, ROOT, "rm", "-q", "--cached", "docs/evil")
        with self.assertRaises(ValueError):
            self.install(method="copy")
        self.assertFalse(os.path.lexists(self.dst))

    def test_scopes_and_destination_name(self) -> None:
        proj = self.work / "proj"
        proj.mkdir()
        lines = self.install(scope="project", project=proj, target_dir=None, method="copy")
        self.assertEqual(lines[0], f"copy: {proj / '.agents' / 'plugins' / PLUGIN}")
        home = self.work / "home"
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            lines = self.install(scope="user", target_dir=None, dry_run=True)
        self.assertEqual(lines[0], f"[dry-run] copy {ROOT} -> {home / '.gemini/config/plugins' / PLUGIN}")
        with self.assertRaisesRegex(ValueError, "--project is required"):
            self.install(scope="project", project=None, target_dir=None)


class InterruptedInstallTest(_Base):
    """D14: plugin.json is written first, so an interrupted install can be re-run."""

    def test_interrupted_copy_is_reusable(self) -> None:
        import _install_lib

        real = _install_lib.copy_plugin_entry
        calls: list[str] = []

        def flaky(src, dst, repo_root, tracked):
            calls.append(dst.name)
            if len(calls) > 1:
                raise OSError("interrupted")
            return real(src, dst, repo_root, tracked)

        with mock.patch.object(_install_lib, "copy_plugin_entry", flaky), self.assertRaises(OSError):
            self.install(method="copy")
        self.assertEqual(calls[0], "plugin.json")
        self.assertEqual(os.listdir(self.dst), ["plugin.json"])
        self.assertEqual(self.install(method="copy")[0], f"copy: {self.dst}")
        self.assertTrue((self.dst / "skills").is_dir())


class SymlinkInstallTest(_Base):
    def test_symlink_dir_of_symlinks(self) -> None:
        lines = self.install(method="symlink")
        self.assertEqual(lines, [f"symlink: {self.dst}", LINK_LINE])
        self.assertTrue(self.dst.is_dir() and not self.dst.is_symlink())
        layout = dict(ADAPTER.plugin_layout(ROOT))
        self.assertEqual(sorted(os.listdir(self.dst)), sorted(layout))
        for name, src in layout.items():
            entry = self.dst / name
            self.assertTrue(entry.is_symlink(), name)
            self.assertTrue(os.path.isabs(os.readlink(entry)))
            self.assertEqual(entry.resolve(), src.resolve())
        self.assertTrue((self.dst / "scripts" / "hooks" / "gate_guard.py").is_file())

    def test_symlink_reinstall_copy_over_and_uninstall(self) -> None:
        before = tree_hash(ROOT)
        self.install(method="symlink")
        self.install(method="symlink")
        self.assertTrue((self.dst / "plugin.json").is_symlink())
        self.install(method="copy")
        self.assertFalse((self.dst / "plugin.json").is_symlink())
        self.install(method="symlink")
        self.assertEqual(self.install(uninstall=True), [f"removed: {self.dst}"])
        self.assertFalse(os.path.lexists(self.dst))
        self.assertEqual(tree_hash(ROOT), before)


class DryRunAndUninstallTest(_Base):
    def test_dry_run_writes_nothing(self) -> None:
        for method in ("copy", "symlink"):
            lines = self.install(method=method, dry_run=True)
            self.assertEqual(lines, [f"[dry-run] {method} {ROOT} -> {self.dst}", LINK_LINE])
        self.assertFalse(self.target.exists())

    def test_uninstall(self) -> None:
        self.assertEqual(self.install(uninstall=True), [f"not installed: {self.dst}"])
        self.install(method="copy")
        self.assertEqual(self.install(uninstall=True, dry_run=True), [f"[dry-run] remove {self.dst}"])
        self.assertTrue(self.dst.is_dir())
        self.assertEqual(self.install(uninstall=True), [f"removed: {self.dst}"])
        self.assertFalse(self.dst.exists())


class DestinationSafetyTest(_Base):
    """BR-12 / H4 / N1 / D14 / D15 / U3 verifier F-3."""

    def test_legacy_whole_repo_symlink_reinstall(self) -> None:
        for method in ("copy", "symlink"):
            with self.subTest(method=method):
                self.target.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(self.dst):
                    self.install(uninstall=True)
                os.symlink(ROOT, self.dst)
                before = tree_hash(ROOT)
                self.install(method=method)
                self.assertEqual(tree_hash(ROOT), before)
                self.assertTrue(self.dst.is_dir() and not self.dst.is_symlink())
                self.assertTrue((self.dst / "plugin.json").exists())

    def test_parent_named_agent_skills_refused_in_all_modes(self) -> None:
        self.assertEqual(ROOT.name, PLUGIN)
        before = tree_hash(ROOT)
        modes = ({"method": "copy"}, {"method": "symlink"}, {"uninstall": True}, {"dry_run": True})
        for kw in modes:
            with self.subTest(**kw), self.assertRaises(ValueError):
                self.install(target_dir=ROOT.parent, **kw)
            self.assertEqual(tree_hash(ROOT), before)

    def test_dangling_symlink_destination_only_unlinked(self) -> None:
        self.target.mkdir(parents=True)
        missing = self.work / "gone"
        os.symlink(missing, self.dst)
        self.install(method="copy")
        self.assertTrue(self.dst.is_dir() and not self.dst.is_symlink())
        self.assertFalse(os.path.lexists(missing))
        os.replace(self.dst, self.work / "moved")
        os.symlink(missing, self.dst)
        self.assertEqual(self.install(uninstall=True), [f"removed: {self.dst}"])
        self.assertFalse(os.path.lexists(self.dst))

    def test_symlink_to_file_destination_only_unlinked(self) -> None:
        self.target.mkdir(parents=True)
        victim = self.work / "victim.txt"
        victim.write_bytes(b"keep me\n")
        for kw in ({"method": "copy"}, {"method": "symlink"}, {"uninstall": True}):
            with self.subTest(**kw):
                if os.path.lexists(self.dst):
                    self.install(uninstall=True)
                os.symlink(victim, self.dst)
                self.install(**kw)
                self.assertEqual(victim.read_bytes(), b"keep me\n")
                self.assertFalse(self.dst.is_symlink())

    def test_regular_file_and_foreign_dir_refused(self) -> None:
        self.target.mkdir(parents=True)
        self.dst.write_bytes(b"x")
        for kw in ({"method": "copy"}, {"uninstall": True}, {"dry_run": True}):
            with self.subTest(file=kw), self.assertRaises(ValueError):
                self.install(**kw)
        self.assertEqual(self.dst.read_bytes(), b"x")
        self.dst.unlink()
        self.dst.mkdir()
        (self.dst / "mine.txt").write_text("user data", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.install(method="copy")
        self.assertTrue((self.dst / "mine.txt").is_file())

    def test_target_inside_layout_source_refused(self) -> None:
        before = tree_hash(ROOT)
        for target in (ROOT / "skills", ROOT / "tests", ROOT / "harnesses" / "antigravity" / "agents"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.install(target_dir=target, method="copy")
        self.assertEqual(tree_hash(ROOT), before)

    def test_self_install_under_dot_agents_allowed(self) -> None:
        before = tree_hash(ROOT)
        dst = ROOT / ".agents" / "plugins" / PLUGIN
        self.addCleanup(shutil.rmtree, ROOT / ".agents", True)
        self.install(scope="project", project=ROOT, target_dir=None, method="copy")
        self.assertTrue((dst / "plugin.json").is_file())
        self.install(scope="project", project=ROOT, target_dir=None, uninstall=True)
        shutil.rmtree(ROOT / ".agents")
        self.assertEqual(tree_hash(ROOT), before)


class ValidateTest(unittest.TestCase):
    """The remaining plugin.json checks (logo resolved via plugin_layout, prompts, brand)."""

    class Report:
        def __init__(self) -> None:
            self.findings: list[tuple[str, str, str]] = []

        def error(self, file: str, message: str) -> None:
            self.findings.append(("error", file, message))

        def warning(self, file: str, message: str) -> None:
            self.findings.append(("warning", file, message))

    def _run(self, patch: dict | None) -> list[tuple[str, str, str]]:
        path = ROOT / "harnesses" / "antigravity" / "plugin.json"
        original = path.read_bytes()
        if patch is not None:
            data = json.loads(original)
            data.update(patch)
            path.write_text(json.dumps(data), encoding="utf-8")
        try:
            report = self.Report()
            ADAPTER.validate(ROOT, CFG, OVERLAY, report)
            return report.findings
        finally:
            path.write_bytes(original)

    def test_clean(self) -> None:
        self.assertEqual(self._run(None), [])

    def test_logo_errors(self) -> None:
        for logo in ("assets/missing.svg", "/etc/passwd", "https://x/y.svg", "../x.svg",
                     "harnesses/antigravity/plugin.json", "tests/test_repo.py", "assets", 3):
            with self.subTest(logo=logo):
                findings = self._run({"logo": logo})
                self.assertTrue(any(f[0] == "error" and "logo" in f[2].lower() for f in findings), findings)

    def test_prompts_and_brand(self) -> None:
        self.assertTrue(any(f[0] == "error" for f in self._run({"suggestedPrompts": ["a", "b", "c", "d"]})))
        self.assertTrue(any(f[0] == "error" for f in self._run({"suggestedPrompts": [" "]})))
        self.assertTrue(any(f[0] == "warning" for f in self._run({"displayName": "Gemini Skills"})))

    def test_missing_or_invalid_manifest(self) -> None:
        path = ROOT / "harnesses" / "antigravity" / "plugin.json"
        original = path.read_bytes()
        try:
            path.write_text("{", encoding="utf-8")
            report = self.Report()
            ADAPTER.validate(ROOT, CFG, OVERLAY, report)
            self.assertTrue(any(f[0] == "error" for f in report.findings))
            path.unlink()
            report = self.Report()
            ADAPTER.validate(ROOT, CFG, OVERLAY, report)
            self.assertTrue(any(f[0] == "error" for f in report.findings))
        finally:
            path.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
