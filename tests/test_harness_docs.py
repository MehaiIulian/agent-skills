#!/usr/bin/env python3
"""U9: core / harness adapter documentation stays truthful (FR-12, FR-13, FR-21 doc note).

# Covers: FR-12, FR-13, FR-21
Checks README.md, docs/architecture.md, docs/customization-guide.md and both harness
READMEs: every relative link (and every heading anchor into a Markdown file) resolves from
the doc's own directory, both harness READMEs carry the `## Optimizations` ledger header,
the Claude Code bootstrap command, the Antigravity legacy-symlink upgrade note and the
FR-21 release-checklist probe commands are documented, every flag the docs pass to
`install.py` or `check_harness_scope.py` exists in that CLI's `--help`, and every documented
`tune.py` / `check_install_parity.py` subcommand and its flags exist in `<cli> --help` and
`<cli> <subcommand> --help`. The CLIs run only as `--help` subprocesses; no adapter is imported.
"""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
README = REPO_ROOT / "README.md"
ARCH = REPO_ROOT / "docs" / "architecture.md"
GUIDE = REPO_ROOT / "docs" / "customization-guide.md"
CC_README = REPO_ROOT / "harnesses" / "claude-code" / "README.md"
AG_README = REPO_ROOT / "harnesses" / "antigravity" / "README.md"
DOCS = (README, ARCH, GUIDE, CC_README, AG_README)

BOOTSTRAP = "python3 scripts/install.py claude-code --scope project --project . --only agents"
LEDGER_HEADER = "| ID | Optimization | Verification command or test |"
PROBE_COMMANDS = ("agy plugin validate ~/.gemini/config/plugins/probe", "agy plugin list")
LEGACY_LINK = "~/.gemini/config/plugins/agent-skills -> <repo>"

LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
FENCE_RE = re.compile(r"^(```|~~~)")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_fenced(text: str) -> str:
    """The doc without fenced code blocks (links and headings inside them are not real)."""
    out, fenced = [], False
    for line in text.splitlines():
        if FENCE_RE.match(line.strip()):
            fenced = not fenced
            continue
        if not fenced:
            out.append(line)
    return "\n".join(out)


def _slug(heading: str) -> str:
    """GitHub heading anchor: lowercase, drop punctuation except `-` and `_`, spaces to `-`."""
    text = re.sub(r"[`*]", "", heading.strip().lower())
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    return {_slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+?)\s*$", _strip_fenced(_text(path)), re.M)}


def _section(text: str, heading: str) -> str:
    """Body of the `## <heading>` section (up to the next `## ` heading)."""
    match = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return match.group(1) if match else ""


def _help(script: str, *subcommand: str) -> str:
    proc = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / script), *subcommand, "--help"],
                          cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, f"{script} --help exited {proc.returncode}: {proc.stderr}"
    return proc.stdout


class LinkTest(unittest.TestCase):
    def test_relative_links_and_anchors_resolve(self) -> None:
        problems: list[str] = []
        for doc in DOCS:
            for target in LINK_RE.findall(_strip_fenced(_text(doc))):
                if re.match(r"^[a-z][a-z0-9+.-]*:", target):
                    continue  # http(s):, mailto:, ...
                path_part, _, anchor = target.partition("#")
                dest = (doc.parent / path_part).resolve() if path_part else doc
                rel = doc.relative_to(REPO_ROOT)
                if not dest.exists():
                    problems.append(f"{rel}: {target} -> missing {path_part}")
                    continue
                if anchor and dest.suffix == ".md" and anchor not in _anchors(dest):
                    problems.append(f"{rel}: {target} -> no heading anchor #{anchor}")
        self.assertEqual(problems, [])

    def test_core_docs_link_both_harness_readmes(self) -> None:
        for doc in (README, ARCH):
            text = _text(doc)
            for harness in ("claude-code", "antigravity"):
                with self.subTest(doc=doc.name, harness=harness):
                    self.assertRegex(text, rf"\]\((\.\./)?harnesses/{harness}/(README\.md)?\)")

    def test_split_sections_exist(self) -> None:
        self.assertIn("core-and-harness-adapters", _anchors(README))
        self.assertIn("core--adapter-split", _anchors(ARCH))
        self.assertIn("4-the-lifecycle-hook-hooksjson", _anchors(GUIDE))


class HarnessReadmeTest(unittest.TestCase):
    def test_optimizations_ledger_header(self) -> None:
        for doc in (CC_README, AG_README):
            with self.subTest(doc=str(doc.relative_to(REPO_ROOT))):
                lines = [line.strip() for line in _section(_text(doc), "Optimizations").splitlines() if line.strip()]
                self.assertGreaterEqual(len(lines), 2, "ledger table missing")
                self.assertEqual(lines[0], LEDGER_HEADER)
                self.assertRegex(lines[1], r"^\|(\s*:?-+:?\s*\|){3}$")

    def test_trust_model_and_phase2_rules(self) -> None:
        for doc in (CC_README, AG_README):
            text = _text(doc)
            with self.subTest(doc=str(doc.relative_to(REPO_ROOT))):
                for needle in ("## Phase 2 Rules", "## Core-Owned Controls", "R-N5", "R-N6",
                               "not a sandbox", "Overlay-instruction caveat", "scripts/check_harness_scope.py"):
                    self.assertIn(needle, text)
        self.assertIn("Execution Policy", _text(CC_README))  # L5 Phase 2 candidate
        self.assertIn("live working tree", _text(AG_README))  # N9

    def test_probe_commands(self) -> None:
        section = _section(_text(AG_README), "Release-Checklist Probe (FR-21)")
        for command in PROBE_COMMANDS:
            self.assertIn(command, section)


class BootstrapAndUpgradeTest(unittest.TestCase):
    def test_bootstrap_command_without_hooks(self) -> None:
        for doc in (README, CC_README):
            lines = [line.strip() for line in _text(doc).splitlines() if BOOTSTRAP in line]
            with self.subTest(doc=str(doc.relative_to(REPO_ROOT))):
                self.assertIn(BOOTSTRAP, lines, "bootstrap command missing as its own line")
                for line in lines:
                    self.assertNotIn("--with-hooks", line)

    def test_legacy_symlink_upgrade_note(self) -> None:
        notes = _section(_text(README), "Phase 1 Release and Upgrade Notes")
        self.assertIn(LEGACY_LINK, notes)
        self.assertIn("python3 scripts/install.py antigravity", notes)
        self.assertIn(LEGACY_LINK, _text(AG_README))

    def test_no_root_manifest_paths(self) -> None:
        for doc in (README, ARCH, GUIDE):
            with self.subTest(doc=doc.name):
                self.assertNotRegex(_text(doc), r"\]\((\.\./)?(hooks|plugin)\.json\)")
                self.assertNotIn("HARNESS_TOOL_MAPS", _text(doc))


class DocumentedFlagsTest(unittest.TestCase):
    CLIS = {"install.py": r"scripts/install\.py", "check_harness_scope.py": r"scripts/check_harness_scope\.py"}

    def test_documented_flags_exist(self) -> None:
        for script, pattern in self.CLIS.items():
            help_text = _help(script)
            known = set(re.findall(r"(--[a-z][a-z-]*)", help_text))
            used: set[str] = set()
            for doc in DOCS:
                for match in re.finditer(rf"{pattern}([^\n`]*)", _text(doc)):
                    used.update(re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", match.group(1)))
            with self.subTest(script=script):
                self.assertTrue(used, f"no documented {script} flags found")
                self.assertEqual(sorted(used - known), [])

    def test_scope_tool_choices(self) -> None:
        help_text = _help("check_harness_scope.py")
        for flag in ("--harness", "--base", "--head", "--repo", "--report"):
            self.assertIn(flag, help_text)
        self.assertIn("{antigravity,claude-code}", help_text)

    SUBCOMMAND_CLIS = {"tune.py": r"scripts/tune\.py", "check_install_parity.py": r"scripts/check_install_parity\.py"}

    def test_documented_subcommands_and_flags_exist(self) -> None:
        for script, pattern in self.SUBCOMMAND_CLIS.items():
            top_help = _help(script)
            choices = re.search(r"\{([a-z,-]+)\}", top_help)
            self.assertIsNotNone(choices, f"{script} --help lists no subcommands")
            subcommands = set(choices.group(1).split(","))
            global_flags = set(re.findall(r"(--[a-z][a-z-]*)", top_help))
            used: dict[str, set[str]] = {}
            for doc in DOCS:
                text = _text(doc).replace("\\\n", " ")  # join shell line continuations
                for match in re.finditer(rf"python3 {pattern}[ \t]+([a-z][a-z-]*)([^\n`]*)", text):
                    flags = used.setdefault(match.group(1), set())
                    flags.update(re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", match.group(2)))
            with self.subTest(script=script):
                self.assertTrue(used, f"no documented {script} subcommands found")
                self.assertEqual(sorted(set(used) - subcommands), [])
            for sub, flags in sorted(used.items()):
                if sub not in subcommands:
                    continue
                known = global_flags | set(re.findall(r"(--[a-z][a-z-]*)", _help(script, sub)))
                with self.subTest(script=script, subcommand=sub):
                    self.assertEqual(sorted(flags - known), [])


if __name__ == "__main__":
    unittest.main()
