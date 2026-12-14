"""Claude Code adapter + overlay (unit U4).

Covers: BR-3, BR-6, BR-9, BR-10, BR-13, BR-14, BR-15, FR-5, FR-14, FR-15, NFR-5, NFR-6 (D7, D8, N12).

Parity: for each scenario the adapter's log lines, file tree and return values equal today's
`scripts/install.py` output, run in the same temp directory (paths appear in logs and files).
Runs in a child process via core `run_harness_suites`, or directly with
`python3 -m unittest discover -s harnesses/claude-code/tests -t .`. Never writes the real $HOME.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
HARNESS = REPO / "harnesses" / "claude-code"
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import _frontmatter  # noqa: E402
import _harness  # noqa: E402
import _install_lib  # noqa: E402
import _render  # noqa: E402
import _tuning  # noqa: E402
import install  # noqa: E402  (today's behaviour, the parity reference)
import tune  # noqa: E402

CFG = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
OVERLAY = _harness.load_overlay(REPO, "claude-code", cfg=CFG)
ADAPTER = _harness.load_adapter(REPO, "claude-code")
DEFAULT_COMPONENTS = frozenset({"skills", "agents", "rules"})
WITH_HOOKS = DEFAULT_COMPONENTS | {"hooks"}
ALL_COMPONENTS = frozenset({"skills", "agents", "rules", "hooks"})
BOUND_SKILLS = sorted({s for a in CFG["agents"].values() if a["enabled"] for s in a["skills"]})
NEEDED_WITHOUT_OPERATOR = sorted(
    {s for n, a in CFG["agents"].items() if a["enabled"] and n != "operator" for s in a["skills"]}
)
TUNING = {
    "version": 1,
    "agents": {"operator": {"enabled": False}, "developer": {"model": "pro", "custom_instructions": ["Keep commits small."]}},
    "orchestration": {"max_parallel_subagents": 2},
    "skills": NEEDED_WITHOUT_OPERATOR,
}
REPO_COPY_ENTRIES = ("agents", "config", "rules", "skills", "scripts", "harnesses")


def snapshot(root: Path) -> dict[str, Any]:
    """Relative path -> ('dir',) / ('link', target) / ('file', bytes) for everything under root."""
    out: dict[str, Any] = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        for name in sorted(dirnames + filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path))
            elif path.is_dir():
                out[rel] = ("dir",)
            else:
                out[rel] = ("file", path.read_bytes())
    return out


def write_tuning(project: Path, data: dict[str, Any]) -> None:
    path = project / ".aidlc" / "tuning.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def copy_repo(dst: Path) -> Path:
    dst.mkdir(parents=True)
    for entry in REPO_COPY_ENTRIES:
        shutil.copytree(REPO / entry, dst / entry, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dst


def legacy_install(repo: Path, **kw: Any) -> list[str]:
    return install.install_claude_code(
        repo_root=repo, scope=kw.get("scope", "project"), project=kw.get("project"),
        target_dir=kw.get("target_dir"), method=kw.get("method", "copy"), dry_run=kw.get("dry_run", False),
        uninstall=kw.get("uninstall", False), force=kw.get("force", False), components=kw.get("components"),
        **({"skills": list(kw["skills"])} if kw.get("skills") is not None else {}),
    )


def adapter_install(repo: Path, **kw: Any) -> list[str]:
    cfg = json.loads((repo / "config" / "config.json").read_text(encoding="utf-8"))
    overlay = _harness.load_overlay(repo, "claude-code", cfg=cfg)
    skills = kw.get("skills")
    req = _harness.InstallRequest(
        repo_root=repo, scope=kw.get("scope", "project"), project=kw.get("project"),
        target_dir=kw.get("target_dir"), method=kw.get("method", "copy"), dry_run=kw.get("dry_run", False),
        uninstall=kw.get("uninstall", False), force=kw.get("force", False), components=kw.get("components"),
        skills=tuple(skills) if skills is not None else None, overlay=overlay, cfg=cfg,
    )
    return _harness.call_adapter(ADAPTER, "install", req)


def outcome(fn: Callable[[], Any]) -> Any:
    try:
        return ("ok", fn())
    except ValueError as exc:
        return ("error", str(exc))


class ParityCase(unittest.TestCase):
    """Run the same scenario with install.py and the adapter in the same temp dir; compare."""

    def run_both(self, scenario: Callable[[Path, Callable[..., list[str]]], Any]) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "w"
            results = []
            for runner in (legacy_install, adapter_install):
                if work.exists():
                    shutil.rmtree(work)
                work.mkdir()
                home = work / "home"
                home.mkdir()
                with mock.patch.dict(os.environ, {"HOME": str(home)}):
                    value = scenario(work, runner)
                results.append((value, snapshot(work)))
            (legacy_value, legacy_tree), (new_value, new_tree) = results
            self.assertIn("ok", [v[0] for v in legacy_value], msg="scenario never ran an install")
            self.assertEqual(new_value, legacy_value)
            self.assertEqual(sorted(new_tree), sorted(legacy_tree))
            for rel in legacy_tree:
                self.assertEqual(new_tree[rel], legacy_tree[rel], msg=rel)


class TestInstallParity(ParityCase):
    """FR-5/NFR-5: adapter output == today's install.py output (temp dirs only)."""

    def test_user_scope_default_and_hooks(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            return [
                outcome(lambda: run(REPO, scope="user")),
                outcome(lambda: run(REPO, scope="user", components=WITH_HOOKS)),
                outcome(lambda: run(REPO, scope="user", components=WITH_HOOKS, uninstall=True)),
            ]
        self.run_both(scenario)

    def test_project_with_hooks_symlink_and_dry_run(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            proj.mkdir()
            settings = proj / ".claude" / "settings.json"
            settings.parent.mkdir()
            settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}))
            return [
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS, dry_run=True)),
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=proj, method="symlink", force=True)),
                outcome(lambda: run(REPO, target_dir=work / "td", scope="project", project=proj,
                                    components=frozenset({"agents", "hooks"}))),
            ]
        self.run_both(scenario)

    def test_self_install(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            repo = copy_repo(work / "agent-skills")
            write_tuning(repo, TUNING)
            return [
                outcome(lambda: run(repo, project=repo, components=WITH_HOOKS)),
                outcome(lambda: run(repo, project=repo, skills=BOUND_SKILLS)),
                outcome(lambda: run(repo, project=repo, components=frozenset({"agents"}), uninstall=True)),
            ]
        self.run_both(scenario)

    def test_tuned_project(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            write_tuning(proj, TUNING)
            return [
                outcome(lambda: run(REPO, project=proj, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=proj, components=frozenset({"agents"}), dry_run=True)),
                outcome(lambda: run(REPO, project=proj)),
            ]
        self.run_both(scenario)

    def test_skills_option_and_errors(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj = work / "proj"
            proj.mkdir()
            return [
                outcome(lambda: run(REPO, project=proj, skills=BOUND_SKILLS)),
                outcome(lambda: run(REPO, project=proj, skills=["workflow"])),
                outcome(lambda: run(REPO, project=proj, skills=["nope"])),
                outcome(lambda: run(REPO, scope="user", skills=BOUND_SKILLS)),
                outcome(lambda: run(REPO, project=proj, skills=BOUND_SKILLS, uninstall=True)),
                outcome(lambda: run(REPO, scope="project")),
            ]
        self.run_both(scenario)

    def test_uninstall_plain_and_managed(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            plain, tuned = work / "plain", work / "tuned"
            plain.mkdir()
            write_tuning(tuned, TUNING)
            return [
                outcome(lambda: run(REPO, project=plain, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=plain, components=ALL_COMPONENTS, uninstall=True, dry_run=True)),
                outcome(lambda: run(REPO, project=plain, components=ALL_COMPONENTS, uninstall=True)),
                outcome(lambda: run(REPO, project=plain, uninstall=True)),
                outcome(lambda: run(REPO, project=tuned, components=WITH_HOOKS)),
                outcome(lambda: run(REPO, project=tuned, components=frozenset({"skills"}), uninstall=True)),
                outcome(lambda: run(REPO, project=tuned, components=ALL_COMPONENTS, uninstall=True)),
            ]
        self.run_both(scenario)

    def test_symlinked_claude_dir_is_refused(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            proj, outside = work / "proj", work / "outside"
            proj.mkdir()
            outside.mkdir()
            (proj / ".claude").symlink_to(outside)
            write_tuning(work / "tuned", TUNING)
            (work / "tuned" / ".claude").symlink_to(outside, target_is_directory=True)
            return [outcome(lambda: run(REPO, project=proj)), outcome(lambda: run(REPO, project=work / "tuned")),
                    outcome(lambda: run(REPO, project=proj, target_dir=work / "td"))]
        self.run_both(scenario)


class TestSyncProject(ParityCase):
    """FR-15: `sync_project` == today's `install.sync_project_install`."""

    def test_sync_project_parity(self) -> None:
        def scenario(work: Path, run: Callable[..., list[str]]) -> Any:
            legacy = run is legacy_install
            proj = work / "proj"
            write_tuning(proj, TUNING)
            plain = work / "plain"
            plain.mkdir()

            def sync(project: Path, check: bool = False, dry_run: bool = False) -> Any:
                if legacy:
                    return outcome(lambda: install.sync_project_install(REPO, project, check, dry_run))
                return outcome(lambda: _harness.call_adapter(ADAPTER, "sync_project", REPO, project, check, dry_run, OVERLAY))

            out = [outcome(lambda: run(REPO, project=proj, skills=NEEDED_WITHOUT_OPERATOR, components=WITH_HOOKS))]
            out.append(sync(proj, check=True))
            (proj / ".claude" / "agents" / "developer.md").write_text("stale", encoding="utf-8")
            shutil.rmtree(proj / ".claude" / "skills" / NEEDED_WITHOUT_OPERATOR[0])
            write_tuning(proj, {**TUNING, "agents": {"operator": {"enabled": False}, "architect": {"model": "flash"}}})
            out += [sync(proj, check=True), sync(proj, dry_run=True), sync(proj), sync(proj, check=True)]
            out += [sync(plain), sync(REPO)]
            write_tuning(proj, {"version": 1, "agents": {"nope": {}}})
            out.append(sync(proj))
            return out
        self.run_both(scenario)


class TestOverlayDefaults(unittest.TestCase):
    """BR-9/BR-10: default overlay == today's constants and passes the core validator."""

    def test_overlay_files_validate_and_match(self) -> None:
        for name in ("overlay.json", "overlay.defaults.json"):
            data = json.loads((HARNESS / name).read_text(encoding="utf-8"))
            report = _harness.validate_overlay(f"harnesses/claude-code/{name}", data, "claude-code", CFG)
            self.assertEqual((report.errors, report.warnings), ([], []), msg=name)
            self.assertTrue((HARNESS / name).read_bytes().isascii(), msg=name)
        self.assertEqual(_harness.thaw(_harness.load_overlay(REPO, "claude-code", defaults=True, cfg=CFG)),
                         _harness.thaw(OVERLAY))

    def test_tool_map_model_map_and_label_equal_install_constants(self) -> None:
        plain = _harness.thaw(OVERLAY)
        got = [(tool, entry["native"], entry["note"]) for tool, entry in plain["tools"]["map"].items()]
        want = [(tool, list(n), note) for tool, (n, note) in install.HARNESS_TOOL_MAPS["claude-code"].items()]
        self.assertEqual(got, want)  # order + notes
        self.assertEqual(plain["models"]["tier_map"], install.CLAUDE_MODEL_MAP)
        self.assertEqual(plain["tools"]["label"], install.HARNESS_LABELS["claude-code"])

    def test_hook_entries_equal_install(self) -> None:
        for scope, project in (("project", REPO), ("project", Path("/tmp/x")), ("user", None)):
            cmd = _install_lib.gate_guard_command(REPO, project, scope, None)
            self.assertEqual(cmd, install.claude_hook_command(REPO, project, scope, None))
            self.assertEqual(ADAPTER.hook_entries(cmd, OVERLAY), install._claude_hook_entries(cmd))
            settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "keep"}]}]}}
            merged = ADAPTER.merge_hooks(settings, cmd, OVERLAY)
            self.assertEqual(merged, install.merge_claude_hooks(settings, cmd))
            self.assertEqual(ADAPTER.merge_hooks(merged, None, OVERLAY), install.merge_claude_hooks(merged, None))

    def test_execution_policy_line_is_a_frozen_constant(self) -> None:
        # D7: the Claude tuning block keeps the Execution Policy line from a constant, not config.
        self.assertEqual(ADAPTER.EXECUTION_POLICY, "sandbox")
        self.assertEqual(ADAPTER.RUNTIME_LINES, (_render.execution_policy_line("sandbox"),))
        self.assertIsInstance(ADAPTER.RUNTIME_LINES, tuple)


class TestAdapterContract(unittest.TestCase):
    """BR-13a/N12, FR-14: module constants, generated artifacts, custom agent files."""

    def test_constants(self) -> None:
        self.assertEqual(ADAPTER.NAME, "claude-code")
        self.assertEqual(ADAPTER.LABEL, "Claude Code")
        self.assertEqual(ADAPTER.CLI_FEATURES, frozenset({"components", "skills"}))
        for attr in ("install", "generated_artifacts", "validate", "sync_project",
                     "project_install_hint", "custom_agent_files"):
            self.assertTrue(callable(getattr(ADAPTER, attr)), msg=attr)

    def test_settings_artifact_equals_tracked_bytes(self) -> None:
        arts = _harness.call_adapter(ADAPTER, "generated_artifacts", REPO, CFG, OVERLAY)
        value = arts[Path(".claude/settings.json")]
        self.assertIsInstance(value, str)
        self.assertEqual(value.encode("utf-8"), (REPO / ".claude" / "settings.json").read_bytes())
        cmd = _install_lib.gate_guard_command(REPO, REPO, "project", None)
        self.assertEqual(_harness.check_claude_settings(json.loads(value), ".claude/settings.json", cmd,
                                                        _install_lib._trusted_deny(REPO), tracked=True), [])
        for path, text in arts.items():
            _harness.check_artifact_path(REPO, "claude-code", path, set(CFG["agents"]), value=text)

    def test_agent_artifacts_iff_dir_exists_and_match_tune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "agent-skills")
            cfg = json.loads((repo / "config" / "config.json").read_text(encoding="utf-8"))
            arts = ADAPTER.generated_artifacts(repo, cfg, OVERLAY)
            self.assertEqual(list(arts), [Path(".claude/settings.json")])
            (repo / ".claude" / "agents").mkdir(parents=True)
            cfg["agents"]["researcher"]["enabled"] = False
            arts = ADAPTER.generated_artifacts(repo, cfg, OVERLAY)
            self.assertEqual(set(arts), {Path(".claude/settings.json")} | {Path(f".claude/agents/{n}.md") for n in cfg["agents"]})
            self.assertIsNone(arts[Path(".claude/agents/researcher.md")])
            # Same files as today's tune.py `_sync_claude_agents` writes.
            rendered = {n: tune.render_agent_document(n, s, cfg, existing_text=(repo / "agents" / f"{n}.md").read_text(encoding="utf-8"))
                        for n, s in cfg["agents"].items()}
            tune._sync_claude_agents(repo, cfg, rendered, write=True)
            for name in cfg["agents"]:
                path = repo / ".claude" / "agents" / f"{name}.md"
                want = path.read_text(encoding="utf-8") if path.is_file() else None
                self.assertEqual(arts[Path(f".claude/agents/{name}.md")], want, msg=name)
            for path, text in arts.items():
                _harness.check_artifact_path(repo, "claude-code", path, set(cfg["agents"]), value=text)

    def test_installed_agents_carry_floor_natives(self) -> None:
        # BR-6/BR-10: translated tools keep floor natives; read-only roles get no write/spawn natives.
        for name, spec in CFG["agents"].items():
            text = ADAPTER.render_agent(REPO, name, spec, CFG, OVERLAY)
            fm, _ = _frontmatter.parse_frontmatter(text)
            self.assertEqual(_harness.check_native_tools(name, fm["tools"], OVERLAY["tools"]["map"]), [], msg=name)
            self.assertEqual(_harness.check_agent_frontmatter("claude-code", fm, f".claude/agents/{name}.md"), [], msg=name)

    def test_custom_agent_files(self) -> None:
        files = ADAPTER.custom_agent_files(REPO, "myagent")
        self.assertEqual(files, [Path(".claude/agents/myagent.md")])
        for path in files:
            _harness.check_artifact_path(REPO, "claude-code", path, {"myagent"}, kind="custom_agent")

    def test_validate_is_a_no_op_and_hint_matches_tune(self) -> None:
        self.assertIsNone(ADAPTER.validate(REPO, CFG, OVERLAY, object()))
        proj = Path("/tmp/some project")
        self.assertEqual(ADAPTER.project_install_hint(REPO, proj), tune._install_command(REPO, proj))


class TestIsolation(ParityCase):
    """OC-4: an Antigravity overlay model override leaves Claude output unchanged."""

    def test_other_harness_overlay_does_not_change_claude_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = copy_repo(Path(tmp) / "agent-skills")
            proj = Path(tmp) / "proj"
            proj.mkdir()
            adapter_install(repo, project=proj, components=WITH_HOOKS)
            before = snapshot(proj)
            arts_before = ADAPTER.generated_artifacts(repo, CFG, OVERLAY)
            other = repo / "harnesses" / "antigravity" / "overlay.json"
            other.write_text(json.dumps({"version": 1, "harness": "antigravity",
                                         "models": {"tier_map": {"inherit": "inherit", "flash_lite": "flash_lite",
                                                                 "flash": "flash", "pro": "pro"},
                                                    "agents": {"developer": "pro", "architect": "pro"}}}),
                             encoding="utf-8")
            shutil.rmtree(proj / ".claude")
            adapter_install(repo, project=proj, components=WITH_HOOKS)
            self.assertEqual(snapshot(proj), before)
            self.assertEqual(ADAPTER.generated_artifacts(repo, CFG, OVERLAY), arts_before)

    def test_adapter_source_stays_in_its_lane(self) -> None:
        source = (HARNESS / "adapter.py").read_text(encoding="utf-8")
        for needle in ("antigravity", "overlay.json", "import install", "from install", "import tune", "sys.path"):
            self.assertNotIn(needle, source, msg=needle)


if __name__ == "__main__":
    unittest.main()
