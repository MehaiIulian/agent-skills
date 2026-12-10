#!/usr/bin/env python3
"""U6: per-project tuning documentation stays truthful to the CLIs.

# Covers: FR-13
README.md, docs/customization-guide.md and skills/agent-tuning/SKILL.md must document
per-project tuning, and every `tune.py` / `install.py claude-code` command in those
sections' fenced code blocks must parse with the real argument parsers (parse only: nothing
is executed). The agent-tuning skill must also carry the per-project eval cases.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import shlex
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install  # noqa: E402
import tune  # noqa: E402

README = REPO_ROOT / "README.md"
GUIDE = REPO_ROOT / "docs" / "customization-guide.md"
SKILL = REPO_ROOT / "skills" / "agent-tuning" / "SKILL.md"
EVALS = REPO_ROOT / "skills" / "agent-tuning" / "evals" / "evals.json"

# (doc, heading regex, min tune.py commands, min install.py claude-code commands)
SECTIONS = (
    (README, r"^##\s+Per-Project Tuning\b", 8, 1),
    (GUIDE, r"^##\s+3\.\s+Per-Project Tuning\b", 8, 0),
    (SKILL, r"^##\s+Step \d+:\s+Tune a Single Project\b", 8, 1),
)
# Documentation placeholders -> concrete values that parse like a real invocation.
PLACEHOLDERS = (
    ("/path/to/project", "/tmp/aidlc-docs-project"),
    ("<dir>", "/tmp/aidlc-docs-project"),
    ("<a,b,c>", "workflow,agent-tuning"),
    ("<repo>", "/tmp/aidlc-home"),
)
FENCE_RE = re.compile(r"^\s*(```|~~~)")
HEADING_RE = re.compile(r"^(#{1,6})\s")


def section(path: Path, heading: str) -> str:
    """Text of the markdown section whose heading matches `heading` (fences respected)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(heading)
    start = level = None
    in_fence = False
    for i, line in enumerate(lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING_RE.match(line)
        if not m:
            continue
        if start is None:
            if pattern.match(line):
                start, level = i, len(m.group(1))
        elif len(m.group(1)) <= level:
            return "\n".join(lines[start:i])
    if start is None:
        raise AssertionError(f"{path.relative_to(REPO_ROOT)}: no heading matching {heading!r}")
    return "\n".join(lines[start:])


def fenced_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if FENCE_RE.match(line):
            if current is None:
                current = []
            else:
                blocks.append("\n".join(current))
                current = None
        elif current is not None:
            current.append(line)
    return blocks


def commands(text: str, script: str) -> list[list[str]]:
    """Argument lists after `scripts/<script>` for every command in the section's code blocks."""
    found: list[list[str]] = []
    for block in fenced_blocks(text):
        for raw in block.replace("\\\n", " ").splitlines():
            for old, new in PLACEHOLDERS:
                raw = raw.replace(old, new)
            tokens = shlex.split(raw, comments=True)
            for i, token in enumerate(tokens):
                if token.endswith(f"scripts/{script}"):
                    found.append(tokens[i + 1:])
                    break
    return found


def parse_error(parser_factory, argv: list[str]) -> str | None:
    """None when `argv` parses; otherwise argparse's error text."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            parser_factory().parse_args(argv)
    except SystemExit:
        return err.getvalue().strip() or "parse failed"
    return None


class TestPerProjectTuningDocs(unittest.TestCase):
    def test_fr_13_docs_have_per_project_sections(self) -> None:
        # Covers: FR-13
        for path, heading, _, _ in SECTIONS:
            with self.subTest(doc=path.name):
                text = section(path, heading)
                self.assertIn("--project", text)
                self.assertIn(".aidlc/tuning.json", text)

    def test_fr_13_documented_tune_commands_parse(self) -> None:
        # Covers: FR-13
        for path, heading, min_tune, _ in SECTIONS:
            cmds = commands(section(path, heading), "tune.py")
            with self.subTest(doc=path.name):
                self.assertGreaterEqual(len(cmds), min_tune, f"{path.name}: too few tune.py commands")
            for argv in cmds:
                with self.subTest(doc=path.name, argv=argv):
                    self.assertIn("--project", argv)
                    self.assertIsNone(parse_error(tune.build_parser, argv))

    def test_fr_13_documented_install_commands_parse(self) -> None:
        # Covers: FR-13
        total = 0
        for path, heading, _, min_install in SECTIONS:
            cmds = [c for c in commands(section(path, heading), "install.py") if c[:1] == ["claude-code"]]
            total += len(cmds)
            with self.subTest(doc=path.name):
                self.assertGreaterEqual(len(cmds), min_install, f"{path.name}: too few install commands")
            for argv in cmds:
                with self.subTest(doc=path.name, argv=argv):
                    self.assertIn("--project", argv)
                    self.assertIsNone(parse_error(install.build_parser, argv))
        self.assertGreater(total, 0)

    def test_fr_13_parser_check_rejects_bad_commands(self) -> None:
        # Covers: FR-13 (the parse check is not vacuous)
        self.assertIsNotNone(parse_error(tune.build_parser, ["tune-agent", "developer", "--bogus"]))
        self.assertIsNotNone(parse_error(install.build_parser, ["claude-code", "--bogus"]))
        self.assertIsNone(parse_error(tune.build_parser, ["show", "--project", "/tmp/x"]))

    def test_fr_13_section_extraction_ignores_comment_lines_in_fences(self) -> None:
        # Covers: FR-13 (a `# comment` inside a bash fence does not end the section)
        text = section(README, SECTIONS[0][1])
        self.assertIn("tune.py reset --project", text)
        self.assertNotIn("## Dynamic Subagents", text)

    def test_fr_13_agent_tuning_evals_cover_per_project(self) -> None:
        # Covers: FR-13
        cases = {c["id"]: c for c in json.loads(EVALS.read_text(encoding="utf-8"))["cases"]}
        for case_id in ("trigger-per-project-tuning", "output-per-project-tuning"):
            self.assertIn(case_id, cases)
        self.assertTrue(cases["trigger-per-project-tuning"].get("should_trigger"))
        values = [a.get("value", "") for a in cases["output-per-project-tuning"].get("assertions", [])]
        self.assertTrue(any("--project" in v for v in values), values)


if __name__ == "__main__":
    unittest.main()
