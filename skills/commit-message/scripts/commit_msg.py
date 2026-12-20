#!/usr/bin/env python3
"""Human-readable commit message helper CLI (Why / What / How / Impact).

Subcommands:
  template   Print or write the canonical template (plain or .gitmessage)
  inspect    Inspect git branch, staged/commit diff, and safety hazards (redacted)
  render     Render a wrapped, validated Conventional Commit with Why/What/How/Impact
  check      Validate a commit message file or stdin against the template

Exit codes:
  0  ok / READY
  1  NOT_READY / validation failure
  2  usage, I/O, or git error
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

REQUIRED_SECTIONS = ("Why", "What", "How", "Impact")
COMMIT_TYPES = (
    "feat",
    "fix",
    "refactor",
    "perf",
    "docs",
    "test",
    "build",
    "ci",
    "chore",
    "revert",
)
PROTECTED_BRANCHES = {"main", "master"}
WRAP_WIDTH = 72
MAX_HEADER_LEN = 72
MAX_BODY_LINE_LEN = 80
MIN_SECTION_CHARS = 12

HEADER_RE = re.compile(
    rf"^(?:{'|'.join(COMMIT_TYPES)})(?:\([a-z0-9][a-z0-9._/-]*\))?!?: \S.*$"
)
SECTION_HEADER_RE = re.compile(
    r"^(?:#{1,3}\s+)?(Why|What|How|Impact)\s*:\s*(.*)$",
    re.IGNORECASE,
)
MD_SECTION_RE = re.compile(
    r"^#{1,3}\s+(Why|What|How|Impact)\s*$",
    re.IGNORECASE,
)
TRAILER_RE = re.compile(
    r"^(BREAKING CHANGE|BREAKING-CHANGE|Refs|Ref|Fixes|Closes|Co-authored-by|Signed-off-by):\s+.+$",
    re.IGNORECASE,
)
PLACEHOLDER_RE = re.compile(r"<[A-Za-z0-9][^>\n]{0,80}>|\b(?:TODO|TBD|FIXME)\b")
VAGUE_SUBJECT_RE = re.compile(
    r"^(?:fix(?:ed)?\s+(?:a\s+)?bug|bug\s*fix|update\s+(?:code|files?|stuff|things)|"
    r"wip|work\s+in\s+progress|misc(?:\s+changes?)?|minor\s+(?:fix(?:es)?|changes?|updates?)|"
    r"changes?|updates?|cleanup|fix\s+issue|temp|tmp)$",
    re.IGNORECASE,
)
BOILERPLATE_RE = re.compile(
    r"^(?:n/?a|none|nothing|nil|no\s+impact|see\s+diff|same\s+as\s+above|-|\.+)$",
    re.IGNORECASE,
)
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Stripe live secret", re.compile(r"sk_live_[A-Za-z0-9]{10,}")),
    ("GitHub PAT", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)
LOCAL_PATH_RE = re.compile(r"(?:/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+)")
DEBUG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("console.log", re.compile(r"\bconsole\.log\s*\(")),
    ("pdb.set_trace", re.compile(r"\bpdb\.set_trace\s*\(")),
    ("breakpoint", re.compile(r"\bbreakpoint\s*\(")),
)
SENSITIVE_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\.[^/]+)?|[^/]*\.pem|[^/]*\.key|[^/]*credentials[^/]*|[^/]*service-account[^/]*\.json)$",
    re.IGNORECASE,
)
ENV_TEMPLATE_RE = re.compile(r"(?:^|/)\.env\.(?:example|sample|template)$", re.IGNORECASE)
LOG_FILE_RE = re.compile(r"\.log$", re.IGNORECASE)
URL_RE = re.compile(r"https?://\S+")

SKILL_DIR = Path(__file__).resolve().parent.parent
GITMESSAGE_PATH = SKILL_DIR / "assets" / "gitmessage.txt"

PLAIN_TEMPLATE = """\
<type>(<scope>): <imperative summary in plain human language (<= 72 chars)>

Why:
<1-3 plain-language sentences explaining the problem, user pain, bug, or business motivation that made this change necessary.>

What:
- <Concrete behavioral or functional change from a reader's perspective, not a raw filename list.>

How:
- <Key design choice, mechanism, or trade-off used to solve it without narrating the diff line-by-line.>

Impact:
- <User/runtime/API/operational effect, compatibility or migration notes, rollback safety, and verification evidence.>
"""


def _git_env() -> dict[str, str]:
    """Strip inherited GIT_* env vars (except GIT_EXEC_PATH) for repo isolation."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_EXEC_PATH"}


def _run_git(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError("git binary not found on PATH")
    return subprocess.run(
        [git_bin, "-c", "core.hooksPath=/dev/null", "-C", str(project), *args],
        env=_git_env(),
        text=True,
        capture_output=True,
        check=False,
        shell=False,
    )


def _strip_git_comments(raw: str) -> list[tuple[int, str]]:
    """Return (1-based line number, text) pairs with git commit comments removed.

    Lines starting with '# ' (or bare '#') are treated as git comments unless they
    are Markdown section headings (e.g. '## Why' or '### Impact').
    """
    out: list[tuple[int, str]] = []
    for idx, line in enumerate(raw.replace("\r\n", "\n").split("\n"), start=1):
        if MD_SECTION_RE.match(line.strip()) or SECTION_HEADER_RE.match(line.strip()):
            # Keep Markdown headings like '## Why' intact.
            if line.lstrip().startswith("##"):
                out.append((idx, line.rstrip()))
                continue
        if line == "#" or line.startswith("# "):
            continue
        out.append((idx, line.rstrip()))
    return out


def _redact_secrets(text: str) -> str:
    """Replace matched secret substrings with [REDACTED] so JSON output never echoes secrets."""
    redacted = text
    for _label, pat in SECRET_PATTERNS:
        redacted = pat.sub("[REDACTED]", redacted)
    return redacted


def _finding(code: str, message: str, line: int = 0) -> dict[str, Any]:
    return {"code": code, "line": line, "message": message}


def validate_message(raw: str, *, strict: bool = False) -> dict[str, Any]:
    """Validate commit text against Conventional Commit + Why/What/How/Impact rules."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    sections: dict[str, str] = {}

    lines = _strip_git_comments(raw)
    # Trim leading/trailing empty lines while preserving original line numbers.
    while lines and not lines[0][1].strip():
        lines.pop(0)
    while lines and not lines[-1][1].strip():
        lines.pop()

    if not lines:
        errors.append(_finding("E-EMPTY", "Commit message is empty.", 1))
        return {
            "status": "NOT_READY",
            "ready": False,
            "errors": errors,
            "warnings": warnings,
            "sections": sections,
        }

    header_line_no, header = lines[0]
    if not HEADER_RE.match(header):
        errors.append(
            _finding(
                "E-HEADER",
                f"Header must match '<type>(<scope>): <imperative summary>' using types {', '.join(COMMIT_TYPES)}.",
                header_line_no,
            )
        )
    else:
        subject = header.split(": ", 1)[1].strip()
        if VAGUE_SUBJECT_RE.match(subject.rstrip(".")):
            errors.append(
                _finding(
                    "E-VAGUE-SUBJECT",
                    f"Subject {subject!r} is too vague; describe the concrete user/system outcome.",
                    header_line_no,
                )
            )
        if subject.endswith("."):
            warnings.append(
                _finding("W-SUBJECT-PERIOD", "Remove the trailing period from the subject line.", header_line_no)
            )

    if len(header) > MAX_HEADER_LEN:
        errors.append(
            _finding(
                "E-HEADER-LEN",
                f"Header is {len(header)} chars (limit {MAX_HEADER_LEN}).",
                header_line_no,
            )
        )

    if len(lines) >= 2 and lines[1][1].strip():
        errors.append(
            _finding(
                "E-BLANK-SEP",
                "Line 2 must be blank to separate the subject line from the body.",
                lines[1][0],
            )
        )

    # Global content checks across all non-comment lines.
    for line_no, text in lines:
        for label, pat in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(
                    _finding(
                        "E-SECRET",
                        f"Potential {label} detected; remove secrets from commit messages.",
                        line_no,
                    )
                )
        if PLACEHOLDER_RE.search(text):
            errors.append(
                _finding(
                    "E-PLACEHOLDER",
                    "Unreplaced template placeholder or TODO/TBD/FIXME found.",
                    line_no,
                )
            )
        if LOCAL_PATH_RE.search(text):
            warnings.append(
                _finding(
                    "W-LOCAL-PATH",
                    "Hardcoded local user directory path (/Users/... or /home/...) found.",
                    line_no,
                )
            )
        if (
            line_no != header_line_no
            and len(text) > MAX_BODY_LINE_LEN
            and not URL_RE.search(text)
            and not TRAILER_RE.match(text)
            and not text.startswith("    ")
        ):
            warnings.append(
                _finding(
                    "W-LINE-LEN",
                    f"Body line is {len(text)} chars (recommended <= {WRAP_WIDTH}, warning > {MAX_BODY_LINE_LEN}).",
                    line_no,
                )
            )

    # Parse Why / What / How / Impact sections from body lines.
    body_lines = lines[1:]
    found_order: list[tuple[str, int]] = []
    section_contents: dict[str, list[str]] = {}
    current: str | None = None

    for line_no, text in body_lines:
        stripped = text.strip()
        # Trailers terminate the Impact section so they don't count as Impact prose.
        if TRAILER_RE.match(stripped):
            current = None
            continue
        m_md = MD_SECTION_RE.match(stripped)
        m_colon = SECTION_HEADER_RE.match(stripped)
        if m_md:
            name = m_md.group(1).capitalize()
            current = name
            if name not in section_contents:
                found_order.append((name, line_no))
                section_contents[name] = []
            continue
        if m_colon:
            name = m_colon.group(1).capitalize()
            inline = m_colon.group(2).strip()
            current = name
            if name not in section_contents:
                found_order.append((name, line_no))
                section_contents[name] = []
            if inline:
                section_contents[name].append(inline)
            continue
        if current is not None and stripped:
            section_contents[current].append(stripped)

    found_names = [name for name, _ in found_order]
    for req in REQUIRED_SECTIONS:
        if req not in section_contents:
            errors.append(
                _finding("E-MISSING-SECTION", f"Missing required section '{req}:'.", 0)
            )

    present_expected = [req for req in REQUIRED_SECTIONS if req in found_names]
    if found_names and found_names != present_expected:
        first_line = found_order[0][1] if found_order else 0
        errors.append(
            _finding(
                "E-SECTION-ORDER",
                f"Sections must appear in order Why -> What -> How -> Impact (got {' -> '.join(found_names)}).",
                first_line,
            )
        )

    for name, sec_line in found_order:
        joined = " ".join(section_contents[name]).strip()
        # Strip bullet markers when checking substance.
        cleaned = re.sub(r"(?:^|\s)[-*]\s+", " ", joined).strip()
        sections[name] = _redact_secrets(joined)
        if not cleaned:
            errors.append(
                _finding("E-EMPTY-SECTION", f"Section '{name}:' is empty.", sec_line)
            )
        elif BOILERPLATE_RE.match(cleaned):
            errors.append(
                _finding(
                    "E-BOILERPLATE-SECTION",
                    f"Section '{name}:' uses boilerplate ({cleaned!r}); explain it concretely.",
                    sec_line,
                )
            )
        elif len(cleaned) < MIN_SECTION_CHARS:
            errors.append(
                _finding(
                    "E-EMPTY-SECTION",
                    f"Section '{name}:' is too short ({len(cleaned)} chars; minimum {MIN_SECTION_CHARS}).",
                    sec_line,
                )
            )

    if strict and warnings:
        errors.extend(warnings)
        warnings = []

    ready = len(errors) == 0
    return {
        "status": "READY" if ready else "NOT_READY",
        "ready": ready,
        "errors": errors,
        "warnings": warnings,
        "sections": sections,
    }


def _wrap_paragraph(text: str, width: int = WRAP_WIDTH) -> list[str]:
    collapsed = " ".join(text.strip().split())
    if not collapsed:
        return []
    return textwrap.wrap(collapsed, width=width, break_long_words=False, break_on_hyphens=False)


def _wrap_bullet(text: str, width: int = WRAP_WIDTH) -> list[str]:
    collapsed = " ".join(text.strip().lstrip("-*").strip().split())
    if not collapsed:
        return []
    return textwrap.wrap(
        collapsed,
        width=width,
        initial_indent="- ",
        subsequent_indent="  ",
        break_long_words=False,
        break_on_hyphens=False,
    )


def _write_or_print(content: str, out_path: str | None) -> None:
    if out_path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    else:
        sys.stdout.write(content)


def cmd_template(args: argparse.Namespace) -> int:
    if args.gitmessage:
        if not GITMESSAGE_PATH.is_file():
            print(f"error: missing gitmessage template: {GITMESSAGE_PATH}", file=sys.stderr)
            return 2
        content = GITMESSAGE_PATH.read_text(encoding="utf-8")
    else:
        content = PLAIN_TEMPLATE
    try:
        _write_or_print(content, args.out)
    except OSError as exc:
        print(f"error: failed to write template: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    if not project.is_dir():
        print(f"error: project directory not found: {project}", file=sys.stderr)
        return 2

    try:
        inside = _run_git(project, "rev-parse", "--is-inside-work-tree")
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        print(f"error: not a git repository: {project}", file=sys.stderr)
        return 2

    branch = _run_git(project, "branch", "--show-current").stdout.strip()
    hazards: list[dict[str, str]] = []
    if branch in PROTECTED_BRANCHES:
        hazards.append(
            {
                "kind": "protected_branch",
                "detail": f"Current branch is protected ({branch}); create a feature/unit branch first.",
            }
        )

    if args.rev:
        mode = f"rev:{args.rev}"
        # Validate revision safely (reject options starting with '-').
        chk = _run_git(project, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{args.rev}^{{commit}}")
        if chk.returncode != 0:
            print(f"error: invalid revision: {args.rev!r}", file=sys.stderr)
            return 2
        sha = chk.stdout.strip()
        numstat_out = _run_git(project, "show", "--numstat", "--format=", sha).stdout
        status_out = _run_git(project, "show", "--name-status", "--format=", sha).stdout
        diff_out = _run_git(project, "show", "--unified=0", "--format=", sha).stdout
    elif args.staged:
        mode = "staged"
        numstat_out = _run_git(project, "diff", "--cached", "--numstat").stdout
        status_out = _run_git(project, "diff", "--cached", "--name-status").stdout
        diff_out = _run_git(project, "diff", "--cached", "--unified=0").stdout
    else:
        mode = "working-tree"
        numstat_out = _run_git(project, "diff", "--numstat").stdout
        status_out = _run_git(project, "diff", "--name-status").stdout
        diff_out = _run_git(project, "diff", "--unified=0").stdout

    status_map: dict[str, str] = {}
    for line in status_out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            status_map[parts[-1]] = parts[0]

    files: list[dict[str, Any]] = []
    total_add = 0
    total_del = 0
    for line in numstat_out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s, path = parts[0], parts[1], parts[-1]
        added = int(add_s) if add_s.isdigit() else 0
        deleted = int(del_s) if del_s.isdigit() else 0
        total_add += added
        total_del += deleted
        files.append(
            {
                "path": path,
                "status": status_map.get(path, "M"),
                "added": added,
                "deleted": deleted,
            }
        )
        if SENSITIVE_FILE_RE.search(path) and not ENV_TEMPLATE_RE.search(path):
            hazards.append(
                {
                    "kind": "sensitive_file",
                    "detail": f"Sensitive file in diff: {path} (contents redacted).",
                }
            )
        if LOG_FILE_RE.search(path):
            hazards.append(
                {
                    "kind": "debug_artifact",
                    "detail": f"Log file artifact in diff: {path}",
                }
            )

    current_file = "<unknown>"
    secret_hits: set[tuple[str, str]] = set()
    path_hits: set[str] = set()
    debug_hits: set[tuple[str, str]] = set()
    for line in diff_out.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        added_text = line[1:]
        for label, pat in SECRET_PATTERNS:
            if pat.search(added_text):
                secret_hits.add((current_file, label))
        if LOCAL_PATH_RE.search(added_text):
            path_hits.add(current_file)
        for label, pat in DEBUG_PATTERNS:
            if pat.search(added_text):
                debug_hits.add((current_file, label))

    for file_path, label in sorted(secret_hits):
        hazards.append(
            {
                "kind": "secret_pattern",
                "detail": f"Potential {label} detected in {file_path} (value redacted).",
            }
        )
    for file_path in sorted(path_hits):
        hazards.append(
            {
                "kind": "local_path",
                "detail": f"Hardcoded local user path (/Users/... or /home/...) added in {file_path}.",
            }
        )
    for file_path, label in sorted(debug_hits):
        hazards.append(
            {
                "kind": "debug_artifact",
                "detail": f"Debug call ({label}) added in {file_path}.",
            }
        )

    payload: dict[str, Any] = {
        "project": project.name,
        "branch": branch or "(detached)",
        "mode": mode,
        "file_count": len(files),
        "insertions": total_add,
        "deletions": total_del,
        "files": files,
        "hazards": hazards,
    }

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        lines = [
            f"# Diff Inspection: {payload['project']}",
            "",
            f"- **Branch**: `{payload['branch']}`",
            f"- **Mode**: `{payload['mode']}`",
            f"- **Files Changed**: {payload['file_count']} (+{payload['insertions']} / -{payload['deletions']})",
            "",
            "## Files",
        ]
        if files:
            for item in files:
                lines.append(f"- `{item['status']}` `{item['path']}` (+{item['added']} / -{item['deleted']})")
        else:
            lines.append("- _(no changes found)_")
        lines.append("")
        lines.append("## Safety Hazards")
        if hazards:
            for h in hazards:
                lines.append(f"- **{h['kind']}**: {h['detail']}")
        else:
            lines.append("- _(none detected)_")
        print("\n".join(lines))

    return 0


def cmd_render(args: argparse.Namespace) -> int:
    scope_part = f"({args.scope.strip()})" if args.scope and args.scope.strip() else ""
    bang = "!" if (args.breaking_bang or args.breaking) else ""
    header = f"{args.type}{scope_part}{bang}: {args.subject.strip()}"

    parts: list[str] = [header, ""]
    parts.append("Why:")
    parts.extend(_wrap_paragraph(args.why))
    parts.append("")

    for label, items in (("What", args.what), ("How", args.how), ("Impact", args.impact)):
        parts.append(f"{label}:")
        for item in items:
            parts.extend(_wrap_bullet(item))
        parts.append("")

    trailers: list[str] = []
    if args.breaking:
        wrapped = textwrap.wrap(
            " ".join(args.breaking.strip().split()),
            width=WRAP_WIDTH,
            initial_indent="BREAKING CHANGE: ",
            subsequent_indent="  ",
            break_long_words=False,
            break_on_hyphens=False,
        )
        trailers.extend(wrapped)
    for ref in args.refs or []:
        trailers.append(f"Refs: {ref.strip()}")
    if trailers:
        parts.extend(trailers)
        parts.append("")

    rendered = "\n".join(parts).rstrip() + "\n"
    result = validate_message(rendered, strict=False)
    if not result["ready"]:
        print("NOT_READY", file=sys.stderr)
        for err in result["errors"]:
            print(f"line {err['line']}: [{err['code']}] {err['message']}", file=sys.stderr)
        return 1

    try:
        _write_or_print(rendered, args.out)
    except OSError as exc:
        print(f"error: failed to write output: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    target = args.file
    try:
        if target is None or target == "-":
            raw = sys.stdin.read()
        else:
            p = Path(target)
            if not p.is_file():
                print(f"error: file not found: {target}", file=sys.stderr)
                return 2
            raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"error: failed to read commit message: {exc}", file=sys.stderr)
        return 2

    result = validate_message(raw, strict=args.strict)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["status"])
        for err in result["errors"]:
            print(f"line {err['line']}: [{err['code']}] {err['message']}")
        for warn in result["warnings"]:
            print(f"line {warn['line']}: [WARN {warn['code']}] {warn['message']}")
    return 0 if result["ready"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Draft, inspect, render, and lint human-readable Why/What/How/Impact commit messages."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_tpl = sub.add_parser("template", help="Print or write the canonical commit template.")
    p_tpl.add_argument("--gitmessage", action="store_true", help="Emit the .gitmessage file with comments.")
    p_tpl.add_argument("--out", help="Write template to file path instead of stdout.")
    p_tpl.set_defaults(func=cmd_template)

    p_insp = sub.add_parser("inspect", help="Inspect git diff and safety hazards (secrets redacted).")
    p_insp.add_argument("--project", default=".", help="Path to git repository (default: current directory).")
    scope_grp = p_insp.add_mutually_exclusive_group()
    scope_grp.add_argument("--staged", action="store_true", help="Inspect staged changes (--cached).")
    scope_grp.add_argument("--rev", help="Inspect an existing commit revision.")
    p_insp.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_insp.set_defaults(func=cmd_inspect)

    p_ren = sub.add_parser("render", help="Render and validate a Why/What/How/Impact commit message.")
    p_ren.add_argument("--type", required=True, choices=COMMIT_TYPES, help="Conventional Commit type.")
    p_ren.add_argument("--scope", help="Optional Conventional Commit scope.")
    p_ren.add_argument("--subject", required=True, help="Plain-language imperative summary.")
    p_ren.add_argument("--breaking-bang", action="store_true", help="Append '!' to header type/scope.")
    p_ren.add_argument("--why", required=True, help="Motivation behind the change.")
    p_ren.add_argument("--what", action="append", required=True, help="Observable change bullet (repeatable).")
    p_ren.add_argument("--how", action="append", required=True, help="Approach/design bullet (repeatable).")
    p_ren.add_argument("--impact", action="append", required=True, help="Impact & verification bullet (repeatable).")
    p_ren.add_argument("--breaking", help="Optional BREAKING CHANGE trailer description.")
    p_ren.add_argument("--refs", action="append", help="Optional Refs trailer value (repeatable).")
    p_ren.add_argument("--out", help="Write rendered commit message to file instead of stdout.")
    p_ren.set_defaults(func=cmd_render)

    p_chk = sub.add_parser("check", help="Validate a commit message file (or stdin '-') for template compliance.")
    p_chk.add_argument("file", nargs="?", default="-", help="Path to commit message file, or '-' for stdin.")
    p_chk.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_chk.add_argument("--strict", action="store_true", help="Treat warnings as errors.")
    p_chk.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
