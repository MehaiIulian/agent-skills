#!/usr/bin/env python3
"""U1: the plain claude-code project install refuses symlinked targets.

Covers BR-1 (a symlinked/outside `<project>/.claude` is refused), FR-1 (symlinked
`skills|agents|rules` resolving outside the base are refused), FR-2 (every write/removal
destination is checked up front, so there is never a partial install or uninstall) and
NFR-1 (normal installs stay byte-identical; `--target-dir` gets FR-1/FR-2 but not BR-1).

Every run uses temp dirs and a temp HOME (os.environ and Path.home are patched), so the
real ~/.claude is never read or written.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install  # noqa: E402
sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402

# Last commit before this guard (fix/plain-install-symlink-guard): the golden "old" installer.
PRE_GUARD_BASELINE = "d1bfb52"
OLD_SCRIPTS = ("install.py", "_frontmatter.py", "_tuning.py")

# (uninstall, with_hooks, dry_run) — every plain-path mode.
MODES = [(u, h, d) for u in (False, True) for h in (False, True) for d in (False, True)]


def snapshot(root: Path, rebase: tuple[Path, Path] | None = None,
             standalone_dir: str | None = None) -> dict[str, tuple[str, str]]:
    """Every entry under `root` (symlinks recorded by target, never followed) -> (kind, data).

    `rebase=(old, new)` rewrites path `old` to `new` in file bytes before hashing (legacy runs
    read a PHASE1-format repo copy, ADR-007).

    `standalone_dir` (an agents dir relative to `root`) drops the pinned standalone lines from the
    role files there before hashing (`H.strip_standalone`); only for the current installer's side."""
    out: dict[str, tuple[str, str]] = {}
    if not os.path.lexists(root):
        return out

    def walk(path: Path) -> None:
        for entry in sorted(os.scandir(path), key=lambda e: e.name):
            p = Path(entry.path)
            rel = p.relative_to(root).as_posix()
            if entry.is_symlink():
                out[rel] = ("link", os.readlink(p))
            elif entry.is_dir():
                out[rel] = ("dir", "")
                walk(p)
            else:
                data = p.read_bytes() if rebase is None else H.rebase_paths(p.read_bytes(), *rebase)
                if standalone_dir is not None:
                    data = H.strip_standalone(rel, data, standalone_dir)
                out[rel] = ("file", hashlib.sha256(data).hexdigest())

    if root.is_symlink():
        out["."] = ("link", os.readlink(root))
    else:
        walk(root)
    return out


def populate_outside(outside: Path) -> None:
    """Sentinel files where a real ~/.claude would hold the user's own content."""
    for rel, text in {
        "skills/workflow/SKILL.md": "user workflow skill\n",
        "agents/orchestrator.md": "user orchestrator agent\n",
        "rules/aidlc.md": "user rule\n",
        "settings.json": '{"permissions": {"allow": ["Bash(ls)"]}}\n',
    }.items():
        path = outside / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def cli_args(project: Path | None, uninstall: bool, hooks: bool, dry: bool, *extra: str) -> list[str]:
    args = ["claude-code"]
    if project is not None:
        args += ["--project", str(project)]
    args += list(extra)
    if uninstall:
        args.append("--uninstall")
    if hooks:
        args.append("--with-hooks")
    if dry:
        args.append("--dry-run")
    return args


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        home = mock.patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def fresh(self, name: str) -> tuple[Path, Path]:
        """A new `(project, outside)` pair; `outside` holds the sentinel tree."""
        root = self.tmp / name
        project = root / "proj"
        outside = root / "outside"
        project.mkdir(parents=True)
        populate_outside(outside)
        return project, outside

    def run_main(self, args: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = install.main(args)
        return code, out.getvalue(), err.getvalue()

    def assert_refused(self, args: list[str], *trees: Path) -> None:
        """`main(args)` exits 1 with `Error (claude-code):` and leaves every tree in `trees` as is."""
        before = {t: snapshot(t) for t in trees}
        code, out, err = self.run_main(args)
        self.assertEqual(code, 1, msg=f"{args}\nstdout={out}\nstderr={err}")
        self.assertTrue(err.startswith("Error (claude-code):"), msg=err)
        self.assertNotIn("[claude-code]", out)
        for t in trees:
            self.assertEqual(snapshot(t), before[t], msg=f"{t} changed by {args}")
        self.assertEqual(snapshot(self.home), {}, msg="temp HOME was written")


class TestSymlinkedProjectBase(_Case):
    def test_br_1_symlinked_dot_claude_refused_in_every_mode(self) -> None:
        # Covers: BR-1, FR-2 — install/uninstall, +/- hooks, +/- dry-run: exit 1, nothing touched.
        for i, (uninstall, hooks, dry) in enumerate(MODES):
            with self.subTest(uninstall=uninstall, hooks=hooks, dry_run=dry):
                project, outside = self.fresh(f"m{i}")
                (project / ".claude").symlink_to(outside, target_is_directory=True)
                self.assert_refused(cli_args(project, uninstall, hooks, dry), project, outside)
                self.assertEqual(snapshot(project), {".claude": ("link", str(outside))})

    def test_br_1_dot_claude_resolving_outside_project_refused(self) -> None:
        # Covers: BR-1 — `.claude` -> `<project>/sub` (inside), but `sub` -> outside: chained escape refused.
        project, outside = self.fresh("parent")
        (project / "sub").symlink_to(outside, target_is_directory=True)
        (project / ".claude").symlink_to(project / "sub", target_is_directory=True)
        for uninstall in (False, True):
            with self.subTest(uninstall=uninstall):
                self.assert_refused(cli_args(project, uninstall, False, False), project, outside)

    def test_br_1_manifest_in_symlinked_dot_claude_still_refused_on_uninstall(self) -> None:
        # Covers: BR-1 — uninstall validates before any removal, manifest or not.
        project, outside = self.fresh("manifest")
        (outside / H.cc().MANIFEST_FILE).write_text('{"version": 1}\n', encoding="utf-8")
        (project / ".claude").symlink_to(outside, target_is_directory=True)
        self.assert_refused(cli_args(project, True, True, False), project, outside)


class TestSymlinkedComponentDirs(_Case):
    def test_fr_1_symlinked_component_dir_refused(self) -> None:
        # Covers: FR-1 — skills/agents/rules symlinked outside the base: install and uninstall refused.
        for comp in H._install_lib.COMPONENT_DIRS:
            for uninstall in (False, True):
                for hooks in (False, True):
                    with self.subTest(component=comp, uninstall=uninstall, hooks=hooks):
                        project, outside = self.fresh(f"{comp}-{uninstall}-{hooks}")
                        base = project / ".claude"
                        base.mkdir()
                        (base / comp).symlink_to(outside / comp, target_is_directory=True)
                        self.assert_refused(cli_args(project, uninstall, hooks, False), project, outside)

    def test_fr_1_symlinked_component_dir_refused_even_when_not_selected(self) -> None:
        # Covers: FR-1 — mirrors the tuned path: the check does not depend on --only.
        project, outside = self.fresh("only")
        base = project / ".claude"
        base.mkdir()
        (base / "skills").symlink_to(outside / "skills", target_is_directory=True)
        self.assert_refused(cli_args(project, False, False, False, "--only", "agents"), project, outside)

    def test_fr_1_component_dir_symlinked_inside_base_allowed(self) -> None:
        # Covers: FR-1, NFR-1 — a symlink that stays inside the base is not an escape.
        project, _ = self.fresh("inside")
        base = project / ".claude"
        (base / "real-agents").mkdir(parents=True)
        (base / "agents").symlink_to(base / "real-agents", target_is_directory=True)
        code, _, err = self.run_main(cli_args(project, False, False, False, "--only", "agents"))
        self.assertEqual(code, 0, msg=err)
        self.assertTrue((base / "real-agents" / "orchestrator.md").is_file())


class TestSymlinkedDestinations(_Case):
    def _symlinked_file_case(self, name: str, rel: str, outside_rel: str, hooks: bool) -> None:
        for uninstall in (False, True):
            with self.subTest(file=rel, uninstall=uninstall):
                project, outside = self.fresh(f"{name}-{uninstall}")
                base = project / ".claude"
                (base / rel).parent.mkdir(parents=True, exist_ok=True)
                (base / rel).symlink_to(outside / outside_rel)
                self.assert_refused(cli_args(project, uninstall, hooks, False), project, outside)
                # No partial install: only the pre-existing symlink (and its parent dirs) exist.
                expected = {Path(rel).as_posix()} | {p.as_posix() for p in Path(rel).parents if str(p) != "."}
                self.assertEqual(set(snapshot(base)), expected)

    def test_fr_2_symlinked_agent_file_refused_without_partial_install(self) -> None:
        # Covers: FR-2 — agent files are checked with follow=True before any skill is copied.
        self._symlinked_file_case("agent", "agents/orchestrator.md", "agents/orchestrator.md", False)

    def test_fr_2_symlinked_rule_file_refused_without_partial_install(self) -> None:
        # Covers: FR-2 — the rule file is checked with follow=True.
        self._symlinked_file_case("rule", "rules/aidlc.md", "rules/aidlc.md", False)

    def test_fr_2_symlinked_settings_refused_with_hooks(self) -> None:
        # Covers: FR-2 — with hooks, settings.json is checked with follow=True.
        self._symlinked_file_case("settings", "settings.json", "settings.json", True)

    def test_fr_2_symlinked_settings_ignored_without_hooks(self) -> None:
        # Covers: FR-2, NFR-1 — only destinations of selected components are checked.
        project, outside = self.fresh("settings-nohooks")
        base = project / ".claude"
        base.mkdir()
        (base / "settings.json").symlink_to(outside / "settings.json")
        before = snapshot(outside)
        code, _, err = self.run_main(cli_args(project, False, False, False))
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(snapshot(outside), before)
        self.assertTrue((base / "rules" / "aidlc.md").is_file())

    def test_fr_2_symlinked_skill_entry_is_replaced_not_followed(self) -> None:
        # Covers: FR-2 — skill entries use follow=False: a symlinked skill (what --method symlink
        # creates) is unlinked/replaced on reinstall and unlinked on uninstall; its target survives.
        project, outside = self.fresh("skill-entry")
        base = project / ".claude"
        (base / "skills").mkdir(parents=True)
        (base / "skills" / "workflow").symlink_to(outside / "skills" / "workflow", target_is_directory=True)
        before = snapshot(outside)
        code, _, err = self.run_main(cli_args(project, False, False, False))
        self.assertEqual(code, 0, msg=err)
        self.assertFalse((base / "skills" / "workflow").is_symlink())
        self.assertTrue((base / "skills" / "workflow" / "SKILL.md").is_file())
        self.assertEqual(snapshot(outside), before)

        shutil.rmtree(base / "skills" / "workflow")
        (base / "skills" / "workflow").symlink_to(outside / "skills" / "workflow", target_is_directory=True)
        code, _, err = self.run_main(cli_args(project, True, False, False))
        self.assertEqual(code, 0, msg=err)
        self.assertFalse(os.path.lexists(base / "skills" / "workflow"))
        self.assertEqual(snapshot(outside), before)

    def test_fr_2_method_symlink_round_trip_still_works(self) -> None:
        # Covers: FR-2, NFR-1 — --method symlink install, reinstall and uninstall are unaffected.
        project, _ = self.fresh("method-symlink")
        base = project / ".claude"
        repo_skills = snapshot(REPO_ROOT / "skills")
        for args in (
            cli_args(project, False, False, False, "--method", "symlink"),
            cli_args(project, False, False, False, "--method", "symlink"),
        ):
            code, _, err = self.run_main(args)
            self.assertEqual(code, 0, msg=err)
        self.assertTrue((base / "skills" / "workflow").is_symlink())
        code, _, err = self.run_main(cli_args(project, True, False, False))
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(list((base / "skills").iterdir()), [])
        self.assertEqual(snapshot(REPO_ROOT / "skills"), repo_skills)


class TestMidRunEscape(_Case):
    """H1: a destination that resolves inside the base up front but escapes after an earlier
    write (the skills step replaces `skills/workflow`) is refused right before its own write."""

    DEPTH = 30  # `.claude/d/1/.../30`: deep enough that UPS `..` from it stay inside the base
    UPS = 4  # from `.claude/skills/workflow` (copy) or `<root>/x/repo/skills/workflow` (symlink) -> `<root>`

    def _repo_copy(self, root: Path) -> Path:
        """A temp copy of the AI-DLC repo used as --repo-root, so the real worktree is never at risk."""
        repo = root / "x" / "repo"
        shutil.copytree(
            REPO_ROOT, repo,
            ignore=shutil.ignore_patterns(".git", ".aidlc", ".claude", "__pycache__", "tests", "docs"),
        )
        return repo

    def _h1_chain(self, name: str) -> tuple[Path, Path, Path, Path]:
        """`(root, project, outside, repo)` with the H1 symlink chain planted in `<project>/.claude`."""
        project, outside = self.fresh(name)
        root = project.parent
        repo = self._repo_copy(root)
        base = project / ".claude"
        deep = base / "d" / Path(*(str(i) for i in range(1, self.DEPTH + 1)))
        deep.mkdir(parents=True)
        (base / "skills").mkdir()
        (base / "skills" / "workflow").symlink_to(os.path.relpath(deep, base / "skills"), target_is_directory=True)
        hop = "skills/workflow/" + "../" * self.UPS + outside.name
        (base / "agents").symlink_to(f"{hop}/agents", target_is_directory=True)
        (base / "rules").symlink_to(f"{hop}/rules", target_is_directory=True)
        (base / "settings.json").symlink_to(f"{hop}/settings.json")
        # Precondition: up front everything resolves inside the base (the static check passes).
        for rel in ("agents/orchestrator.md", "rules/aidlc.md", "settings.json"):
            self.assertTrue(H._install_lib._within(base / rel, base.resolve()), msg=rel)
        return root, project, outside, repo

    def _assert_mid_run_refusal(self, method: str) -> None:
        root, project, outside, repo = self._h1_chain(f"h1-{method}")
        base = project / ".claude"
        real_repo = {p: snapshot(REPO_ROOT / p) for p in (".claude", "rules", "agents", "skills")}
        outside_before, repo_before = snapshot(outside), snapshot(repo)
        project_before = snapshot(project)
        root_entries = sorted(os.listdir(root))
        args = [
            "claude-code", "--project", str(project), "--with-hooks",
            "--method", method, "--repo-root", str(repo),
        ]
        code, out, err = self.run_main(args)
        self.assertEqual(code, 1, msg=f"stdout={out}\nstderr={err}")
        self.assertTrue(err.startswith("Error (claude-code):"), msg=err)
        # Nothing outside the project changed or was created.
        self.assertEqual(snapshot(outside), outside_before)
        self.assertEqual(sorted(os.listdir(root)), root_entries)
        self.assertEqual(snapshot(repo), repo_before)
        self.assertEqual({p: snapshot(REPO_ROOT / p) for p in real_repo}, real_repo)
        self.assertEqual(snapshot(self.home), {}, msg="temp HOME was written")
        # Inside the project only skill entries may have been written before the refusal.
        after = snapshot(project)
        changed = {k for k in set(after) | set(project_before) if after.get(k) != project_before.get(k)}
        self.assertTrue(all(k.startswith(".claude/skills/") for k in changed), msg=sorted(changed))

    def test_fr_2_mid_run_escape_refused_copy_method(self) -> None:
        # Covers: FR-2 — the copied skills/workflow re-points agents/rules/settings outside: refused.
        self._assert_mid_run_refusal("copy")

    def test_fr_2_mid_run_escape_refused_symlink_method(self) -> None:
        # Covers: FR-2 — the skills/workflow link into the home re-points them outside: refused.
        self._assert_mid_run_refusal("symlink")


class TestTargetDir(_Case):
    def test_fr_1_target_dir_with_symlinked_skills_refused(self) -> None:
        # Covers: FR-1, NFR-1 — FR-1 applies to --project with --target-dir.
        for uninstall in (False, True):
            with self.subTest(uninstall=uninstall):
                project, outside = self.fresh(f"td-{uninstall}")
                target = self.tmp / f"td-{uninstall}" / "target"
                target.mkdir()
                (target / "skills").symlink_to(outside / "skills", target_is_directory=True)
                args = cli_args(project, uninstall, False, False, "--target-dir", str(target))
                self.assert_refused(args, project, outside, target)

    def test_fr_2_target_dir_with_symlinked_agent_file_refused(self) -> None:
        # Covers: FR-2, NFR-1 — FR-2 applies to --project with --target-dir.
        project, outside = self.fresh("td-agent")
        target = self.tmp / "td-agent" / "target"
        (target / "agents").mkdir(parents=True)
        (target / "agents" / "orchestrator.md").symlink_to(outside / "agents" / "orchestrator.md")
        args = cli_args(project, False, False, False, "--target-dir", str(target))
        self.assert_refused(args, project, outside, target)

    def test_nfr_1_symlinked_target_dir_itself_still_allowed(self) -> None:
        # Covers: NFR-1 — BR-1 is not applied to an explicit --target-dir, even a symlink.
        project, _ = self.fresh("td-link")
        real = self.tmp / "td-link" / "real"
        real.mkdir()
        link = self.tmp / "td-link" / "link"
        link.symlink_to(real, target_is_directory=True)
        code, _, err = self.run_main(cli_args(project, False, True, False, "--target-dir", str(link)))
        self.assertEqual(code, 0, msg=err)
        self.assertTrue((real / "rules" / "aidlc.md").is_file())
        self.assertTrue((real / "skills" / "workflow" / "SKILL.md").is_file())
        self.assertTrue((real / "settings.json").is_file())
        code, _, err = self.run_main(cli_args(project, True, True, False, "--target-dir", str(link)))
        self.assertEqual(code, 0, msg=err)
        self.assertFalse((real / "rules" / "aidlc.md").exists())


class TestSelfInstall(_Case):
    def test_nfr_1_self_install_dry_run_still_works(self) -> None:
        # Covers: NFR-1 — the AI-DLC home itself passes the checks (dry-run: nothing written).
        before = snapshot(REPO_ROOT / ".claude")
        for uninstall in (False, True):
            with self.subTest(uninstall=uninstall):
                code, out, err = self.run_main(cli_args(REPO_ROOT, uninstall, True, True))
                self.assertEqual(code, 0, msg=err)
                self.assertIn("[claude-code]", out)
        self.assertEqual(snapshot(REPO_ROOT / ".claude"), before)


class TestNormalInstallUnchanged(_Case):
    def _old_scripts(self) -> Path:
        """Write the PRE_GUARD_BASELINE installer into a temp dir, or skip."""
        if shutil.which("git") is None:
            self.skipTest("git not available")
        probe = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "cat-file", "-e", f"{PRE_GUARD_BASELINE}^{{commit}}"],
            capture_output=True, check=False, env=H.git_env(),
        )
        if probe.returncode != 0:
            self.skipTest(f"baseline commit {PRE_GUARD_BASELINE} not available (shallow clone?)")
        dest = self.tmp / "old" / "scripts"
        dest.mkdir(parents=True)
        for name in OLD_SCRIPTS:
            shown = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "show", f"{PRE_GUARD_BASELINE}:scripts/{name}"],
                text=True, capture_output=True, check=False, env=H.git_env(),
            )
            if shown.returncode != 0:
                self.skipTest(f"scripts/{name} not readable at {PRE_GUARD_BASELINE}")
            (dest / name).write_text(shown.stdout, encoding="utf-8")
        return dest

    def _run(self, script: Path, args: list[str], home: Path,
             repo_root: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args, "--repo-root", str(repo_root)],
            cwd=str(repo_root), env={**H.git_env(), "HOME": str(home)},
            text=True, capture_output=True, check=False,
        )

    def _legacy_repo(self) -> Path:
        """ADR-007: the baseline installer reads a PHASE1-format copy (agents/ + config runtime)."""
        return H.phase1_repo_copy(self.tmp / "legacy-repo", REPO_ROOT)

    def test_nfr_1_project_install_and_uninstall_match_pre_guard_installer(self) -> None:
        # Covers: NFR-1 — install, reinstall, dry-run and uninstall (+/- hooks): same files and output.
        # Covers: FR-3 — only the pinned standalone lines are ignored, on the current installer's side.
        old_script = self._old_scripts() / "install.py"
        new_script = SCRIPTS_DIR / "install.py"
        legacy_repo = self._legacy_repo()
        sequence = [
            (False, False, True), (False, False, False), (False, True, False), (False, True, False),
            (True, True, True), (True, False, False), (False, True, False), (True, True, False),
        ]
        roots = {}
        for label, script in (("old", old_script), ("new", new_script)):
            root = self.tmp / f"golden-{label}"
            (root / "proj").mkdir(parents=True)
            (root / "home").mkdir()
            roots[label] = (root, script)
        for step, (uninstall, hooks, dry) in enumerate(sequence):
            results = {}
            for label, (root, script) in roots.items():
                repo = legacy_repo if label == "old" else REPO_ROOT
                proc = self._run(script, cli_args(root / "proj", uninstall, hooks, dry), root / "home", repo)
                self.assertEqual(proc.returncode, 0, msg=f"{label} step {step}: {proc.stderr}")
                agents = ".claude/agents" if label == "new" else None
                results[label] = H.rebase_paths((
                    proc.stdout.replace(str(root), "R"),
                    snapshot(root / "proj", (repo, REPO_ROOT), agents),
                    snapshot(root / "home", (repo, REPO_ROOT), agents),
                ), repo, REPO_ROOT)
            self.assertEqual(results["new"], results["old"], msg=f"step {step}: {sequence[step]}")

    def test_nfr_1_user_scope_matches_pre_guard_installer(self) -> None:
        # Covers: NFR-1 — user scope (temp HOME) and --target-dir without --project are unchanged.
        # Covers: FR-3 — only the pinned standalone lines are ignored, on the current installer's side.
        old_script = self._old_scripts() / "install.py"
        new_script = SCRIPTS_DIR / "install.py"
        legacy_repo = self._legacy_repo()
        for extra in ((), ("--target-dir", "TD")):
            for uninstall in (False, True):
                with self.subTest(extra=extra, uninstall=uninstall):
                    results = {}
                    for label, script in (("old", old_script), ("new", new_script)):
                        root = self.tmp / f"user-{label}-{len(extra)}"
                        home = root / "home"
                        home.mkdir(parents=True, exist_ok=True)
                        args = [a.replace("TD", str(root / "td")) for a in extra]
                        repo = legacy_repo if label == "old" else REPO_ROOT
                        proc = self._run(script, cli_args(None, uninstall, True, False, *args), home, repo)
                        self.assertEqual(proc.returncode, 0, msg=f"{label}: {proc.stderr}")
                        agents = ("td/agents" if extra else "home/.claude/agents") if label == "new" else None
                        results[label] = H.rebase_paths(
                            (proc.stdout.replace(str(root), "R"), snapshot(root, (repo, REPO_ROOT), agents)),
                            repo, REPO_ROOT)
                    self.assertEqual(results["new"], results["old"])


if __name__ == "__main__":
    unittest.main()
