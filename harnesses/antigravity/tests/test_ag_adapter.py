"""Antigravity adapter tests (U5: BR-3, BR-7, BR-11, BR-12, BR-14, FR-4, FR-8, NFR-5, NFR-6).

Run in a child process by core (`tests/test_harness_suites.py`) or directly:
    python3 -m unittest discover -s harnesses/antigravity/tests -t harnesses/antigravity/tests

Every install runs on a temp copy of the repo (named `agent-skills`; `plugin.json` and
`hooks.json` are moved under `harnesses/antigravity/` only while they are still at the root, so
the suite holds before and after the U6 cutover). "Today" never comes from live files: loaded
paths are compared with the golden `harnesses/antigravity/install-golden.json` (normalised),
and unchanged agent bytes also with `git archive PHASE1_BASE` when that commit is present (a shallow
CI clone has only the golden, which is always asserted). Temp dirs only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _harness  # noqa: E402
import _install_lib  # noqa: E402
import check_install_parity as parity  # noqa: E402

PLUGIN = "agent-skills"
PHASE1_BASE = "5e3f3386675c5f232d5f78b95ddbf91105f893f1"
GOLDEN_CMD = "antigravity-project"
GOLDEN_PREFIX = parity.PLUGIN_ROOTS[GOLDEN_CMD]
HDIR_REL = Path("harnesses") / "antigravity"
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


def _copy_tree(dst: Path, src_repo: Path = REPO) -> None:
    """Tracked + untracked-not-ignored files of the repo (symlinks recreated, never followed).

    Only regular files and symlinks are copied. Directory entries (untracked nested repos such
    as `.claude/worktrees/*`, listed as `dir/`, and gitlinks) are skipped, never recursed into.
    """
    listing = _git(src_repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for rel in sorted({p for p in os.fsdecode(listing).split("\0") if p}):
        src, out = src_repo / rel, dst / rel
        if not os.path.lexists(src) or (os.path.isdir(src) and not os.path.islink(src)):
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


def golden_manifest(plugin_dir: Path, roots: dict[str, str]) -> dict[str, dict]:
    """Golden-keyed (`<PROJECT>/.agents/plugins/agent-skills/<rel>`), normalised manifest."""
    out: dict[str, dict] = {}
    for rel, (kind, _value) in manifest(plugin_dir).items():
        path = plugin_dir / rel
        if kind == "symlink":
            target = parity.normalise(os.fsencode(os.readlink(path)), roots)
            out[GOLDEN_PREFIX + rel] = {"type": "symlink", "target": os.fsdecode(target)}
        else:
            out[GOLDEN_PREFIX + rel] = parity.file_entry(path.read_bytes(), roots)
    return out


def _extract_phase1() -> Path | None:
    """`git archive PHASE1_BASE` extracted under TMP; None when the commit is absent (shallow)."""
    proc = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", PHASE1_BASE],
                          capture_output=True, env=_git_env())
    if proc.returncode != 0:
        return None
    dst = TMP / "phase1" / "repo"
    dst.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        tar.extractall(dst, filter="data")
    return dst


def golden_agent_entry(name: str) -> dict:
    return GOLDEN["commands"][GOLDEN_CMD]["files"][f"{GOLDEN_PREFIX}agents/{name}.md"]


def setUpModule() -> None:
    global TMP, ROOT, PHASE1, GOLDEN, ADAPTER, CFG, OVERLAY
    TMP = Path(tempfile.mkdtemp(prefix="ag-adapter-")).resolve()
    ROOT = TMP / "repo" / PLUGIN  # parent named agent-skills holds the repo (N1 case)
    ROOT.mkdir(parents=True)
    _copy_tree(ROOT)
    _git(ROOT, "init", "-q")
    for name in HARNESS_FILES:  # pre-U6 tree only; after the cutover they are already there
        if os.path.lexists(ROOT / name):
            os.replace(ROOT / name, ROOT / HDIR_REL / name)
    _git(ROOT, "add", "-A", "-f")
    GOLDEN = json.loads((REPO / HDIR_REL / "install-golden.json").read_text(encoding="utf-8"))
    PHASE1 = _extract_phase1()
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


class CopyTreeHelperTest(unittest.TestCase):
    """FR-20: the repo copy helper skips nested repositories (e.g. untracked git worktrees)."""

    def test_fr_20_copy_tree_skips_nested_repositories(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="copy-tree-")).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        src, dst = base / "src", base / "dst"
        (src / "pkg").mkdir(parents=True)
        _git(src, "init", "-q")
        (src / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        (src / "pkg" / "tracked.txt").write_text("tracked\n", encoding="utf-8")
        _git(src, "add", ".gitignore", "pkg/tracked.txt")
        (src / "untracked.txt").write_text("untracked\n", encoding="utf-8")
        (src / "ignored.txt").write_text("ignored\n", encoding="utf-8")
        os.symlink("pkg/tracked.txt", src / "link.txt")
        nested = src / "worktrees" / "agent-x"  # an untracked nested repo, like .claude/worktrees/*
        nested.mkdir(parents=True)
        _git(nested, "init", "-q")
        (nested / "inner.txt").write_text("inner\n", encoding="utf-8")
        self.assertIn(b"worktrees/agent-x/", _git(src, "ls-files", "-z", "--others", "--exclude-standard"))

        _copy_tree(dst, src_repo=src)

        self.assertEqual((dst / "pkg" / "tracked.txt").read_text(encoding="utf-8"), "tracked\n")
        self.assertEqual((dst / "untracked.txt").read_text(encoding="utf-8"), "untracked\n")
        self.assertEqual((dst / ".gitignore").read_text(encoding="utf-8"), "ignored.txt\n")
        self.assertEqual(os.readlink(dst / "link.txt"), "pkg/tracked.txt")
        self.assertFalse(os.path.lexists(dst / "ignored.txt"))
        self.assertFalse(os.path.lexists(dst / "worktrees"))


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
    """BR-7, BR-11, FR-8: overlays validate with 0 findings and match the approved runtime policy."""

    ISOLATED_READ_ONLY_AGENTS = frozenset({"researcher", "security"})
    STANDARD_RUNTIME_AGENTS = frozenset({"orchestrator", "architect", "developer", "verifier", "operator"})
    ISOLATED_RUNTIME = {
        "commandExecutionPolicy": "sandbox",
        "inheritMcp": False,
        "inheritCustomizations": False,
    }
    STANDARD_RUNTIME = {
        "commandExecutionPolicy": "sandbox",
        "inheritMcp": True,
        "inheritCustomizations": True,
    }

    def _expected_runtime(self, cfg: dict) -> dict[str, dict[str, object]]:
        agents = set(cfg["agents"])
        self.assertEqual(agents, self.ISOLATED_READ_ONLY_AGENTS | self.STANDARD_RUNTIME_AGENTS)
        return {
            name: dict(self.ISOLATED_RUNTIME if name in self.ISOLATED_READ_ONLY_AGENTS else self.STANDARD_RUNTIME)
            for name in cfg["agents"]
        }

    def test_overlays_valid_and_match_config(self) -> None:
        for defaults, rel_path, cfg_file in (
            (False, "harnesses/antigravity/overlay.json", "config.json"),
            (True, "harnesses/antigravity/overlay.defaults.json", "defaults.json"),
        ):
            with self.subTest(defaults=defaults):
                cfg = json.loads((REPO / "config" / cfg_file).read_text(encoding="utf-8"))
                data = _harness.load_overlay(REPO, "antigravity", defaults=defaults, cfg=cfg)
                report = _harness.validate_overlay(rel_path, data, "antigravity", cfg)
                self.assertEqual(report.errors, [])
                self.assertEqual(report.warnings, [])
                runtime = _harness.thaw(data["agent_runtime"]["agents"])
                expected = self._expected_runtime(cfg)
                self.assertEqual(runtime, expected)
                for name, spec in expected.items():
                    self.assertIs(runtime[name]["inheritMcp"], spec["inheritMcp"], name)
                    self.assertIs(runtime[name]["inheritCustomizations"], spec["inheritCustomizations"], name)
                tier_map = _harness.thaw(data["models"]["tier_map"])
                self.assertEqual(tier_map, {t: t for t in ("inherit", "flash_lite", "flash", "pro")})
                self.assertEqual(_harness.thaw(data["models"]["agents"]), {})
                self.assertEqual(_harness.thaw(data["tools"]["agents"]), {})
                self.assertEqual(_harness.thaw(data["instructions"]["agents"]), {})
                self.assertNotIn("hooks", data)

    def test_overlay_defaults_equal_overlay(self) -> None:
        a = json.loads((REPO / "harnesses/antigravity/overlay.json").read_text(encoding="utf-8"))
        b = json.loads((REPO / "harnesses/antigravity/overlay.defaults.json").read_text(encoding="utf-8"))
        self.assertEqual(a, b)


class RenderTest(unittest.TestCase):
    """ADR-007: generated agents equal the Antigravity golden; runtime comes from the overlay."""

    def assert_today(self, name: str, data: bytes) -> None:
        """`data` equals the Antigravity golden (always) and PHASE1_BASE for unchanged agents."""
        self.assertEqual(parity.file_entry(data, {"<REPO>": str(ROOT)}), golden_agent_entry(name))
        if PHASE1 is not None and name not in OverlayTest.ISOLATED_READ_ONLY_AGENTS:
            self.assertEqual(data, (PHASE1 / "agents" / f"{name}.md").read_bytes())

    def test_render_agent_equals_today(self) -> None:
        for name in CFG["agents"]:
            with self.subTest(agent=name):
                rendered = ADAPTER.render_agent(ROOT, name, CFG, OVERLAY)
                self.assert_today(name, rendered.encode("utf-8"))
                front = rendered.split("---", 2)[1]
                expected_flag = "false" if name in OverlayTest.ISOLATED_READ_ONLY_AGENTS else "true"
                self.assertIn("\ncommandExecutionPolicy: sandbox\n", front)
                self.assertIn(f"\ninheritMcp: {expected_flag}\n", front)
                self.assertIn(f"\ninheritCustomizations: {expected_flag}\n", front)

    def test_committed_generated_agents_byte_equal(self) -> None:
        gen = REPO / HDIR_REL / "agents"
        self.assertEqual(sorted(p.name for p in gen.iterdir()), sorted(f"{n}.md" for n in CFG["agents"]))
        for name in CFG["agents"]:
            with self.subTest(agent=name):
                self.assert_today(name, (gen / f"{name}.md").read_bytes())

    def test_disabled_agent_still_generated_with_flags_false(self) -> None:
        # Orchestrator decision on U5 verifier F-1 (BR-7, FR-8): every configured agent gets a file;
        # a disabled one has mainAgent: false, subagent: false, byte-equal to today's tune.py.
        cfg = json.loads(json.dumps(CFG))
        cfg["agents"]["developer"]["enabled"] = False
        arts = ADAPTER.generated_artifacts(ROOT, cfg, OVERLAY)
        path = ROOT / HDIR_REL / "agents" / "developer.md"
        self.assertEqual({Path(p) if Path(p).is_absolute() else ROOT / p for p in arts},
                         {ROOT / HDIR_REL / "agents" / f"{n}.md" for n in cfg["agents"]})
        text = arts[path]
        self.assertIsInstance(text, str)
        front = text.split("---", 2)[1]
        self.assertIn("\nmainAgent: false\n", front)
        self.assertIn("\nsubagent: false\n", front)
        enabled = ADAPTER.render_agent(ROOT, "developer", CFG, OVERLAY)
        self.assert_today("developer", enabled.encode("utf-8"))
        # Today's tune.py differs from the enabled file in exactly these three lines.
        expected = (enabled.replace("\nmainAgent: true\n", "\nmainAgent: false\n", 1)
                    .replace("\nsubagent: true\n", "\nsubagent: false\n", 1)
                    .replace("- **Status**: ENABLED\n",
                             "- **Status**: DISABLED (mainAgent=false, subagent=false)\n", 1))
        self.assertEqual(text, expected)
        self.assertEqual(ADAPTER.render_agent(ROOT, "developer", cfg, OVERLAY), expected)
        if PHASE1 is not None:
            self.assertEqual(text, self._phase1_tune_render(cfg))

    def _phase1_tune_render(self, cfg: dict) -> str:
        """`agents/developer.md` written by PHASE1_BASE's `tune.py apply` for `cfg` (temp copy)."""
        base = TMP / "phase1-tune" / "repo"
        if not base.exists():
            shutil.copytree(PHASE1, base, symlinks=True)
        runtime = _harness.thaw(OVERLAY["agent_runtime"]["agents"])  # D4: PHASE1 config carries runtime
        legacy = {**cfg, "agents": {n: {**s, **runtime[n]} for n, s in cfg["agents"].items()}}
        (base / "config" / "config.json").write_text(json.dumps(legacy, indent=2) + "\n", encoding="utf-8")
        subprocess.run([sys.executable, "-I", str(base / "scripts" / "tune.py"), "--repo-root", str(base), "apply"],
                       check=True, capture_output=True, env={**_git_env(), "HOME": str(TMP / "tune-home")})
        return (base / "agents" / "developer.md").read_text(encoding="utf-8")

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
        proj = self.work / "proj"
        proj.mkdir()
        lines = self.install(scope="project", project=proj, target_dir=None, method="copy")
        self.dst = proj / ".agents" / "plugins" / PLUGIN
        self.assertEqual(lines, [f"copy: {self.dst}", LINK_LINE])
        new = golden_manifest(self.dst, {"<REPO>": str(ROOT), "<PROJECT>": str(proj)})
        loaded = {k: v for k, v in new.items() if parity.in_golden_scope(GOLDEN_CMD, k)}
        self.assertEqual(loaded, GOLDEN["commands"][GOLDEN_CMD]["files"])
        # Pass-through (out of golden scope): exactly today's tracked files, same bytes (N9).
        tracked = _install_lib.tracked_files(ROOT)
        entries = set(_install_lib.pass_through_entries(ROOT))
        expected = {
            GOLDEN_PREFIX + rel for rel in tracked
            if rel.split("/", 1)[0] in entries and not rel.endswith(".pyc")
            and not set(rel.split("/")) & _install_lib.PLUGIN_IGNORED_ENTRIES
        }
        passing = {k for k in new if k not in loaded}
        self.assertEqual(passing, {k for k in expected if not parity.in_golden_scope(GOLDEN_CMD, k)})
        for key in passing:
            rel = key[len(GOLDEN_PREFIX):]
            self.assertEqual((self.dst / rel).read_bytes(), (ROOT / rel).read_bytes(), rel)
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

    def test_only_configured_agent_files_shipped(self) -> None:
        # Security r1 #1 / verifier F-3(a), BR-14, FR-4: <n>.md per configured agent, tracked or
        # not; any other entry (tracked extra.md, untracked .env, subdir) is skipped and logged.
        agents = ROOT / HDIR_REL / "agents"
        dev = agents / "developer.md"
        original = dev.read_bytes()
        _git(ROOT, "rm", "-q", "--cached", str(dev.relative_to(ROOT)))
        self.addCleanup(_git, ROOT, "add", "-f", str(dev.relative_to(ROOT)))
        self.addCleanup(dev.write_bytes, original)
        dev.write_bytes(original + b"\n<!-- uncommitted tune output -->\n")
        extras = {"extra.md": b"# not configured\n", ".env": b"SECRET=1\n"}
        for entry, data in extras.items():
            (agents / entry).write_bytes(data)
            self.addCleanup((agents / entry).unlink)
        (agents / "sub").mkdir()
        (agents / "sub" / "x.md").write_bytes(b"x\n")
        self.addCleanup(shutil.rmtree, agents / "sub")
        _git(ROOT, "add", "-f", str((agents / "extra.md").relative_to(ROOT)))
        self.addCleanup(_git, ROOT, "rm", "-q", "--cached", str((agents / "extra.md").relative_to(ROOT)))
        # Verifier r2 F-7: non-default mode and a fixed mtime, so only copystat can reproduce them.
        self.addCleanup(os.chmod, agents, os.stat(agents).st_mode)
        os.chmod(agents, 0o750)
        os.utime(agents, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
        lines = self.install(method="copy")
        self.assertEqual(sorted(os.listdir(self.dst / "agents")), sorted(f"{n}.md" for n in CFG["agents"]))
        self.assertEqual((self.dst / "agents" / "developer.md").read_bytes(), dev.read_bytes())
        self.assertEqual(lines[:2], [f"copy: {self.dst}", LINK_LINE])
        self.assertEqual(lines[2:], [f"skipped {agents / e}: not a configured agent file (not shipped)"
                                     for e in (".env", "extra.md", "sub")])
        copied = os.stat(self.dst / "agents")
        self.assertEqual((copied.st_mode & 0o7777, copied.st_mtime_ns), (0o750, 1_000_000_000_000_000_000))

    def test_outside_harness_agent_symlink_refused_before_any_write(self) -> None:
        # Verifier F-3(b): a configured agent file or the agents dir resolving outside the repo.
        outside = self.work / "outside"
        outside.mkdir()
        (outside / "developer.md").write_bytes(b"evil\n")
        agents = ROOT / HDIR_REL / "agents"
        dev = agents / "developer.md"
        original = dev.read_bytes()
        dev.unlink()
        os.symlink(outside / "developer.md", dev)
        try:
            with self.assertRaisesRegex(ValueError, "outside"):
                self.install(method="copy")
            self.assertFalse(os.path.lexists(self.target))
        finally:
            dev.unlink()
            dev.write_bytes(original)
        moved = self.work / "agents-real"
        os.replace(agents, moved)
        os.symlink(outside, agents)
        try:
            # U5 F-9: any symlinked agents dir is refused first (see SymlinkedAgentsDirTest).
            with self.assertRaisesRegex(ValueError, "is a symlink"):
                self.install(method="copy")
            self.assertFalse(os.path.lexists(self.target))
        finally:
            agents.unlink()
            os.replace(moved, agents)

    def test_missing_or_invalid_configured_agents_refused(self) -> None:
        cfg = json.loads(json.dumps(CFG))
        for agents in ({}, {"../x": {}}, {"ghost": {}}):
            cfg["agents"] = agents
            with self.subTest(agents=list(agents)), self.assertRaises(ValueError):
                self.install(method="copy", cfg=cfg)
            self.assertFalse(os.path.lexists(self.target))

    def _refused_keeps_install(self, path: Path, make, pattern: str) -> None:
        """Swap `path` for `make(path)`; copy install raises ValueError(`pattern`) and leaves
        both a fresh target (not created) and an existing install (byte-identical) untouched."""
        backup = self.work / ("orig-" + path.name)
        os.replace(path, backup)
        try:
            make(path)
            fresh = self.work / "fresh"
            with self.assertRaisesRegex(ValueError, pattern):
                self.install(method="copy", target_dir=fresh)
            self.assertFalse(os.path.lexists(fresh))
            before = tree_hash(self.dst)
            with self.assertRaisesRegex(ValueError, pattern):
                self.install(method="copy")
            self.assertEqual(tree_hash(self.dst), before)
        finally:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            elif os.path.lexists(path):
                os.unlink(path)
            os.replace(backup, path)

    def test_symlinked_agent_file_refused_before_any_write(self) -> None:
        # Security r2 L1, BR-12, BR-14, FR-4: tune.py writes agent files as regular files, so a
        # symlinked one (even to an in-repo file) is refused before prepare_plugin_dir.
        self.install(method="copy")
        secret = ROOT / ".env.local"
        secret.write_bytes(b"SECRET=1\n")
        self.addCleanup(secret.unlink)
        dev = ROOT / HDIR_REL / "agents" / "developer.md"
        for target in (secret, ROOT / "agents" / "developer.md", Path("../../../agents/developer.md")):
            with self.subTest(target=str(target)):
                self._refused_keeps_install(dev, lambda p, t=target: os.symlink(t, p), "symlink")

    def test_directory_agent_file_refused_before_any_write(self) -> None:
        # Verifier r2 F-6, BR-14: a configured <n>.md that is a directory is not a regular file.
        self.install(method="copy")

        def make_dir(path: Path) -> None:
            path.mkdir()
            (path / "x.md").write_bytes(b"x\n")

        dev = ROOT / HDIR_REL / "agents" / "developer.md"
        self._refused_keeps_install(dev, make_dir, "not a regular file")

    def test_manifest_symlinked_outside_refused_before_any_write(self) -> None:
        # Verifier r2 F-5, BR-12: plugin.json / hooks.json resolving outside the repo are refused
        # before prepare_plugin_dir, so an existing install survives the refused reinstall.
        self.install(method="copy")
        outside = self.work / "outside"
        outside.mkdir()
        for name in HARNESS_FILES:
            (outside / name).write_bytes(b"{}\n")
            with self.subTest(name=name):
                self._refused_keeps_install(
                    ROOT / HDIR_REL / name, lambda p, n=name: os.symlink(outside / n, p), "outside")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores directory modes")
    def test_unlistable_agents_dir_refused(self) -> None:
        # Security r2 L3, BR-12: an unreadable agents dir is a clean ValueError, nothing written.
        agents = ROOT / HDIR_REL / "agents"
        mode = os.stat(agents).st_mode
        os.chmod(agents, 0o311)
        try:
            with self.assertRaisesRegex(ValueError, "could not be listed"):
                self.install(method="copy")
        finally:
            os.chmod(agents, mode)
        self.assertFalse(os.path.lexists(self.target))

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


class SymlinkedAgentsDirTest(_Base):
    """U5 F-9, BR-12, BR-14: one rule with core `check_artifact_path`. A symlinked (or
    non-directory) `harnesses/antigravity/agents`, or a symlinked ancestor of it, is refused
    before any write in copy and symlink installs, dry-run and uninstall."""

    def _swap(self, rel: Path, make) -> None:
        """Replace `ROOT/rel` with `make(path, moved_to)` for the rest of the test."""
        path = ROOT / rel
        moved = path.with_name(path.name + "-real")
        os.replace(path, moved)
        make(path, moved)

        def restore() -> None:
            if os.path.islink(path) or os.path.isfile(path):
                os.unlink(path)
            os.replace(moved, path)
        self.addCleanup(restore)

    def _assert_refused_everywhere(self, pattern: str) -> None:
        for method in ("copy", "symlink"):
            fresh = self.work / f"fresh-{method}"
            for kw in ({}, {"dry_run": True}):
                with self.subTest(method=method, **kw), self.assertRaisesRegex(ValueError, pattern):
                    self.install(method=method, target_dir=fresh, **kw)
                self.assertFalse(os.path.lexists(fresh))
            before = tree_hash(self.dst)
            for kw in ({}, {"dry_run": True}, {"uninstall": True}, {"uninstall": True, "dry_run": True}):
                with self.subTest(method=method, existing=True, **kw), self.assertRaisesRegex(ValueError, pattern):
                    self.install(method=method, **kw)
                self.assertEqual(tree_hash(self.dst), before)

    def test_symlinked_agents_dir_refused_before_any_write(self) -> None:
        self.install(method="copy")
        self._swap(HDIR_REL / "agents", lambda p, real: os.symlink(real.name, p, target_is_directory=True))
        self._assert_refused_everywhere("is a symlink")

    def test_symlinked_harness_dir_refused_before_any_write(self) -> None:
        self.install(method="copy")
        self._swap(HDIR_REL, lambda p, real: os.symlink(real.name, p, target_is_directory=True))
        self._assert_refused_everywhere("is a symlink")

    def test_non_directory_agents_entry_refused_before_any_write(self) -> None:
        self.install(method="copy")
        self._swap(HDIR_REL / "agents", lambda p, real: p.write_bytes(b"x\n"))
        self._assert_refused_everywhere("not a directory")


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
