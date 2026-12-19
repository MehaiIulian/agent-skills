#!/usr/bin/env python3
"""Read-only brownfield codebase inventory scanner (stdlib only).

Produces a redacted structural summary (languages, manifests, entry points,
schemas/migrations, tests, env variable names only, hotspots, and skipped
secret files) in Markdown or JSON without modifying the target repository.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

MAX_READ_BYTES = 64 * 1024
TOP_HOTSPOTS = 15

SKIP_DIRS = frozenset({
    ".git",
    ".aidlc",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".env",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    ".cache",
    "vendor",
    "coverage",
    "htmlcov",
})

EXTENSION_LANGUAGE = {
    ".py": "Python",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".c": "C",
    ".h": "C/C++ Header",
    ".cc": "C++",
    ".cpp": "C++",
    ".hpp": "C++",
    ".swift": "Swift",
    ".scala": "Scala",
    ".sql": "SQL",
    ".sh": "Shell",
    ".bash": "Shell",
    ".ps1": "PowerShell",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".json": "JSON",
    ".toml": "TOML",
    ".xml": "XML",
    ".md": "Markdown",
    ".proto": "Protobuf",
    ".graphql": "GraphQL",
    ".gql": "GraphQL",
    ".tf": "Terraform",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
}

SOURCE_EXTENSIONS = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx",
    ".go", ".rs", ".java", ".kt", ".kts", ".cs", ".rb", ".php",
    ".c", ".cc", ".cpp", ".swift", ".scala", ".sh", ".sql",
})

MANIFEST_NAMES = frozenset({
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "requirements-dev.txt",
    "pipfile",
    "poetry.lock",
    "package.json",
    "tsconfig.json",
    "go.mod",
    "cargo.toml",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "gemfile",
    "composer.json",
    "makefile",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "pytest.ini",
    "jest.config.js",
    "jest.config.ts",
    "vitest.config.ts",
})

ENTRY_FILENAMES = frozenset({
    "main.py", "app.py", "server.py", "wsgi.py", "asgi.py", "manage.py", "cli.py", "__main__.py",
    "index.js", "index.ts", "server.js", "server.ts", "app.js", "app.ts", "main.js", "main.ts", "cli.js", "cli.ts",
    "main.go", "main.rs", "lib.rs", "index.php", "artisan", "config.ru",
})

SAFE_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
SECRET_EXTENSIONS = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".der"})
SECRET_NAME_RE = re.compile(
    r"(^|[._-])(id_rsa|id_ed25519|id_ecdsa|id_dsa|secrets?|credentials?|service[-_]?account|private[-_]?key)([._-]|$)",
    re.IGNORECASE,
)

ENV_TEMPLATE_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", re.MULTILINE)
ENV_LOOKUP_PATTERNS = (
    re.compile(r"os\.environ(?:\.get)?\s*[\[\(]\s*['\"]([A-Z][A-Z0-9_]{1,})['\"]"),
    re.compile(r"os\.getenv\s*\(\s*['\"]([A-Z][A-Z0-9_]{1,})['\"]"),
    re.compile(r"process\.env\.([A-Z][A-Z0-9_]{1,})"),
    re.compile(r"process\.env\s*\[\s*['\"]([A-Z][A-Z0-9_]{1,})['\"]\s*\]"),
    re.compile(r"os\.Getenv\s*\(\s*\"([A-Z][A-Z0-9_]{1,})\"\s*\)"),
    re.compile(r"env::var\s*\(\s*\"([A-Z][A-Z0-9_]{1,})\"\s*\)"),
    re.compile(r"System\.getenv\s*\(\s*\"([A-Z][A-Z0-9_]{1,})\"\s*\)"),
)
ENTRY_CONTENT_RE = re.compile(
    r"(if\s+__name__\s*==\s*['\"]__main__['\"]|@(?:app|router|bp)\.(?:route|get|post|put|patch|delete)\b|"
    r"app\.(?:get|post|put|patch|delete|listen)\s*\(|func\s+main\s*\(|fn\s+main\s*\(|"
    r"public\s+static\s+void\s+main\s*\()",
)
SCHEMA_NAME_RE = re.compile(r"(schema|migration|migrate|models?|entities|ddl)", re.IGNORECASE)
TEST_NAME_RE = re.compile(r"(^test_.*|_test\.[^.]+|\.test\.[^.]+|\.spec\.[^.]+|Tests?\.[^.]+)$")


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def _is_sensitive_file(name: str) -> bool:
    lower = name.lower()
    if lower in SAFE_ENV_TEMPLATES:
        return False
    if lower == ".env" or lower.startswith(".env."):
        return True
    suffix = Path(lower).suffix
    if suffix in SECRET_EXTENSIONS:
        return True
    return bool(SECRET_NAME_RE.search(lower))


def _is_test_file(rel_posix: str, name: str) -> bool:
    parts = {p.lower() for p in Path(rel_posix).parts[:-1]}
    if parts & {"tests", "test", "__tests__", "spec", "specs"}:
        return True
    return bool(TEST_NAME_RE.search(name))


def _is_schema_file(rel_posix: str, name: str) -> bool:
    lower = name.lower()
    suffix = Path(lower).suffix
    if suffix in {".sql", ".prisma", ".graphql", ".gql", ".proto"}:
        return True
    parts = {p.lower() for p in Path(rel_posix).parts[:-1]}
    if parts & {"migrations", "migrate", "schema", "schemas", "alembic"}:
        return True
    return suffix in SOURCE_EXTENSIONS and bool(SCHEMA_NAME_RE.search(Path(lower).stem))


def _read_bounded_text(path: Path) -> tuple[str, bool]:
    """Read at most MAX_READ_BYTES as UTF-8 text; returns (text, truncated)."""
    with path.open("rb") as fh:
        raw = fh.read(MAX_READ_BYTES + 1)
    truncated = len(raw) > MAX_READ_BYTES
    data = raw[:MAX_READ_BYTES]
    if b"\x00" in data:
        return "", truncated
    return data.decode("utf-8", errors="ignore"), truncated


def _detect_test_runners(manifests: list[str], test_files: list[str], root: Path) -> list[str]:
    runners: list[str] = []
    manifest_set = {Path(m).name.lower() for m in manifests}
    if "pytest.ini" in manifest_set or any(Path(t).suffix == ".py" for t in test_files):
        if "pyproject.toml" in manifest_set:
            try:
                text, _ = _read_bounded_text(root / "pyproject.toml")
                if "pytest" in text.lower():
                    runners.append("pytest")
            except OSError:
                pass
        if "pytest" not in runners and "pytest.ini" in manifest_set:
            runners.append("pytest")
        if "unittest" not in runners and any(Path(t).suffix == ".py" for t in test_files):
            runners.append("python -m unittest / pytest")
    if "jest.config.js" in manifest_set or "jest.config.ts" in manifest_set:
        runners.append("jest")
    if "vitest.config.ts" in manifest_set:
        runners.append("vitest")
    if "go.mod" in manifest_set:
        runners.append("go test ./...")
    if "cargo.toml" in manifest_set:
        runners.append("cargo test")
    if "package.json" in manifest_set:
        try:
            text, _ = _read_bounded_text(root / "package.json")
            pkg = json.loads(text)
            test_script = str((pkg.get("scripts") or {}).get("test", "")).strip()
            if test_script and "no test specified" not in test_script.lower():
                runners.append(f"npm test ({test_script[:60]})")
        except (OSError, json.JSONDecodeError):
            pass
    return runners


def scan_project(project: Path, max_files: int = 2000) -> dict[str, Any]:
    root = project.resolve()
    languages: Counter[str] = Counter()
    manifests: list[str] = []
    entry_points: list[str] = []
    schemas: list[str] = []
    test_files: list[str] = []
    env_var_names: set[str] = set()
    redacted_secret_files: list[str] = []
    skipped_symlinks: list[str] = []
    hotspots: list[dict[str, Any]] = []
    total_files = 0
    truncated_scan = False

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS:
                continue
            cand = cur_dir / d
            if cand.is_symlink():
                skipped_symlinks.append(cand.relative_to(root).as_posix())
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if total_files >= max_files:
                truncated_scan = True
                break
            fpath = cur_dir / fname
            rel_posix = fpath.relative_to(root).as_posix()

            if fpath.is_symlink() and not _is_within(fpath, root):
                skipped_symlinks.append(rel_posix)
                continue
            if fpath.is_symlink():
                skipped_symlinks.append(rel_posix)
                continue
            if not fpath.is_file():
                continue

            total_files += 1
            lower = fname.lower()

            if _is_sensitive_file(fname):
                redacted_secret_files.append(rel_posix)
                continue

            suffix = Path(lower).suffix
            lang = EXTENSION_LANGUAGE.get(suffix)
            if lang:
                languages[lang] += 1

            is_manifest = lower in MANIFEST_NAMES or rel_posix.startswith(".github/workflows/")
            if is_manifest:
                manifests.append(rel_posix)

            is_test = _is_test_file(rel_posix, fname)
            if is_test:
                test_files.append(rel_posix)

            if _is_schema_file(rel_posix, fname):
                schemas.append(rel_posix)

            is_env_template = lower in SAFE_ENV_TEMPLATES
            is_entry = lower in ENTRY_FILENAMES and not is_test
            if is_entry:
                entry_points.append(rel_posix)

            if not (is_env_template or suffix in SOURCE_EXTENSIONS):
                continue

            try:
                text, was_truncated = _read_bounded_text(fpath)
            except OSError:
                continue
            if not text:
                continue

            if is_env_template:
                for match in ENV_TEMPLATE_KEY_RE.finditer(text):
                    env_var_names.add(match.group(1))
                continue

            for pattern in ENV_LOOKUP_PATTERNS:
                for match in pattern.finditer(text):
                    env_var_names.add(match.group(1))

            if not is_test and not is_entry and ENTRY_CONTENT_RE.search(text):
                entry_points.append(rel_posix)

            if not is_test:
                line_count = text.count("\n") + (0 if text.endswith("\n") else 1)
                hotspots.append({
                    "path": rel_posix,
                    "lines": line_count,
                    "truncated": was_truncated,
                })
        if truncated_scan:
            break

    hotspots.sort(key=lambda item: (-item["lines"], item["path"]))
    test_runners = _detect_test_runners(manifests, test_files, root)

    return {
        "project": root.name,
        "files_scanned": total_files,
        "max_files": max_files,
        "truncated": truncated_scan,
        "languages": dict(languages.most_common()),
        "manifests": sorted(set(manifests)),
        "entry_points": sorted(set(entry_points)),
        "schemas_and_migrations": sorted(set(schemas)),
        "test_files": sorted(set(test_files)),
        "test_runners": test_runners,
        "env_var_names": sorted(env_var_names),
        "redacted_secret_files": sorted(set(redacted_secret_files)),
        "skipped_symlinks": sorted(set(skipped_symlinks)),
        "hotspots": hotspots[:TOP_HOTSPOTS],
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Brownfield Inventory: {report['project']}",
        "",
        f"- **Files scanned**: {report['files_scanned']}"
        + (" (truncated at `--max-files`)" if report["truncated"] else ""),
        f"- **Languages**: "
        + (", ".join(f"{k} ({v})" for k, v in report["languages"].items()) or "none detected"),
        f"- **Test runners (detected)**: "
        + (", ".join(report["test_runners"]) or "none detected"),
        "",
    ]

    def _section(title: str, items: list[str]) -> None:
        lines.append(f"## {title}")
        if items:
            for item in items:
                lines.append(f"- `{item}`")
        else:
            lines.append("- _(none)_")
        lines.append("")

    _section("Manifests & Configs", report["manifests"])
    _section("Candidate Entry Points", report["entry_points"])
    _section("Schemas & Migrations", report["schemas_and_migrations"])
    _section("Environment Variable Names (Values Redacted)", report["env_var_names"])
    _section("Redacted Sensitive Files (Contents Not Read)", report["redacted_secret_files"])
    _section(f"Test Files ({len(report['test_files'])})", report["test_files"][:30])

    lines.append("## Largest Source Files (Hotspots)")
    if report["hotspots"]:
        for hs in report["hotspots"]:
            suffix = "+" if hs["truncated"] else ""
            lines.append(f"- `{hs['path']}` ({hs['lines']}{suffix} lines)")
    else:
        lines.append("- _(none)_")
    lines.append("")

    if report["skipped_symlinks"]:
        _section("Skipped Symlinks", report["skipped_symlinks"])

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only brownfield codebase inventory scanner (never reads secret file contents)."
    )
    parser.add_argument("--project", required=True, help="Target repository directory to inspect.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON instead of Markdown.")
    parser.add_argument(
        "--max-files",
        type=int,
        default=2000,
        help="Maximum number of files to inspect (default: 2000).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_files < 1:
        print("Error: --max-files must be >= 1.", file=sys.stderr)
        return 1
    project = Path(args.project)
    if not project.is_dir():
        print(f"Error: project directory not found: {project}", file=sys.stderr)
        return 1

    report = scan_project(project, max_files=args.max_files)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
