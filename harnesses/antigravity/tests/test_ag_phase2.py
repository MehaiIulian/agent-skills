"""Phase-2 Antigravity harness hardening, isolation, metadata, and ledger tests (AG-1..AG-5).

Covers: BR-201, BR-202, BR-203, BR-204, BR-205, BR-206,
        FR-201, FR-202, FR-203, FR-204, FR-205, FR-206, FR-207,
        NFR-201, NFR-202, NFR-203

Run standalone or via harness suite discovery:
    HOME=$(mktemp -d) python3 -m unittest -v harnesses/antigravity/tests/test_ag_phase2.py
    HOME=$(mktemp -d) python3 -m unittest discover -s harnesses/antigravity/tests -t harnesses/antigravity/tests
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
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

import _frontmatter  # noqa: E402
import _harness  # noqa: E402
import _install_lib  # noqa: E402
import check_install_parity as parity  # noqa: E402

PLUGIN = "agent-skills"
HDIR_REL = Path("harnesses") / "antigravity"
ALLOWED_ADAPTER_STDLIB = frozenset({
    "__future__", "collections", "copy", "dataclasses", "fnmatch", "functools", "hashlib",
    "itertools", "json", "os", "pathlib", "re", "shlex", "shutil", "stat", "string", "textwrap",
    "typing",
})


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    return env


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, env=_git_env()
    ).stdout


def _copy_repo_tree(dst: Path, src_repo: Path = REPO) -> None:
    """Copy tracked + untracked-non-ignored files of `src_repo` into `dst` without following symlinks."""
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


def _tree_hash(root: Path) -> str:
    """Deterministic sha256 digest over dir structure, file bytes, and symlink targets."""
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
                with open(path, "rb") as handle:
                    h.update(b"F" + rel + b"\0" + hashlib.sha256(handle.read()).digest())
    return h.hexdigest()


def _make_temp_repo(parent: Path) -> Path:
    """Create an isolated git-initialized copy of the repository under `parent`."""
    repo = parent / "repo" / PLUGIN
    repo.mkdir(parents=True)
    _copy_repo_tree(repo)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A", "-f")
    return repo


class _Report:
    """Minimal Report collector matching scripts/validate.py's adapter interface."""

    def __init__(self) -> None:
        self.findings: list[tuple[str, str, str]] = []

    def error(self, file: str, message: str) -> None:
        self.findings.append(("error", file, message))

    def warning(self, file: str, message: str) -> None:
        self.findings.append(("warning", file, message))


class _TempRepoCase(unittest.TestCase):
    """Per-test isolated temp repository copy so filesystem mutations never leak."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="ag-phase2-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = _make_temp_repo(self.tmp)
        self.target = self.tmp / "plugins"
        self.dst = self.target / PLUGIN
        self.adapter = _harness.load_adapter(self.repo, "antigravity")
        self.cfg = json.loads((self.repo / "config" / "config.json").read_text(encoding="utf-8"))
        self.overlay = _harness.load_overlay(self.repo, "antigravity", cfg=self.cfg)

    def _install(self, **kw) -> list[str]:
        fields = {
            "repo_root": self.repo,
            "scope": "user",
            "target_dir": self.target,
            "overlay": self.overlay,
            "cfg": self.cfg,
        }
        fields.update(kw)
        return self.adapter.install(_harness.InstallRequest(**fields))

    def _run_validate_cli(self) -> subprocess.CompletedProcess[str]:
        home = self.tmp / "validate-home"
        home.mkdir(exist_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
        env.update(HOME=str(home), USERPROFILE=str(home), PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run(
            [sys.executable, str(self.repo / "scripts" / "validate.py"), "--repo-root", str(self.repo)],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=False,
        )

    def _assert_refused_in_all_modes(self, pattern: str) -> None:
        """Verify copy, symlink, dry_run, and uninstall all raise ValueError without mutating targets."""
        for method in ("copy", "symlink"):
            fresh = self.tmp / f"fresh-{method}"
            for kw in ({}, {"dry_run": True}):
                with self.subTest(method=method, **kw), self.assertRaisesRegex(ValueError, pattern):
                    self._install(method=method, target_dir=fresh, **kw)
                self.assertFalse(os.path.lexists(fresh))
            before = _tree_hash(self.dst)
            for kw in ({}, {"dry_run": True}, {"uninstall": True}, {"uninstall": True, "dry_run": True}):
                with self.subTest(method=method, existing=True, **kw), self.assertRaisesRegex(ValueError, pattern):
                    self._install(method=method, **kw)
                self.assertEqual(_tree_hash(self.dst), before)


class SymlinkAncestorAndRealLoopTest(_TempRepoCase):
    """AG-1: symlinked top-level harnesses/ ancestor and _real() symlink-loop refusal.

    Covers: BR-204, FR-201
    """

    def test_fr_201_symlinked_top_level_harnesses_ancestor_refused_in_all_modes(self) -> None:
        # Covers: BR-204, FR-201
        self._install(method="copy")
        harnesses_dir = self.repo / "harnesses"
        moved = self.repo / "harnesses-real"
        os.replace(harnesses_dir, moved)
        os.symlink(moved.name, harnesses_dir, target_is_directory=True)
        self._assert_refused_in_all_modes("is a symlink")

    def test_fr_201_symlink_loop_on_agents_dir_refused_in_all_modes_and_real_helper(self) -> None:
        # Covers: BR-204, FR-201
        self._install(method="copy")
        agents_dir = self.repo / HDIR_REL / "agents"
        moved = self.repo / HDIR_REL / "agents-real"
        loop_b = self.repo / HDIR_REL / "agents-loop-b"
        os.replace(agents_dir, moved)
        os.symlink(loop_b.name, agents_dir)
        os.symlink(agents_dir.name, loop_b)

        # Through install(): refused before any write/removal in all modes.
        self._assert_refused_in_all_modes("is a symlink")

        # Direct _real() and _select_agent_files() fail closed on symlink loop (not silent pass).
        with self.assertRaisesRegex(ValueError, "cannot be resolved"):
            self.adapter._real(agents_dir)
        with self.assertRaisesRegex(ValueError, "cannot be resolved"):
            self.adapter._select_agent_files(self.repo, agents_dir, self.cfg)

    def test_fr_201_symlink_loop_on_agent_file_triggers_real_failure_before_write(self) -> None:
        # Covers: BR-204, FR-201
        self._install(method="copy")
        agents_dir = self.repo / HDIR_REL / "agents"
        dev = agents_dir / "developer.md"
        loop_b = agents_dir / "loop-b.md"
        dev.unlink()
        os.symlink(loop_b.name, dev)
        os.symlink(dev.name, loop_b)

        fresh = self.tmp / "fresh-loop-file"
        with self.assertRaisesRegex(ValueError, "cannot be resolved"):
            self._install(method="copy", target_dir=fresh)
        self.assertFalse(os.path.lexists(fresh))

        before = _tree_hash(self.dst)
        with self.assertRaisesRegex(ValueError, "cannot be resolved"):
            self._install(method="copy")
        self.assertEqual(_tree_hash(self.dst), before)

    def test_fr_201_real_helper_wraps_runtime_error_into_value_error(self) -> None:
        # Covers: BR-204, FR-201
        target = self.repo / HDIR_REL / "agents" / "developer.md"
        with mock.patch.object(Path, "resolve", side_effect=RuntimeError("Symlink loop from test")):
            with self.assertRaisesRegex(ValueError, "cannot be resolved"):
                self.adapter._real(target)


class PreCopyReCheckAndPermissionErrorTest(_TempRepoCase):
    """AG-2: PermissionError -> ValueError and pre-copy lstat/islink re-verification.

    Covers: BR-204, FR-202
    """

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores directory permissions")
    def test_fr_202_unreadable_harnesses_dir_raises_value_error_in_all_modes(self) -> None:
        # Covers: BR-204, FR-202
        self._install(method="copy")
        harnesses_dir = self.repo / "harnesses"
        orig_mode = os.stat(harnesses_dir).st_mode
        self.addCleanup(os.chmod, harnesses_dir, orig_mode)
        os.chmod(harnesses_dir, 0o000)

        self._assert_refused_in_all_modes("could not be checked")

    def test_fr_202_mocked_lstat_permission_error_in_check_agents_dir_raises_value_error(self) -> None:
        # Covers: BR-204, FR-202
        agents_dir = self.repo / HDIR_REL / "agents"
        real_lstat = os.lstat

        def deny_agents(path, *args, **kwargs):
            if Path(path) == agents_dir:
                raise PermissionError(13, "Permission denied", str(path))
            return real_lstat(path, *args, **kwargs)

        fresh = self.tmp / "fresh-perm-check"
        with mock.patch.object(os, "lstat", side_effect=deny_agents):
            with self.assertRaisesRegex(ValueError, "could not be checked"):
                self._install(method="copy", target_dir=fresh)
        self.assertFalse(os.path.lexists(fresh))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores directory permissions")
    def test_fr_202_chmod_000_agents_dir_raises_value_error_never_permission_error(self) -> None:
        # Covers: BR-204, FR-202
        agents_dir = self.repo / HDIR_REL / "agents"
        orig_mode = os.stat(agents_dir).st_mode
        self.addCleanup(os.chmod, agents_dir, orig_mode)
        os.chmod(agents_dir, 0o000)

        fresh = self.tmp / "fresh-chmod-agents"
        with self.assertRaisesRegex(ValueError, "could not be checked"):
            self._install(method="copy", target_dir=fresh)
        self.assertFalse(os.path.lexists(fresh))

    def test_fr_202_mocked_lstat_permission_error_in_select_agent_files_raises_value_error(self) -> None:
        # Covers: BR-204, FR-202
        dev = self.repo / HDIR_REL / "agents" / "developer.md"
        real_lstat = os.lstat

        def deny_dev(path, *args, **kwargs):
            if Path(path) == dev:
                raise PermissionError(13, "Permission denied", str(path))
            return real_lstat(path, *args, **kwargs)

        fresh = self.tmp / "fresh-perm-select"
        with mock.patch.object(os, "lstat", side_effect=deny_dev):
            with self.assertRaisesRegex(ValueError, "could not be checked"):
                self._install(method="copy", target_dir=fresh)
        self.assertFalse(os.path.lexists(fresh))

    def test_fr_202_agent_swapped_to_symlink_between_select_and_copy_refused(self) -> None:
        # Covers: BR-204, FR-202
        secret = self.repo / ".env.local"
        secret.write_text("TOP_SECRET=1\n", encoding="utf-8")
        dev = self.repo / HDIR_REL / "agents" / "developer.md"
        real_prepare = _install_lib.prepare_plugin_dir

        def swap_during_prepare(dst, repo_root, sources, dry_run):
            real_prepare(dst, repo_root, sources, dry_run)
            dev.unlink()
            os.symlink(secret, dev)

        with mock.patch.object(_install_lib, "prepare_plugin_dir", side_effect=swap_during_prepare):
            with self.assertRaisesRegex(ValueError, "symlink"):
                self._install(method="copy")

        self.assertFalse(os.path.lexists(self.dst / "agents" / "developer.md"))
        self.assertFalse(os.path.lexists(self.dst / "agents"))

    def test_fr_202_agent_swapped_to_non_regular_file_between_select_and_copy_refused(self) -> None:
        # Covers: BR-204, FR-202
        dev = self.repo / HDIR_REL / "agents" / "developer.md"
        real_prepare = _install_lib.prepare_plugin_dir

        def swap_to_dir(dst, repo_root, sources, dry_run):
            real_prepare(dst, repo_root, sources, dry_run)
            dev.unlink()
            dev.mkdir()
            (dev / "nested.md").write_text("nested\n", encoding="utf-8")

        with mock.patch.object(_install_lib, "prepare_plugin_dir", side_effect=swap_to_dir):
            with self.assertRaisesRegex(ValueError, "not a regular file"):
                self._install(method="copy")

        self.assertFalse(os.path.lexists(self.dst / "agents"))

    def test_fr_202_agent_swapped_mid_copy_loop_refused_before_copying_target(self) -> None:
        # Covers: BR-204, FR-202
        in_repo_secret = self.repo / ".env.local"
        in_repo_secret.write_text("IN_REPO_SECRET=1\n", encoding="utf-8")
        outside_secret = self.tmp / "outside-secret.md"
        outside_secret.write_text("OUTSIDE_SECRET=1\n", encoding="utf-8")
        agents_dir = self.repo / HDIR_REL / "agents"
        shipped, _ = self.adapter._select_agent_files(self.repo, agents_dir, self.cfg)
        self.assertGreaterEqual(len(shipped), 2)
        victim = shipped[1]
        original_victim = victim.read_bytes()

        for label, target in (("in-repo", in_repo_secret), ("outside-repo", outside_secret)):
            with self.subTest(target=label):
                dst_agents = self.tmp / f"dst-mid-loop-{label}"
                real_copy = _install_lib.copy_plugin_entry
                copied_count = 0

                def swap_after_first(src, dst, repo_root, tracked, target=target):
                    nonlocal copied_count
                    real_copy(src, dst, repo_root, tracked)
                    copied_count += 1
                    if copied_count == 1:
                        victim.unlink()
                        os.symlink(target, victim)

                try:
                    with mock.patch.object(_install_lib, "copy_plugin_entry", side_effect=swap_after_first):
                        with self.assertRaisesRegex(ValueError, "symlink"):
                            self.adapter._copy_agent_files(agents_dir, shipped, dst_agents, self.repo)
                    self.assertFalse(os.path.lexists(dst_agents / victim.name))
                finally:
                    if os.path.lexists(victim):
                        victim.unlink()
                    victim.write_bytes(original_victim)


class ValidateLogoAndManifestHardeningTest(_TempRepoCase):
    """AG-3: validate() refuses symlinked/non-regular/escaping logo and symlinked plugin.json.

    Covers: BR-204, FR-203
    """

    def _validate(self) -> list[tuple[str, str, str]]:
        report = _Report()
        self.adapter.validate(self.repo, self.cfg, self.overlay, report)
        return report.findings

    def test_fr_203_validate_refuses_symlinked_logo_file_in_repo_and_escaping(self) -> None:
        # Covers: BR-204, FR-203
        logo_path = self.repo / "assets" / "logo.svg"
        original = logo_path.read_bytes()
        outside = self.tmp / "outside-logo.svg"
        outside.write_bytes(original)

        for label, target in (
            ("in-repo", self.repo / "README.md"),
            ("outside-repo", outside),
            ("symlink-loop", logo_path),
        ):
            with self.subTest(case=label):
                if os.path.lexists(logo_path):
                    logo_path.unlink()
                os.symlink(target, logo_path)
                findings = self._validate()
                self.assertTrue(
                    any(sev == "error" and "logo" in msg.lower() for sev, _, msg in findings),
                    f"expected logo error for {label}, got {findings}",
                )
                if label != "symlink-loop":
                    proc = self._run_validate_cli()
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    self.assertIn("logo", (proc.stdout + proc.stderr).lower())

    def test_fr_203_validate_refuses_symlinked_logo_parent_dir(self) -> None:
        # Covers: BR-204, FR-203
        assets_dir = self.repo / "assets"
        moved_in_repo = self.repo / "assets-real"
        outside_assets = self.tmp / "outside-assets"
        shutil.copytree(assets_dir, outside_assets)
        os.replace(assets_dir, moved_in_repo)

        for label, target in (("in-repo-dir", moved_in_repo), ("outside-dir", outside_assets)):
            with self.subTest(case=label):
                if os.path.lexists(assets_dir):
                    assets_dir.unlink()
                os.symlink(target, assets_dir, target_is_directory=True)
                findings = self._validate()
                self.assertTrue(
                    any(sev == "error" and "logo" in msg.lower() for sev, _, msg in findings),
                    f"expected logo error for {label}, got {findings}",
                )
                proc = self._run_validate_cli()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("logo", (proc.stdout + proc.stderr).lower())

    def test_fr_203_validate_refuses_non_regular_logo(self) -> None:
        # Covers: BR-204, FR-203
        logo_path = self.repo / "assets" / "logo.svg"
        logo_path.unlink()
        logo_path.mkdir()

        findings = self._validate()
        self.assertTrue(
            any(sev == "error" and "logo" in msg.lower() for sev, _, msg in findings),
            f"expected logo error for directory logo, got {findings}",
        )
        proc = self._run_validate_cli()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("logo", (proc.stdout + proc.stderr).lower())

    def test_fr_203_validate_refuses_symlinked_plugin_json(self) -> None:
        # Covers: BR-204, FR-203
        manifest = self.repo / HDIR_REL / "plugin.json"
        original = manifest.read_bytes()
        in_repo_copy = self.repo / HDIR_REL / "plugin-copy.json"
        in_repo_copy.write_bytes(original)
        outside_copy = self.tmp / "outside-plugin.json"
        outside_copy.write_bytes(original)

        for label, target in (("in-repo", in_repo_copy), ("outside-repo", outside_copy)):
            with self.subTest(case=label):
                if os.path.lexists(manifest):
                    manifest.unlink()
                os.symlink(target, manifest)
                findings = self._validate()
                self.assertTrue(
                    any(sev == "error" and "plugin.json" in msg.lower() for sev, _, msg in findings),
                    f"expected plugin.json error for {label}, got {findings}",
                )
                proc = self._run_validate_cli()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("plugin.json", (proc.stdout + proc.stderr).lower())

    def test_fr_203_validate_refuses_symlinked_harness_ancestor_and_unreadable_logo(self) -> None:
        # Covers: BR-204, FR-203
        # Clean repo passes validation with zero findings.
        self.assertEqual(self._validate(), [])

        # Unreadable assets/ fails closed as a logo validation error (never raw PermissionError).
        if not (hasattr(os, "geteuid") and os.geteuid() == 0):
            assets_dir = self.repo / "assets"
            orig_mode = os.stat(assets_dir).st_mode
            self.addCleanup(os.chmod, assets_dir, orig_mode)
            os.chmod(assets_dir, 0o000)
            findings = self._validate()
            os.chmod(assets_dir, orig_mode)
            self.assertTrue(
                any(sev == "error" and "logo" in msg.lower() for sev, _, msg in findings),
                f"expected logo error for unreadable assets/, got {findings}",
            )

        # Symlinked harnesses/antigravity ancestor fails closed with a plugin.json error.
        hdir = self.repo / HDIR_REL
        moved = self.repo / "harnesses" / "antigravity-real"
        os.replace(hdir, moved)
        os.symlink(moved.name, hdir, target_is_directory=True)
        findings = self._validate()
        self.assertTrue(
            any(sev == "error" and "plugin.json" in msg.lower() for sev, _, msg in findings),
            f"expected plugin.json error for symlinked harness dir, got {findings}",
        )


class StaticPolicyAndStdlibComplianceTest(unittest.TestCase):
    """Verify adapter.py and test_ag_phase2.py comply with static policy and stdlib-only rules.

    Covers: BR-205, NFR-201
    """

    def test_nfr_201_adapter_imports_strictly_within_stdlib_and_core_modules(self) -> None:
        # Covers: BR-205, NFR-201
        adapter_path = REPO / HDIR_REL / "adapter.py"
        tree = ast.parse(adapter_path.read_text(encoding="utf-8"), filename=str(adapter_path))
        allowed = ALLOWED_ADAPTER_STDLIB | frozenset(_harness.CORE_MODULES)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertIn(top, allowed, f"disallowed import {alias.name!r} in adapter.py")
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "relative imports are disallowed in adapter.py")
                top = (node.module or "").split(".")[0]
                self.assertIn(top, allowed, f"disallowed from-import {node.module!r} in adapter.py")

    def test_nfr_201_public_adapter_interface_and_core_static_scan_pass(self) -> None:
        # Covers: BR-205, NFR-201
        adapter = _harness.load_adapter(REPO, "antigravity")
        for attr in (
            "NAME",
            "LABEL",
            "CLI_FEATURES",
            "plugin_layout",
            "install",
            "render_agent",
            "generated_artifacts",
            "custom_agent_files",
            "validate",
        ):
            self.assertTrue(hasattr(adapter, attr), f"missing required adapter attribute {attr!r}")

        # hooks.json stays bound to core HOOK_FLOOR and overlay tools.agents remains {}.
        hooks_data = json.loads((REPO / HDIR_REL / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(
            _harness.validate_hook_wiring("antigravity", hooks_data, "harnesses/antigravity/hooks.json", None),
            [],
        )
        overlay_data = json.loads((REPO / HDIR_REL / "overlay.json").read_text(encoding="utf-8"))
        self.assertEqual(overlay_data.get("tools", {}).get("agents"), {})

        # Authoritative static policy scan (Rule Set A on adapter.py, Rule Set B on tests/*.py).
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "-v", "tests/test_adapter_static.py"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


def _parse_optimizations_table(readme_text: str) -> tuple[list[str], list[tuple[str, str, str]]]:
    """Parse the `## Optimizations` Markdown table from harnesses/antigravity/README.md."""
    lines = readme_text.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() == "## Optimizations":
            start_idx = idx + 1
            break
    if start_idx is None:
        raise AssertionError("missing '## Optimizations' section in harnesses/antigravity/README.md")

    section_lines: list[str] = []
    for line in lines[start_idx:]:
        if line.startswith("## "):
            break
        section_lines.append(line)

    table_lines = [ln.strip() for ln in section_lines if ln.strip().startswith("|")]
    if len(table_lines) < 3:
        raise AssertionError(f"incomplete Optimizations table ({len(table_lines)} table lines)")

    def split_row(raw: str) -> list[str]:
        if not (raw.startswith("|") and raw.endswith("|")):
            raise AssertionError(f"malformed Markdown table row: {raw!r}")
        return [cell.strip() for cell in raw[1:-1].split("|")]

    header = split_row(table_lines[0])
    separator = split_row(table_lines[1])
    if len(separator) != len(header) or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in separator):
        raise AssertionError(f"malformed Markdown table separator: {table_lines[1]!r}")

    rows: list[tuple[str, str, str]] = []
    for raw_row in table_lines[2:]:
        cells = split_row(raw_row)
        if len(cells) != 3:
            raise AssertionError(f"expected 3 columns in Optimizations row, got {len(cells)}: {raw_row!r}")
        row_id = cells[0].strip("` ").strip()
        optimization = cells[1].strip()
        verification = cells[2].strip().strip("`").strip()
        rows.append((row_id, optimization, verification))
    return header, rows


class ReadOnlyRuntimeIsolationTest(unittest.TestCase):
    """AG-4: overlay parity, read-only role isolation, generated agent sync, and overlay rejection.

    Covers: BR-202, BR-203, FR-204
    """

    ISOLATED_READ_ONLY_AGENTS = frozenset({"researcher", "security"})
    STANDARD_RUNTIME_AGENTS = frozenset({"orchestrator", "architect", "developer", "verifier", "operator"})
    EXPECTED_TIERS = ("inherit", "flash_lite", "flash", "pro")

    def test_br_202_overlay_and_defaults_byte_identical_valid_and_empty_phase2_overrides(self) -> None:
        # Covers: BR-202, FR-204
        overlay_path = REPO / HDIR_REL / "overlay.json"
        defaults_path = REPO / HDIR_REL / "overlay.defaults.json"
        self.assertEqual(
            overlay_path.read_bytes(),
            defaults_path.read_bytes(),
            "overlay.json and overlay.defaults.json must remain byte-identical (ADR-202)",
        )

        allowed_top = frozenset(_harness.OVERLAY_TOP_KEYS["antigravity"])
        for defaults, rel_path, cfg_name in (
            (False, "harnesses/antigravity/overlay.json", "config.json"),
            (True, "harnesses/antigravity/overlay.defaults.json", "defaults.json"),
        ):
            with self.subTest(overlay=rel_path):
                cfg = json.loads((REPO / "config" / cfg_name).read_text(encoding="utf-8"))
                overlay = _harness.load_overlay(REPO, "antigravity", defaults=defaults, cfg=cfg)
                report = _harness.validate_overlay(rel_path, overlay, "antigravity", cfg)
                self.assertEqual(report.errors, [])
                self.assertEqual(report.warnings, [])
                self.assertLessEqual(set(overlay.keys()), allowed_top)
                self.assertNotIn("hooks", overlay)
                self.assertEqual(_harness.thaw(overlay["models"]["tier_map"]), {t: t for t in self.EXPECTED_TIERS})
                self.assertEqual(_harness.thaw(overlay["models"]["agents"]), {})
                self.assertEqual(_harness.thaw(overlay["tools"]["agents"]), {})
                self.assertEqual(_harness.thaw(overlay["instructions"]["agents"]), {})

    def test_br_203_read_only_runtime_isolation_matrix_in_overlay(self) -> None:
        # Covers: BR-203, FR-204
        cfg = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
        configured = set(cfg["agents"])
        self.assertEqual(configured, self.ISOLATED_READ_ONLY_AGENTS | self.STANDARD_RUNTIME_AGENTS)

        for defaults, label in ((False, "overlay.json"), (True, "overlay.defaults.json")):
            with self.subTest(file=label):
                overlay = _harness.load_overlay(REPO, "antigravity", defaults=defaults, cfg=cfg)
                runtime = _harness.thaw(overlay["agent_runtime"]["agents"])
                self.assertEqual(set(runtime), configured)
                for agent in sorted(configured):
                    entry = runtime[agent]
                    self.assertEqual(entry["commandExecutionPolicy"], "sandbox", agent)
                    if agent in self.ISOLATED_READ_ONLY_AGENTS:
                        self.assertIs(entry["inheritMcp"], False, agent)
                        self.assertIs(entry["inheritCustomizations"], False, agent)
                    else:
                        self.assertIs(entry["inheritMcp"], True, agent)
                        self.assertIs(entry["inheritCustomizations"], True, agent)

    def test_fr_204_committed_agents_match_render_and_frontmatter_isolation(self) -> None:
        # Covers: BR-203, FR-204
        cfg = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
        overlay = _harness.load_overlay(REPO, "antigravity", cfg=cfg)
        adapter = _harness.load_adapter(REPO, "antigravity")
        agents_dir = REPO / HDIR_REL / "agents"

        committed_files = sorted(p.name for p in agents_dir.iterdir())
        self.assertEqual(committed_files, sorted(f"{name}.md" for name in cfg["agents"]))

        for name in sorted(cfg["agents"]):
            with self.subTest(agent=name):
                agent_path = agents_dir / f"{name}.md"
                committed = agent_path.read_text(encoding="utf-8")
                rendered = adapter.render_agent(REPO, name, cfg, overlay)
                self.assertEqual(committed, rendered, f"{name}.md diverges from adapter.render_agent")

                fm, _body = _frontmatter.parse_frontmatter(committed)
                self.assertIsInstance(fm, dict, f"{name}.md missing YAML frontmatter")
                assert fm is not None
                self.assertEqual(
                    _harness.check_agent_frontmatter(
                        "antigravity", fm, f"harnesses/antigravity/agents/{name}.md", expected_name=name
                    ),
                    [],
                )
                self.assertEqual(fm["commandExecutionPolicy"], "sandbox")
                if name in self.ISOLATED_READ_ONLY_AGENTS:
                    self.assertIs(fm["inheritMcp"], False)
                    self.assertIs(fm["inheritCustomizations"], False)
                else:
                    self.assertIs(fm["inheritMcp"], True)
                    self.assertIs(fm["inheritCustomizations"], True)

    def test_br_202_overlay_rejects_invalid_and_governance_keys(self) -> None:
        # Covers: BR-202, FR-204
        cfg = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
        base = _harness.thaw(_harness.load_overlay(REPO, "antigravity", cfg=cfg))
        rel = "harnesses/antigravity/overlay.json"

        for bad_key, bad_val in (
            ("governance", {"mode": "autonomous"}),
            ("orchestration", {"max_review_rounds": 99}),
            ("volume", 0),
            ("gates", {"require_approval": False}),
            ("unknown_extra_key", True),
        ):
            with self.subTest(top_key=bad_key):
                mutated = json.loads(json.dumps(base))
                mutated[bad_key] = bad_val
                report = _harness.validate_overlay(rel, mutated, "antigravity", cfg)
                self.assertTrue(
                    any(bad_key in msg for _file, msg in report.errors),
                    f"expected validate_overlay to reject {bad_key!r}, got {report.errors}",
                )

        # Non-empty hooks section is rejected in the Antigravity overlay.
        mutated_hooks = json.loads(json.dumps(base))
        mutated_hooks["hooks"] = {"gate-guard": {"enabled": True}}
        report_hooks = _harness.validate_overlay(rel, mutated_hooks, "antigravity", cfg)
        self.assertTrue(any("hooks" in msg for _file, msg in report_hooks.errors), report_hooks.errors)

        # Unsafe commandExecutionPolicy on a read-only role is rejected.
        for bad_policy in ("auto", "eager"):
            with self.subTest(read_only_policy=bad_policy):
                mutated_policy = json.loads(json.dumps(base))
                mutated_policy["agent_runtime"]["agents"]["researcher"]["commandExecutionPolicy"] = bad_policy
                report_policy = _harness.validate_overlay(rel, mutated_policy, "antigravity", cfg)
                self.assertTrue(
                    any("commandExecutionPolicy" in msg for _file, msg in report_policy.errors),
                    report_policy.errors,
                )

        # Non-boolean inheritMcp / inheritCustomizations are rejected.
        mutated_bool = json.loads(json.dumps(base))
        mutated_bool["agent_runtime"]["agents"]["security"]["inheritMcp"] = "false"
        report_bool = _harness.validate_overlay(rel, mutated_bool, "antigravity", cfg)
        self.assertTrue(any("inheritMcp" in msg for _file, msg in report_bool.errors), report_bool.errors)

        # Instructions with governance words emit warnings; HTML comments or newlines emit errors.
        mutated_warn = json.loads(json.dumps(base))
        mutated_warn["instructions"]["agents"]["developer"] = ["Do not bypass gate approval checks."]
        report_warn = _harness.validate_overlay(rel, mutated_warn, "antigravity", cfg)
        self.assertEqual(report_warn.errors, [])
        self.assertTrue(report_warn.warnings, "expected governance-word warning in overlay instructions")

        mutated_err = json.loads(json.dumps(base))
        mutated_err["instructions"]["agents"]["developer"] = ["line1\n<!-- comment -->"]
        report_err = _harness.validate_overlay(rel, mutated_err, "antigravity", cfg)
        self.assertTrue(report_err.errors, "expected error for multiline/HTML-comment overlay instruction")


class PluginMetadataAntigravityTest(unittest.TestCase):
    """AG-5: Antigravity-native plugin.json metadata and zero-finding manifest validation.

    Covers: BR-201, FR-205
    """

    def test_fr_205_plugin_json_keys_and_antigravity_metadata(self) -> None:
        # Covers: BR-201, FR-205
        plugin_path = REPO / HDIR_REL / "plugin.json"
        data = json.loads(plugin_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertLessEqual(
            set(data.keys()),
            set(_harness.PLUGIN_JSON_KEYS),
            f"plugin.json contains disallowed keys: {sorted(set(data.keys()) - set(_harness.PLUGIN_JSON_KEYS))}",
        )
        self.assertEqual(data.get("name"), PLUGIN)

        description = data.get("description", "")
        self.assertIsInstance(description, str)
        self.assertIn("google antigravity", description.lower())
        self.assertNotIn("claude code", description.lower())
        self.assertNotIn("claude", description.lower())

        keywords = data.get("keywords", [])
        self.assertIsInstance(keywords, list)
        self.assertTrue(all(isinstance(kw, str) and kw for kw in keywords))
        self.assertEqual(len(keywords), len(set(keywords)), "duplicate plugin.json keywords")
        self.assertIn("antigravity", keywords)
        self.assertIn("gemini", keywords)
        self.assertFalse(any("claude" in kw.lower() for kw in keywords), keywords)

    def test_fr_205_plugin_manifest_and_adapter_validate_zero_findings(self) -> None:
        # Covers: BR-201, FR-205
        plugin_path = REPO / HDIR_REL / "plugin.json"
        data = json.loads(plugin_path.read_text(encoding="utf-8"))
        rel = "harnesses/antigravity/plugin.json"

        self.assertEqual(_harness.check_plugin_manifest(data, rel), [])

        cfg = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
        overlay = _harness.load_overlay(REPO, "antigravity", cfg=cfg)
        adapter = _harness.load_adapter(REPO, "antigravity")
        report = _Report()
        adapter.validate(REPO, cfg, overlay, report)
        self.assertEqual(report.findings, [])

        # Negative check: disallowed keys are rejected by check_plugin_manifest.
        for bad_key in ("mcpServers", "hooks", "permissions"):
            with self.subTest(disallowed_key=bad_key):
                mutated = dict(data)
                mutated[bad_key] = {}
                issues = _harness.check_plugin_manifest(mutated, rel)
                self.assertTrue(any(bad_key in msg for _file, msg in issues), issues)


class GoldenParityAndLedgerTest(unittest.TestCase):
    """Phase-2 ledger completeness, determinism, golden parity, hook floor, and scope isolation.

    Covers: BR-201, BR-205, BR-206, FR-206, FR-207, NFR-202, NFR-203
    """

    EXPECTED_LEDGER_IDS = ["AG-1", "AG-2", "AG-3", "AG-4", "AG-5"]
    EXCLUDED_CANDIDATE_IDS = frozenset({"A4", "A5", "NEW-2", "NEW-3"})

    def test_fr_207_readme_optimizations_ledger_rows_and_deferred_exclusions(self) -> None:
        # Covers: BR-206, FR-207
        readme_text = (REPO / HDIR_REL / "README.md").read_text(encoding="utf-8")
        header, rows = _parse_optimizations_table(readme_text)

        self.assertEqual(header, ["ID", "Optimization", "Verification command or test"])
        self.assertEqual(len(rows), 5, f"expected exactly 5 Optimizations rows, got {rows}")

        row_ids = [row_id for row_id, _opt, _cmd in rows]
        self.assertEqual(row_ids, self.EXPECTED_LEDGER_IDS)
        self.assertEqual(set(row_ids) & self.EXCLUDED_CANDIDATE_IDS, set())

        rows_by_id = {row_id: (opt, cmd) for row_id, opt, cmd in rows}
        for row_id, (opt, cmd) in rows_by_id.items():
            with self.subTest(ledger_id=row_id):
                self.assertGreaterEqual(len(opt), 20, f"{row_id} optimization description too short")
                self.assertTrue(cmd, f"{row_id} missing verification command or test")
                self.assertIn("python3", cmd, f"{row_id} verification command must be runnable")

        ag4_desc = rows_by_id["AG-4"][0]
        self.assertIn("researcher", ag4_desc)
        self.assertIn("security", ag4_desc)

    def test_fr_207_readme_ledger_referenced_test_classes_exist_in_phase2_suite(self) -> None:
        # Covers: BR-206, FR-207
        readme_text = (REPO / HDIR_REL / "README.md").read_text(encoding="utf-8")
        _header, rows = _parse_optimizations_table(readme_text)

        suite_path = Path(__file__).resolve()
        suite_tree = ast.parse(suite_path.read_text(encoding="utf-8"), filename=str(suite_path))
        defined_classes = {
            node.name: [
                item.name
                for item in node.body
                if isinstance(item, ast.FunctionDef) and item.name.startswith("test_")
            ]
            for node in suite_tree.body
            if isinstance(node, ast.ClassDef)
        }
        module = sys.modules[__name__]

        referenced_total = 0
        for row_id, _opt, verification in rows:
            matches = re.findall(r"-k\s+([A-Za-z_][A-Za-z0-9_]*)", verification)
            self.assertTrue(matches, f"{row_id} verification command must cite a test class via -k")
            for cls_name in matches:
                referenced_total += 1
                with self.subTest(ledger_id=row_id, test_class=cls_name):
                    self.assertIn(cls_name, defined_classes, f"{cls_name} cited by {row_id} not found in {suite_path.name}")
                    self.assertTrue(defined_classes[cls_name], f"{cls_name} has no test_* methods")
                    cls_obj = getattr(module, cls_name)
                    self.assertTrue(issubclass(cls_obj, unittest.TestCase))
        self.assertGreaterEqual(referenced_total, 5)

    def test_fr_206_render_determinism_and_golden_parity_for_agents_and_plugin(self) -> None:
        # Covers: FR-206, NFR-203
        cfg = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
        overlay = _harness.load_overlay(REPO, "antigravity", cfg=cfg)
        adapter = _harness.load_adapter(REPO, "antigravity")
        golden = json.loads((REPO / HDIR_REL / "install-golden.json").read_text(encoding="utf-8"))

        self.assertEqual(golden.get("harness"), "antigravity")
        commands = golden.get("commands", {})
        self.assertEqual(set(commands.keys()), {"antigravity-project", "antigravity-user"})

        rendered_agents: dict[str, bytes] = {}
        for name in sorted(cfg["agents"]):
            first = adapter.render_agent(REPO, name, cfg, overlay)
            second = adapter.render_agent(REPO, name, cfg, overlay)
            self.assertEqual(first, second, f"render_agent is non-deterministic for {name}")
            rendered_bytes = first.encode("utf-8")
            self.assertEqual((REPO / HDIR_REL / "agents" / f"{name}.md").read_bytes(), rendered_bytes)
            rendered_agents[name] = rendered_bytes

        roots = {"<REPO>": str(REPO.resolve())}
        plugin_entry = parity.file_entry((REPO / HDIR_REL / "plugin.json").read_bytes(), roots)
        hooks_entry = parity.file_entry((REPO / HDIR_REL / "hooks.json").read_bytes(), roots)

        for cmd_name, cmd_data in commands.items():
            prefix = parity.PLUGIN_ROOTS[cmd_name]
            files = cmd_data["files"]
            for name, rendered_bytes in rendered_agents.items():
                key = f"{prefix}agents/{name}.md"
                with self.subTest(command=cmd_name, agent=name):
                    self.assertEqual(files.get(key), parity.file_entry(rendered_bytes, roots))
            with self.subTest(command=cmd_name, file="plugin.json"):
                self.assertEqual(files.get(f"{prefix}plugin.json"), plugin_entry)
            with self.subTest(command=cmd_name, file="hooks.json"):
                self.assertEqual(files.get(f"{prefix}hooks.json"), hooks_entry)
            # Never ships harnesses/ or .claude/ inside the Antigravity plugin dir.
            self.assertFalse(any(f"{prefix}harnesses/" in k for k in files), cmd_name)
            self.assertFalse(any(".claude/" in k for k in files), cmd_name)

        rc, lines = parity.golden(REPO, ("antigravity",), write=False)
        self.assertEqual(rc, 0, "\n".join(lines))

    def test_br_205_hooks_floor_and_no_skill_md_under_antigravity_harness(self) -> None:
        # Covers: BR-201, BR-205, NFR-202
        hooks_path = REPO / HDIR_REL / "hooks.json"
        hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertEqual(
            _harness.validate_hook_wiring("antigravity", hooks_data, "harnesses/antigravity/hooks.json", None),
            [],
        )

        floor = _harness.HOOK_FLOOR["antigravity"]
        top_key = floor["top_key"]
        self.assertEqual(list(hooks_data.keys()), [top_key])
        guard = hooks_data[top_key]
        self.assertIs(guard["enabled"], True)
        self.assertEqual(set(guard.keys()), set(floor["keys"]))
        for event_name in floor["hook_events"]:
            hook = guard[event_name][0]
            self.assertEqual(hook["command"], floor["command"])
            self.assertGreaterEqual(hook["timeout"], floor["timeout_min"])
            self.assertLessEqual(hook["timeout"], floor["timeout_max"])
        pre_tool = guard[floor["matcher_event"]][0]
        self.assertLessEqual(set(floor["required_matcher_tokens"]), set(pre_tool["matcher"].split("|")))
        self.assertEqual(pre_tool["hooks"][0]["command"], floor["command"])

        # Negative check: disabling gate-guard violates the hook floor.
        disabled_hooks = json.loads(json.dumps(hooks_data))
        disabled_hooks[top_key]["enabled"] = False
        self.assertTrue(
            _harness.validate_hook_wiring("antigravity", disabled_hooks, "harnesses/antigravity/hooks.json", None)
        )

        # OC-5 / BR-201: zero SKILL.md files and zero forbidden plugin files under harnesses/antigravity/.
        harness_root = REPO / HDIR_REL
        skill_files = sorted(p.relative_to(REPO).as_posix() for p in harness_root.rglob("SKILL.md"))
        self.assertEqual(skill_files, [], f"unexpected SKILL.md under harnesses/antigravity/: {skill_files}")
        for forbidden in sorted(_harness.FORBIDDEN_PLUGIN_FILES):
            matches = [p.relative_to(REPO).as_posix() for p in harness_root.rglob(forbidden)]
            self.assertEqual(matches, [], f"forbidden plugin file {forbidden!r} found: {matches}")

    def test_nfr_202_cross_harness_isolation_probe_passes(self) -> None:
        # Covers: BR-201, FR-206, NFR-202, NFR-203
        rc, lines = parity.isolation(REPO)
        self.assertEqual(rc, 0, "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
