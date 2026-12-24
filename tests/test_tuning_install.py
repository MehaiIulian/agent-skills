#!/usr/bin/env python3
"""U3: project-aware Claude Code install (per-project tuning).

Covers BR-1 (untuned output unchanged), BR-5 (skill allow-list vs bound skills), FR-9
(effective config, allow-listed skills, --skills, pruning), FR-10 (deny rules tracked by
a manifest), NFR-1 (other harnesses unchanged) and NFR-2 (safe pruning). Every install
goes to temp dirs; HOME is redirected for CLI runs, so the real ~/.claude is never used.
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
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _tuning  # noqa: E402
sys.path.insert(0, str(REPO_ROOT / "tests"))
import _install_helpers as H  # noqa: E402
from _frontmatter import parse_frontmatter  # noqa: E402

CFG = json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
REPO_SKILLS = sorted(p.name for p in (REPO_ROOT / "skills").iterdir() if (p / "SKILL.md").is_file())
REPO_AGENTS = sorted(p.stem for p in (REPO_ROOT / "agents").glob("*.md"))
# Skills bound to every enabled agent except operator (the minimal valid allow-list).
NEEDED_WITHOUT_OPERATOR = sorted(
    {s for n, a in CFG["agents"].items() if a["enabled"] and n != "operator" for s in a["skills"]}
)
UNSELECTED = sorted(set(REPO_SKILLS) - set(NEEDED_WITHOUT_OPERATOR))
TUNING = {
    "version": 1,
    "agents": {"operator": {"enabled": False}, "developer": {"model": "pro"}},
    "orchestration": {"max_parallel_subagents": 2},
    "skills": NEEDED_WITHOUT_OPERATOR,
}
SYNCED = "## Active Tuning Profile (Synced from `config/config.json`)"
TUNED = "## Active Tuning Profile (Synced from `config/config.json` + `<project>/.aidlc/tuning.json`)"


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


def write_tuning(project: Path, data: dict | str) -> None:
    path = project / ".aidlc" / "tuning.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def install_project(project: Path, **kw):
    args = dict(
        repo_root=REPO_ROOT, scope="project", project=project, target_dir=None,
        method="copy", dry_run=False, uninstall=False, force=True, components=None,
    )
    args.update(kw)
    return H.install_claude_code(**args)


def run_install(*args: str, home: Path, script: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {**H.git_env(), "HOME": str(home)}
    return subprocess.run(
        [sys.executable, str(script or SCRIPTS_DIR / "install.py"), *args],
        cwd=str(REPO_ROOT), env=env, text=True, capture_output=True, check=False,
    )


def tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def settings_of(base: Path) -> dict:
    return json.loads((base / "settings.json").read_text(encoding="utf-8"))


def manifest_of(base: Path) -> dict:
    return json.loads((base / "aidlc-managed.json").read_text(encoding="utf-8"))


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        self.base = self.proj / ".claude"
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestUntunedInstallUnchanged(_TmpCase):
    def test_br_1_untuned_project_install_matches_baseline_golden(self) -> None:
        # Covers: BR-1, NFR-1 — byte-for-byte equal to the pre-change installer (PRE_TUNING_BASELINE).
        # Covers: FR-3 — except the pinned standalone lines, dropped from the current install only.
        old_scripts = self.tmp / "old" / "scripts"
        baseline_scripts(self, old_scripts, ("install.py", "_frontmatter.py"))
        golden = self.tmp / "golden"
        golden.mkdir()
        # ADR-007: the baseline installer reads a PHASE1-format copy; its paths are rebased onto REPO_ROOT.
        legacy_repo = H.phase1_repo_copy(self.tmp / "legacy-repo", REPO_ROOT)
        p_old = run_install("claude-code", "--project", str(golden), "--with-hooks",
                            "--repo-root", str(legacy_repo), home=self.home, script=old_scripts / "install.py")
        self.assertEqual(p_old.returncode, 0, msg=p_old.stderr)
        p_new = run_install("claude-code", "--project", str(self.proj), "--with-hooks", home=self.home)
        self.assertEqual(p_new.returncode, 0, msg=p_new.stderr)
        installed = {rel: H.strip_standalone(rel, data, "agents") for rel, data in tree(self.base).items()}
        self.assertEqual(installed, H.rebase_paths(tree(golden / ".claude"), legacy_repo, REPO_ROOT))
        self.assertEqual(p_new.stdout.replace(str(self.proj), "P"),
                         H.rebase_paths(p_old.stdout, legacy_repo, REPO_ROOT).replace(str(golden), "P"))

    def test_br_1_untuned_install_renders_repo_agents_and_rule_without_manifest(self) -> None:
        # Covers: BR-1
        install_project(self.proj)
        rendered = H.render_claude_agents(REPO_ROOT, REPO_ROOT)
        for name, content in rendered.items():
            self.assertEqual((self.base / "agents" / name).read_text(encoding="utf-8"), content, msg=name)
        _, gates_body = parse_frontmatter((REPO_ROOT / "rules" / "gates.md").read_text(encoding="utf-8"))
        agents_rule = (REPO_ROOT / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        expected = f"{agents_rule.rstrip()}\n\n---\n\n{gates_body.lstrip()}"
        expected = f"{expected.rstrip()}\n\n---\n\n{H.render_home_note(REPO_ROOT)}"
        self.assertEqual((self.base / "rules" / "aidlc.md").read_text(encoding="utf-8"), expected)
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), REPO_SKILLS)
        self.assertFalse((self.base / "aidlc-managed.json").exists())
        self.assertFalse((self.base / "settings.json").exists())

    def test_fr_9_user_scope_ignores_project_tuning(self) -> None:
        # Covers: FR-9, BR-1 — user scope never reads project tuning.
        write_tuning(self.proj, TUNING)
        tuned_user = self.tmp / "user-tuned"
        plain_user = self.tmp / "user-plain"
        other = self.tmp / "other"
        other.mkdir()
        install_project(self.proj, scope="user", target_dir=tuned_user)
        install_project(other, scope="user", target_dir=plain_user)
        self.assertEqual(tree(tuned_user), tree(plain_user))
        self.assertTrue((tuned_user / "agents" / "operator.md").is_file())
        self.assertFalse((tuned_user / "aidlc-managed.json").exists())

    def test_nfr_1_antigravity_ignores_project_tuning(self) -> None:
        # Covers: NFR-1
        plain = self.tmp / "plain"
        plain.mkdir()
        write_tuning(self.proj, TUNING)
        outs = []
        for proj in (self.proj, plain):
            dst = self.tmp / f"antigravity-{proj.name}"
            H.install_antigravity(repo_root=REPO_ROOT, scope="project", project=proj, target_dir=dst,
                                        method="copy", dry_run=False, uninstall=False, force=True)
            outs.append(tree(dst))
        self.assertEqual(outs[0], outs[1])


class TestStandaloneNormaliser(_TmpCase):
    """The normaliser behind the "install unchanged" comparisons ignores nothing but the pinned lines.

    Covers: FR-3.
    """

    END = b"<!-- AIDLC:TUNING:END -->"

    def installed_agent(self, role: str) -> bytes:
        install_project(self.proj, components=frozenset({"agents"}))
        return (self.base / "agents" / f"{role}.md").read_bytes()

    def assert_kept(self, rel: str, data: bytes) -> None:
        self.assertEqual(H.strip_standalone(rel, data, ".claude/agents"), data, msg=rel)

    def test_fr_3_pinned_lines_are_removed_from_their_role_file(self) -> None:
        # Covers: FR-3 — positive control for the negative tests below.
        for role in H.PINNED_STANDALONE:
            with self.subTest(role=role):
                data = self.installed_agent(role)
                got = H.strip_standalone(f".claude/agents/{role}.md", data, ".claude/agents")
                self.assertNotIn(H.PINNED_PREAMBLE.encode(), got)
                self.assertNotIn(b"Standalone call", got)

    def test_fr_3_extra_or_different_instruction_line_is_not_removed(self) -> None:
        # Covers: FR-3
        data = self.installed_agent("developer")
        line = H.PINNED_STANDALONE["developer"].encode()
        preamble = H.PINNED_PREAMBLE.encode()
        self.assertEqual((data.count(line), data.count(preamble), data.count(self.END)), (1, 1, 1))
        cases = {
            "extra line after": data.replace(self.END, b"  9. Another extra line.\n" + self.END),
            "extra line between": data.replace(preamble + b"\n", preamble + b"\n  9. Another extra line.\n"),
            "longer line": data.replace(line, line + b" Also this."),
            "changed word": data.replace(line, line.replace(b"do not create", b"create")),
            "changed preamble": data.replace(preamble, preamble.replace(b"cannot", b"can")),
            "other role's line": data.replace(line, H.PINNED_STANDALONE["architect"].encode()),
        }
        for name, changed in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(changed, data)
                self.assert_kept(".claude/agents/developer.md", changed)

    def test_fr_3_pinned_line_in_the_wrong_file_is_not_removed(self) -> None:
        # Covers: FR-3
        data = self.installed_agent("developer")
        for rel in (".claude/agents/researcher.md", ".claude/agents/orchestrator.md",
                    ".claude/agents/architect.md", ".claude/rules/developer.md", "agents/developer.md",
                    ".claude/agents/sub/developer.md", ".claude/agents/developer.txt"):
            with self.subTest(rel=rel):
                self.assert_kept(rel, data)


class TestTunedInstall(_TmpCase):
    def test_fr_9_tuning_disables_agent_and_allow_lists_skills(self) -> None:
        # Covers: FR-9, FR-10, BR-5
        (self.base / "agents").mkdir(parents=True)
        (self.base / "agents" / "operator.md").write_text("stale", encoding="utf-8")
        shutil.copytree(REPO_ROOT / "skills" / UNSELECTED[0], self.base / "skills" / UNSELECTED[0])
        write_tuning(self.proj, TUNING)
        install_project(self.proj)

        self.assertFalse((self.base / "agents" / "operator.md").exists())
        installed_agents = sorted(p.stem for p in (self.base / "agents").glob("*.md"))
        self.assertEqual(installed_agents, sorted(set(REPO_AGENTS) - {"operator"}))
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), NEEDED_WITHOUT_OPERATOR)

        dev = (self.base / "agents" / "developer.md").read_text(encoding="utf-8")
        fm, body = parse_frontmatter(dev)
        self.assertEqual(fm.get("model"), "opus")
        self.assertIn(TUNED, body)
        self.assertNotIn(SYNCED, body)
        self.assertIn("## AI-DLC Home", body)

        rule = (self.base / "rules" / "aidlc.md").read_text(encoding="utf-8")
        self.assertIn("**Max Parallel Subagents**: `2`", rule)
        self.assertIn("## Project Tuning", rule)
        self.assertIn(_tuning.describe_tuning(TUNING), rule)
        self.assertIn("`agents.developer`", rule)
        self.assertLess(rule.index("## Project Tuning"), rule.index("## AI-DLC Home"))

        deny = settings_of(self.base)["permissions"]["deny"]
        expected_deny = ["Agent(operator)"] + [f"Skill({s})" for s in UNSELECTED]
        self.assertEqual(sorted(deny), sorted(expected_deny))
        manifest = manifest_of(self.base)
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["components"], ["agents", "rules", "skills"])
        self.assertEqual(manifest["skills"], NEEDED_WITHOUT_OPERATOR)
        self.assertEqual(manifest["skills_source"], "tuning")
        self.assertEqual(manifest["agents"], sorted(set(REPO_AGENTS) - {"operator"}))
        self.assertEqual(sorted(manifest["deny"]), sorted(expected_deny))

    def test_fr_9_tuning_without_allow_list_installs_all_skills(self) -> None:
        # Covers: FR-9
        write_tuning(self.proj, {"agents": {"developer": {"model": "pro"}}})
        install_project(self.proj)
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), REPO_SKILLS)
        self.assertFalse((self.base / "settings.json").exists())
        self.assertEqual(manifest_of(self.base)["skills_source"], "all")
        self.assertEqual(manifest_of(self.base)["deny"], [])

    def test_br_6_invalid_tuning_exits_1_and_writes_nothing(self) -> None:
        # Covers: BR-6, FR-9
        for bad in ('{"agents": {"orchestrator": {"enabled": false}}}', "{not json", "[1]"):
            proj = self.tmp / f"bad-{abs(hash(bad))}"
            proj.mkdir()
            write_tuning(proj, bad)
            p = run_install("claude-code", "--project", str(proj), "--with-hooks", home=self.home)
            self.assertEqual(p.returncode, 1, msg=bad)
            self.assertIn("Error (claude-code):", p.stderr)
            self.assertIn("tuning.json", p.stderr)
            self.assertFalse((proj / ".claude").exists(), msg=bad)
        # A directory or a broken symlink at tuning.json is damaged tuning, never "untuned".
        for kind in ("directory", "broken-symlink"):
            proj = self.tmp / f"bad-{kind}"
            path = proj / ".aidlc" / "tuning.json"
            path.parent.mkdir(parents=True)
            if kind == "directory":
                path.mkdir()
            else:
                os.symlink(self.tmp / "no-such-file.json", path)
            p = run_install("claude-code", "--project", str(proj), "--with-hooks", home=self.home)
            self.assertEqual(p.returncode, 1, msg=(kind, p.stdout))
            self.assertIn("Error (claude-code):", p.stderr, msg=kind)
            self.assertIn("tuning.json", p.stderr, msg=kind)
            self.assertFalse((proj / ".claude").exists(), msg=kind)

    def test_fr_9_tuned_agent_reflects_tools_bound_skills_and_custom_instructions(self) -> None:
        # Covers: FR-9 — every tuned agent field reaches the Claude file, not only the model.
        tools = ["read_file", "edit_file", "run_command"]
        bound = ["tdd-implementation", "systematic-debugging"]
        note = "Prefer one small commit per unit."
        write_tuning(self.proj, {**TUNING, "agents": {
            "operator": {"enabled": False},
            "developer": {"model": "pro", "tools": tools, "skills": bound, "custom_instructions": [note]},
        }})
        install_project(self.proj)
        fm, body = parse_frontmatter((self.base / "agents" / "developer.md").read_text(encoding="utf-8"))
        self.assertEqual(fm.get("tools"), H.cc().translate_tools(tools, H.overlay()))
        self.assertNotIn("Agent", fm.get("tools"))
        block = body[body.index(TUNED):body.index("<!-- AIDLC:TUNING:END -->")]
        for skill in bound:
            self.assertIn(f"`skills/{skill}/SKILL.md`", block)
        for skill in ("refactoring", "git-pr-workflow", "subagent-orchestration"):
            self.assertNotIn(f"`skills/{skill}/SKILL.md`", block)
        self.assertIn(note, block)
        mapping = body[body.index("## Harness Tool Mapping"):]
        for tool in tools:
            self.assertIn(f"| `{tool}` |", mapping)
        self.assertNotIn("| `invoke_subagent` |", mapping)

    def test_fr_9_dry_run_writes_nothing(self) -> None:
        # Covers: FR-9
        write_tuning(self.proj, TUNING)
        logs = install_project(self.proj, dry_run=True)
        self.assertTrue(logs and all(line.startswith("[dry-run]") for line in logs), logs)
        self.assertFalse(self.base.exists())


class TestSkillsOption(_TmpCase):
    def test_fr_9_cli_skills_override_allow_list(self) -> None:
        # Covers: FR-9, BR-5
        write_tuning(self.proj, TUNING)
        chosen = NEEDED_WITHOUT_OPERATOR + ["skill-authoring"]
        p = run_install("claude-code", "--project", str(self.proj), "--skills", ",".join(chosen), home=self.home)
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), sorted(chosen))
        manifest = manifest_of(self.base)
        self.assertEqual(manifest["skills_source"], "cli")
        self.assertEqual(manifest["skills"], sorted(chosen))
        self.assertNotIn("Skill(skill-authoring)", settings_of(self.base)["permissions"]["deny"])

    def test_br_5_skills_missing_bound_skill_fail_naming_agent_and_skill(self) -> None:
        # Covers: BR-5
        p = run_install("claude-code", "--project", str(self.proj), "--skills", "workflow", home=self.home)
        self.assertEqual(p.returncode, 1)
        self.assertIn("developer", p.stderr)
        self.assertIn("tdd-implementation", p.stderr)
        self.assertFalse(self.base.exists())

    def test_skills_option_rejections(self) -> None:
        # Covers: FR-9
        cases = [
            ("antigravity", "--project", str(self.proj), "--skills", "workflow"),
            ("claude-code", "--project", str(self.proj), "--skills", "no-such-skill"),
            ("claude-code", "--project", str(self.proj), "--skills", " , "),
            ("claude-code", "--scope", "user", "--target-dir", str(self.tmp / "u"), "--skills", ",".join(REPO_SKILLS)),
            ("claude-code", "--project", str(self.proj), "--only", "agents", "--skills", ",".join(REPO_SKILLS)),
            ("claude-code", "--project", str(self.proj), "--uninstall", "--skills", ",".join(REPO_SKILLS)),
        ]
        for args in cases:
            p = run_install(*args, "--dry-run", home=self.home)
            self.assertEqual(p.returncode, 1, msg=(args, p.stdout))
            self.assertIn("Error", p.stderr, msg=args)
        self.assertFalse(self.base.exists())
        self.assertFalse((self.tmp / "u").exists())

    def test_fr_9_skills_without_tuning_selects_and_records_manifest(self) -> None:
        # Covers: FR-9, FR-10
        chosen = sorted(set(REPO_SKILLS) - {"skill-authoring"})
        install_project(self.proj, skills=chosen)
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), chosen)
        self.assertEqual(settings_of(self.base)["permissions"]["deny"], ["Skill(skill-authoring)"])
        agent = (self.base / "agents" / "developer.md").read_text(encoding="utf-8")
        self.assertIn(SYNCED, agent)  # no tuning file -> heading unchanged
        self.assertEqual(agent, H.render_claude_agents(REPO_ROOT, REPO_ROOT)["developer.md"])
        self.assertEqual(manifest_of(self.base)["skills_source"], "cli")
        plain = self.tmp / "plain"
        plain.mkdir()
        install_project(plain, components=frozenset({"rules"}))
        self.assertEqual(
            (self.base / "rules" / "aidlc.md").read_text(encoding="utf-8"),
            (plain / ".claude" / "rules" / "aidlc.md").read_text(encoding="utf-8"),
        )


class TestPruneSafety(_TmpCase):
    def test_nfr_2_prune_keeps_user_items_with_other_names(self) -> None:
        # Covers: NFR-2
        user_skill = self.base / "skills" / "my-own-skill"
        user_skill.mkdir(parents=True)
        (user_skill / "SKILL.md").write_text("mine", encoding="utf-8")
        (self.base / "agents").mkdir()
        (self.base / "agents" / "my-agent.md").write_text("mine", encoding="utf-8")
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        self.assertEqual((user_skill / "SKILL.md").read_text(encoding="utf-8"), "mine")
        self.assertEqual((self.base / "agents" / "my-agent.md").read_text(encoding="utf-8"), "mine")
        deny = settings_of(self.base)["permissions"]["deny"]
        self.assertNotIn("Skill(my-own-skill)", deny)
        self.assertNotIn("Agent(my-agent)", deny)

    def test_nfr_2_symlinked_skill_is_unlinked_not_followed(self) -> None:
        # Covers: NFR-2
        external = self.tmp / "external-skill"
        external.mkdir()
        (external / "SKILL.md").write_text("external", encoding="utf-8")
        (self.base / "skills").mkdir(parents=True)
        link = self.base / "skills" / UNSELECTED[0]
        os.symlink(external, link)
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertEqual((external / "SKILL.md").read_text(encoding="utf-8"), "external")

    def test_nfr_2_symlinked_skills_dir_outside_base_refuses_to_prune(self) -> None:
        # Covers: NFR-2
        outside = self.tmp / "outside-skills"
        (outside / UNSELECTED[0]).mkdir(parents=True)
        (outside / UNSELECTED[0] / "SKILL.md").write_text("keep", encoding="utf-8")
        self.base.mkdir()
        os.symlink(outside, self.base / "skills")
        write_tuning(self.proj, TUNING)
        with self.assertRaises(ValueError) as ctx:
            install_project(self.proj)
        self.assertIn("symlink", str(ctx.exception))
        self.assertTrue((outside / UNSELECTED[0] / "SKILL.md").is_file())
        self.assertEqual(sorted(p.name for p in outside.iterdir()), [UNSELECTED[0]])
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ["skills"])


class TestDenyRules(_TmpCase):
    def test_fr_10_deny_merge_is_idempotent_and_preserves_user_entries(self) -> None:
        # Covers: FR-10
        self.base.mkdir()
        user = {
            "env": {"X": "1"},
            "permissions": {"allow": ["Bash(ls)"], "deny": ["Bash(rm:*)", f"Skill({UNSELECTED[1]})"]},
        }
        (self.base / "settings.json").write_text(json.dumps(user), encoding="utf-8")
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        first = settings_of(self.base)
        self.assertEqual(first["env"], {"X": "1"})
        self.assertEqual(first["permissions"]["allow"], ["Bash(ls)"])
        deny = first["permissions"]["deny"]
        self.assertIn("Bash(rm:*)", deny)
        self.assertEqual(deny.count(f"Skill({UNSELECTED[1]})"), 1)
        self.assertIn("Agent(operator)", deny)
        managed = manifest_of(self.base)["deny"]
        self.assertNotIn(f"Skill({UNSELECTED[1]})", managed)  # user-written, not ours
        self.assertNotIn("Bash(rm:*)", managed)

        install_project(self.proj)  # idempotent
        self.assertEqual(settings_of(self.base), first)

        # Re-enabling operator drops only our Agent(operator) entry.
        write_tuning(self.proj, {**TUNING, "agents": {"developer": {"model": "pro"}},
                                 "skills": NEEDED_WITHOUT_OPERATOR + ["release-operations", "technical-documentation", "incident-postmortem"]})
        install_project(self.proj)
        deny2 = settings_of(self.base)["permissions"]["deny"]
        self.assertNotIn("Agent(operator)", deny2)
        self.assertIn("Bash(rm:*)", deny2)
        self.assertIn(f"Skill({UNSELECTED[1]})", deny2)
        self.assertTrue((self.base / "agents" / "operator.md").is_file())

        # A user removing a managed entry by hand gets it back on reinstall.
        s = settings_of(self.base)
        s["permissions"]["deny"].remove("Skill(skill-authoring)")
        (self.base / "settings.json").write_text(json.dumps(s), encoding="utf-8")
        install_project(self.proj)
        self.assertIn("Skill(skill-authoring)", settings_of(self.base)["permissions"]["deny"])

        # Uninstall removes managed entries and the manifest only.
        install_project(self.proj, uninstall=True)
        after = settings_of(self.base)
        self.assertEqual(after, user)
        self.assertFalse((self.base / "aidlc-managed.json").exists())

    def test_fr_10_dropping_tuning_removes_managed_deny_and_empty_settings(self) -> None:
        # Covers: FR-10, BR-1
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        self.assertTrue((self.base / "settings.json").is_file())
        (self.proj / ".aidlc" / "tuning.json").unlink()
        install_project(self.proj)
        self.assertFalse((self.base / "settings.json").exists())
        self.assertTrue((self.base / "agents" / "operator.md").is_file())
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), REPO_SKILLS)
        self.assertEqual(manifest_of(self.base)["deny"], [])

    def test_fr_10_partial_uninstall_keeps_other_components_managed(self) -> None:
        # Covers: FR-10
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        install_project(self.proj, uninstall=True, components=frozenset({"skills"}))
        deny = settings_of(self.base)["permissions"]["deny"]
        self.assertEqual(deny, ["Agent(operator)"])
        manifest = manifest_of(self.base)
        self.assertEqual(manifest["components"], ["agents", "rules"])
        self.assertEqual(manifest["deny"], ["Agent(operator)"])

    def test_fr_10_malformed_settings_fail_before_writing(self) -> None:
        # Covers: FR-10
        for bad in (
            "{not json",
            "[1]",
            '{"permissions": []}',
            '{"permissions": {"deny": "Agent(x)"}}',
            '{"hooks": "x"}',
        ):
            with self.subTest(bad=bad):
                shutil.rmtree(self.base, ignore_errors=True)
                self.base.mkdir()
                (self.base / "settings.json").write_text(bad, encoding="utf-8")
                write_tuning(self.proj, TUNING)
                p = run_install("claude-code", "--project", str(self.proj), home=self.home)
                self.assertEqual(p.returncode, 1, msg=bad)
                self.assertEqual(sorted(x.name for x in self.base.iterdir()), ["settings.json"])
                self.assertEqual((self.base / "settings.json").read_text(encoding="utf-8"), bad)

    def test_fr_10_malformed_manifest_fails_before_writing(self) -> None:
        # Covers: FR-10
        self.base.mkdir()
        (self.base / "aidlc-managed.json").write_text('{"deny": "x"}', encoding="utf-8")
        write_tuning(self.proj, TUNING)
        with self.assertRaises(ValueError):
            install_project(self.proj)
        self.assertEqual(sorted(x.name for x in self.base.iterdir()), ["aidlc-managed.json"])


class TestSyncProjectInstall(_TmpCase):
    def test_sync_without_manifest_reports_and_writes_nothing(self) -> None:
        # Covers: FR-8 (U3 contract)
        ok, lines = H.sync_project_install(REPO_ROOT, self.proj)
        self.assertTrue(ok)
        self.assertEqual(len(lines), 1)
        self.assertIn("no AI-DLC project install manifest", lines[0])
        self.assertIn(str(self.base / "aidlc-managed.json"), lines[0])
        self.assertFalse(self.base.exists())

    def test_sync_check_detects_drift_and_sync_fixes_it(self) -> None:
        # Covers: FR-8, FR-9 (U3 contract)
        write_tuning(self.proj, TUNING)
        install_project(self.proj, components=frozenset({"skills", "agents", "rules", "hooks"}))
        self.assertEqual(H.sync_project_install(REPO_ROOT, self.proj, check=True), (True, []))

        write_tuning(self.proj, {**TUNING, "agents": {"operator": {"enabled": False}, "developer": {"model": "flash"}}})
        snapshot = tree(self.base)
        for kw in ({"check": True}, {"dry_run": True}):
            ok, changed = H.sync_project_install(REPO_ROOT, self.proj, **kw)
            self.assertFalse(ok, msg=kw)
            self.assertIn(".claude/agents/developer.md", changed)
            self.assertEqual(tree(self.base), snapshot, msg=kw)

        ok, changed = H.sync_project_install(REPO_ROOT, self.proj)
        self.assertFalse(ok)
        self.assertIn(".claude/agents/developer.md", changed)
        fm, _ = parse_frontmatter((self.base / "agents" / "developer.md").read_text(encoding="utf-8"))
        self.assertEqual(fm.get("model"), "haiku")
        self.assertIn("gate_guard.py", json.dumps(settings_of(self.base)["hooks"]))
        self.assertEqual(H.sync_project_install(REPO_ROOT, self.proj, check=True), (True, []))

    def test_sync_reuses_cli_skills_and_reports_pruned_skill(self) -> None:
        # Covers: FR-9 (U3 contract)
        chosen = sorted(set(REPO_SKILLS) - {"skill-authoring"})
        install_project(self.proj, skills=chosen)
        shutil.copytree(REPO_ROOT / "skills" / "skill-authoring", self.base / "skills" / "skill-authoring")
        ok, changed = H.sync_project_install(REPO_ROOT, self.proj, check=True)
        self.assertFalse(ok)
        self.assertTrue(any("skill-authoring" in c for c in changed), changed)
        H.sync_project_install(REPO_ROOT, self.proj)
        self.assertEqual(sorted(p.name for p in (self.base / "skills").iterdir()), chosen)

    def test_sync_rejects_invalid_tuning(self) -> None:
        # Covers: BR-6
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        write_tuning(self.proj, {"agents": {"verifier": {"enabled": False}}})
        with self.assertRaises(ValueError):
            H.sync_project_install(REPO_ROOT, self.proj, check=True)


SELF_NOTE = "note: project tuning is not applied to the AI-DLC home itself; tune it with tune.py (global)"


class TestSelfInstall(_TmpCase):
    """BR-2 (design Addendum): the AI-DLC home ignores project tuning, --skills and the manifest."""

    def _copy_repo(self) -> Path:
        copy = self.tmp / "aidlc-home"
        shutil.copytree(
            REPO_ROOT, copy,
            ignore=shutil.ignore_patterns(".git", ".aidlc", "worktrees", "__pycache__", "*.pyc"),
        )
        return copy

    def _run(self, copy: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return run_install("claude-code", "--project", str(copy), *args,
                           home=self.home, script=copy / "scripts" / "install.py")

    def test_br_2_self_install_ignores_project_tuning(self) -> None:
        # Covers: BR-2, BR-1
        copy = self._copy_repo()
        plain = self._run(copy, "--only", "agents", "--with-hooks")
        self.assertEqual(plain.returncode, 0, msg=plain.stderr)
        self.assertNotIn("note:", plain.stdout)
        agents_untuned = tree(copy / ".claude" / "agents")
        settings_untuned = (copy / ".claude" / "settings.json").read_bytes()

        write_tuning(copy, TUNING)
        tuned = self._run(copy, "--only", "agents", "--with-hooks")
        self.assertEqual(tuned.returncode, 0, msg=tuned.stderr)
        self.assertEqual(tree(copy / ".claude" / "agents"), agents_untuned)
        self.assertEqual((copy / ".claude" / "settings.json").read_bytes(), settings_untuned)
        self.assertFalse((copy / ".claude" / "aidlc-managed.json").exists())
        lines = tuned.stdout.splitlines()
        self.assertEqual(sum(SELF_NOTE in line for line in lines), 1, tuned.stdout)
        self.assertEqual([line for line in lines if SELF_NOTE not in line], plain.stdout.splitlines())

        # A damaged tuning file is ignored too (the home is tuned globally).
        (copy / ".aidlc" / "tuning.json").write_text("{not json", encoding="utf-8")
        damaged = self._run(copy, "--only", "agents")
        self.assertEqual(damaged.returncode, 0, msg=damaged.stderr)
        self.assertIn(SELF_NOTE, damaged.stdout)
        self.assertEqual(tree(copy / ".claude" / "agents"), agents_untuned)

        for cmd in (["scripts/validate.py"], ["scripts/tune.py", "apply", "--check"]):
            p = subprocess.run([sys.executable, *cmd], cwd=str(copy), text=True, capture_output=True,
                               env={**H.git_env(), "HOME": str(self.home)}, check=False)
            self.assertEqual(p.returncode, 0, msg=(cmd, p.stdout[-2000:], p.stderr[-2000:]))

    def test_br_2_self_install_rejects_skills_option(self) -> None:
        # Covers: BR-2
        copy = self._copy_repo()
        before = tree(copy / ".claude")
        p = self._run(copy, "--only", "skills", "--skills", ",".join(REPO_SKILLS))
        self.assertEqual(p.returncode, 1, msg=p.stdout)
        self.assertIn("AI-DLC home", p.stderr)
        self.assertEqual(tree(copy / ".claude"), before)

    def test_br_2_sync_on_self_install_reports_note_and_writes_nothing(self) -> None:
        # Covers: BR-2 (U3 contract for tune.py apply --project)
        copy = self._copy_repo()
        write_tuning(copy, TUNING)
        (copy / ".claude" / "aidlc-managed.json").write_text(
            json.dumps({"version": 1, "components": ["agents"], "deny": []}), encoding="utf-8"
        )
        before = tree(copy / ".claude")
        ok, lines = H.sync_project_install(copy, copy)
        self.assertTrue(ok)
        self.assertTrue(any(SELF_NOTE in line for line in lines), lines)
        self.assertEqual(tree(copy / ".claude"), before)


class TestContainment(_TmpCase):
    """NFR-2 (design Addendum): never write or remove outside `<project>/.claude`."""

    def _fake_user_claude(self) -> Path:
        fake = self.home / ".claude"
        (fake / "skills" / UNSELECTED[0]).mkdir(parents=True)
        (fake / "skills" / UNSELECTED[0] / "SKILL.md").write_text("user-scope", encoding="utf-8")
        (fake / "agents").mkdir()
        (fake / "agents" / "operator.md").write_text("user-scope", encoding="utf-8")
        (fake / "settings.json").write_text('{"x": 1}', encoding="utf-8")
        return fake

    def test_nfr_2_symlinked_project_claude_dir_is_refused(self) -> None:
        # Covers: NFR-2 — security M1 / verifier MED-1 probe.
        fake = self._fake_user_claude()
        os.symlink(fake, self.base)
        write_tuning(self.proj, TUNING)
        snapshot = tree(fake)
        with self.assertRaises(ValueError) as ctx:
            install_project(self.proj)
        self.assertIn("symlink", str(ctx.exception))
        p = run_install("claude-code", "--project", str(self.proj), "--with-hooks", home=self.home)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(tree(fake), snapshot)
        self.assertEqual(sorted(x.name for x in fake.iterdir()), ["agents", "settings.json", "skills"])
        # Sync (tune.py apply --project) refuses too, even with a manifest planted there.
        (fake / "aidlc-managed.json").write_text(json.dumps({"version": 1, "components": ["skills"]}),
                                                 encoding="utf-8")
        snapshot = tree(fake)
        with self.assertRaises(ValueError):
            H.sync_project_install(REPO_ROOT, self.proj)
        self.assertEqual(tree(fake), snapshot)

    def test_nfr_2_symlinked_component_dir_outside_base_is_refused_without_prune_targets(self) -> None:
        # Covers: NFR-2 — installs (not only prunes) refuse a component dir leaving <base>.
        for comp in ("skills", "agents", "rules"):
            with self.subTest(comp=comp):
                shutil.rmtree(self.base, ignore_errors=True)
                if self.base.is_symlink():
                    self.base.unlink()
                outside = self.tmp / f"outside-{comp}"
                shutil.rmtree(outside, ignore_errors=True)
                (outside / "keep").mkdir(parents=True)
                (outside / "keep" / "SKILL.md").write_text("keep", encoding="utf-8")
                self.base.mkdir()
                os.symlink(outside, self.base / comp)
                write_tuning(self.proj, {"agents": {"developer": {"model": "pro"}}})  # nothing to prune
                with self.assertRaises(ValueError):
                    install_project(self.proj)
                self.assertEqual(tree(outside), {"keep/SKILL.md": b"keep"})
                self.assertEqual(sorted(x.name for x in self.base.iterdir()), [comp])

    def test_nfr_2_symlinked_settings_outside_base_is_refused(self) -> None:
        # Covers: NFR-2
        outside = self.tmp / "global-settings.json"
        outside.write_text('{"x": 1}', encoding="utf-8")
        self.base.mkdir()
        os.symlink(outside, self.base / "settings.json")
        write_tuning(self.proj, TUNING)
        with self.assertRaises(ValueError):
            install_project(self.proj)
        self.assertEqual(outside.read_text(encoding="utf-8"), '{"x": 1}')
        self.assertEqual(sorted(x.name for x in self.base.iterdir()), ["settings.json"])

    def test_nfr_2_component_symlink_inside_base_is_allowed(self) -> None:
        # Covers: NFR-2 — a symlink that stays inside <base> is fine.
        (self.base / "real-skills").mkdir(parents=True)
        os.symlink(self.base / "real-skills", self.base / "skills")
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        self.assertEqual(sorted(p.name for p in (self.base / "real-skills").iterdir()), NEEDED_WITHOUT_OPERATOR)

    def test_nfr_2_containment_rechecked_right_before_removal(self) -> None:
        # Covers: NFR-2 — security L1 (TOCTOU between plan and apply).
        shutil.copytree(REPO_ROOT / "skills" / UNSELECTED[0], self.base / "skills" / UNSELECTED[0])
        write_tuning(self.proj, TUNING)
        plan = H.cc()._plan_project_install(
            REPO_ROOT, self.proj, self.base, H.cc().DEFAULT_COMPONENTS, "copy", None, REPO_ROOT, None,
            json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8")), H.overlay(),
        )
        self.assertIn((self.base / "skills" / UNSELECTED[0]).resolve(), plan.prune)
        outside = self.tmp / "swapped"
        (outside / UNSELECTED[0]).mkdir(parents=True)
        (outside / UNSELECTED[0] / "SKILL.md").write_text("victim", encoding="utf-8")
        shutil.rmtree(self.base / "skills")
        os.symlink(outside, self.base / "skills")
        with self.assertRaises(ValueError):
            H.cc()._apply_plan(plan, dry_run=False, force=True)
        self.assertEqual(tree(outside), {f"{UNSELECTED[0]}/SKILL.md": b"victim"})


class TestManifestTrust(_TmpCase):
    def test_m2_tampered_manifest_deny_never_removes_user_entries(self) -> None:
        # Covers: FR-10, NFR-2 — security M2.
        user_deny = ["Agent(*)", "Skill(team-secret-skill)", "Agent(Explore)", "Bash(rm -rf *)"]
        self.base.mkdir()
        (self.base / "settings.json").write_text(json.dumps({"permissions": {"deny": user_deny}}),
                                                 encoding="utf-8")
        tampered = {"version": 1, "components": ["skills", "agents", "rules"], "deny": user_deny}
        (self.base / "aidlc-managed.json").write_text(json.dumps(tampered), encoding="utf-8")
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        deny = settings_of(self.base)["permissions"]["deny"]
        for entry in user_deny:
            self.assertIn(entry, deny)
        managed = manifest_of(self.base)["deny"]
        for entry in user_deny:
            self.assertNotIn(entry, managed)
        self.assertIn("Agent(operator)", managed)

        (self.base / "aidlc-managed.json").write_text(
            json.dumps({**manifest_of(self.base), "deny": managed + user_deny}), encoding="utf-8"
        )
        install_project(self.proj, uninstall=True)
        self.assertEqual(settings_of(self.base), {"permissions": {"deny": user_deny}})
        self.assertFalse((self.base / "aidlc-managed.json").exists())


class TestSyncDetectsSkillContentDrift(_TmpCase):
    def test_low_1_copy_install_detects_changed_skill_contents(self) -> None:
        # Covers: FR-8, FR-9 — verifier LOW-1.
        write_tuning(self.proj, TUNING)
        install_project(self.proj)
        self.assertEqual(H.sync_project_install(REPO_ROOT, self.proj, check=True), (True, []))
        skill = NEEDED_WITHOUT_OPERATOR[0]
        (self.base / "skills" / skill / "SKILL.md").write_text("edited", encoding="utf-8")
        snapshot = tree(self.base)
        for kw in ({"check": True}, {"dry_run": True}):
            ok, changed = H.sync_project_install(REPO_ROOT, self.proj, **kw)
            self.assertFalse(ok, msg=kw)
            self.assertTrue(any(f".claude/skills/{skill}" in c for c in changed), changed)
            self.assertEqual(tree(self.base), snapshot, msg=kw)
        (self.base / "skills" / skill / "SKILL.md").unlink()
        (self.base / "skills" / skill / "extra.md").write_text("x", encoding="utf-8")
        self.assertFalse(H.sync_project_install(REPO_ROOT, self.proj, check=True)[0])
        H.sync_project_install(REPO_ROOT, self.proj)
        self.assertEqual(tree(self.base / "skills" / skill), tree(REPO_ROOT / "skills" / skill))
        self.assertEqual(H.sync_project_install(REPO_ROOT, self.proj, check=True), (True, []))

    def test_low_1_symlink_install_detects_wrong_target(self) -> None:
        # Covers: FR-8, FR-9 — verifier LOW-1.
        write_tuning(self.proj, TUNING)
        install_project(self.proj, method="symlink")
        self.assertEqual(H.sync_project_install(REPO_ROOT, self.proj, check=True), (True, []))
        a, b = NEEDED_WITHOUT_OPERATOR[0], NEEDED_WITHOUT_OPERATOR[1]
        link = self.base / "skills" / a
        link.unlink()
        os.symlink(REPO_ROOT / "skills" / b, link)
        for kw in ({"check": True}, {"dry_run": True}):
            ok, changed = H.sync_project_install(REPO_ROOT, self.proj, **kw)
            self.assertFalse(ok, msg=kw)
            self.assertTrue(any(f".claude/skills/{a}" in c for c in changed), changed)
            self.assertEqual(Path(os.readlink(link)), REPO_ROOT / "skills" / b)
        # A copied directory where a symlink is expected is drift as well.
        link.unlink()
        shutil.copytree(REPO_ROOT / "skills" / a, link)
        self.assertFalse(H.sync_project_install(REPO_ROOT, self.proj, check=True)[0])
        H.sync_project_install(REPO_ROOT, self.proj)
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (REPO_ROOT / "skills" / a).resolve())


class TestUncheckablePathsFailLoudly(_TmpCase):
    """BR-6 (U3 round-2 hardening): an uncheckable tuning.json or manifest is an error, never
    a silently untuned install, and nothing is written."""

    def tearDown(self) -> None:
        aidlc = self.proj / ".aidlc"
        if aidlc.is_dir():
            aidlc.chmod(0o755)
        super().tearDown()

    @staticmethod
    def _deny_lstat(name: str):
        real = os.lstat

        def fake(path, *a, **kw):
            if Path(path).name == name:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *a, **kw)

        return mock.patch.object(_tuning.os, "lstat", side_effect=fake)

    # Covers: BR-6, NFR-2
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses directory permissions")
    def test_br_6_untraversable_aidlc_exits_1_and_writes_nothing(self) -> None:
        write_tuning(self.proj, TUNING)
        (self.proj / ".aidlc").chmod(0o000)
        p = run_install("claude-code", "--project", str(self.proj), "--with-hooks", home=self.home)
        self.assertEqual(p.returncode, 1, msg=p.stdout + p.stderr)
        self.assertIn("Error (claude-code):", p.stderr)
        self.assertIn("tuning.json could not be checked", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertFalse(self.base.exists())
        self.assertEqual(tree(self.home), {})

    # Covers: BR-6
    def test_br_6_tuning_lstat_permission_error_raises_and_writes_nothing(self) -> None:
        with self._deny_lstat("tuning.json"):
            with self.assertRaises(ValueError) as ctx:
                install_project(self.proj, components=frozenset({"agents", "rules", "hooks"}))
        self.assertIn("could not be checked", str(ctx.exception))
        self.assertFalse(self.base.exists())

    # Covers: BR-6
    def test_br_6_manifest_lstat_permission_error_raises_and_writes_nothing(self) -> None:
        self.base.mkdir()
        for kw in ({}, {"uninstall": True}):
            with self.subTest(**kw), self._deny_lstat("aidlc-managed.json"):
                with self.assertRaises(ValueError) as ctx:
                    install_project(self.proj, **kw)
                self.assertIn("aidlc-managed.json could not be checked", str(ctx.exception))
                self.assertEqual(tree(self.base), {})
        with self._deny_lstat("aidlc-managed.json"):
            with self.assertRaises(ValueError):
                H.sync_project_install(REPO_ROOT, self.proj)
        self.assertEqual(tree(self.base), {})

    # Covers: BR-2
    def test_br_2_self_install_note_when_tuning_uncheckable(self) -> None:
        with mock.patch.object(H.adapter(), "is_self_install", return_value=True), \
                self._deny_lstat("tuning.json"):
            logs = install_project(self.proj, components=frozenset({"rules"}), dry_run=True)
        self.assertIn(H.cc().SELF_INSTALL_NOTE, logs)


if __name__ == "__main__":
    unittest.main()
