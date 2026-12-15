#!/usr/bin/env python3
"""Core static scan of every harness Python file (FR-18, BR-13; N3, N5 simple scan, D11).

The harness sources are parsed with `ast` only: nothing under `harnesses/` is imported or run
in this process. Rule set A applies to each `harnesses/*/adapter.py`, rule set B to every other
`harnesses/**/*.py` (incl. harness tests). The checker itself is self-tested on bad snippets.

Covers: FR-18, BR-13, BR-3
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _harness  # noqa: E402

# --- policy (core-owned; extending any set is a core PR) ------------------------------------

#: Core libraries an adapter may import (BR-13b: the public core surface for adapters).
CORE_LIBS: frozenset[str] = frozenset(_harness.CORE_MODULES)
#: Standard-library modules an adapter may import (deny by default; no sys/importlib/subprocess).
ADAPTER_STDLIB: frozenset[str] = frozenset({
    "__future__", "collections", "copy", "dataclasses", "fnmatch", "functools", "hashlib",
    "itertools", "json", "os", "pathlib", "re", "shlex", "shutil", "stat", "string", "textwrap",
    "typing",
})
#: Names whose use in an adapter is forbidden (code loading, dynamic attribute or scope access).
ADAPTER_FORBIDDEN_NAMES: frozenset[str] = frozenset({
    "exec", "eval", "compile", "setattr", "delattr", "globals", "vars", "__import__",
    "importlib", "__builtins__", "load_adapter",
})
#: Core-only adapter loading/running names (`_harness`): flagged when imported (incl. `as` aliases),
#: reached as an attribute, or named by a literal `getattr` in an adapter (U10 r1 F-1).
ADAPTER_CORE_ONLY_NAMES: frozenset[str] = frozenset({
    "load_adapter", "adapters", "call_adapter", "clear_adapter_cache", "run_harness_suites",
})
#: In-place mutators that must never be called on names imported from core modules.
MUTATORS: frozenset[str] = frozenset({
    "update", "clear", "pop", "popitem", "setdefault", "add", "discard", "remove", "append",
    "extend", "insert",
})
#: Process-spawning `os` attributes (D11 residual): flagged by attribute, `from` import or literal getattr.
ADAPTER_PROCESS_ATTRS: frozenset[str] = frozenset({
    "system", "popen", "posix_spawn", "posix_spawnp", "fork", "forkpty", "startfile",
    "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
    "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe",
})
#: Literals an adapter may not contain (core owns the hook script and overlay loading).
ADAPTER_FORBIDDEN_LITERALS: tuple[str, ...] = ("gate_guard.py", "overlay.json", "overlay.defaults.json")
#: Rule set B (harness tests and helpers): imports and dunders that reach interpreter internals.
OTHER_FORBIDDEN_IMPORTS: frozenset[str] = frozenset({"ctypes", "gc", "builtins"})
OTHER_FORBIDDEN_DUNDERS: frozenset[str] = frozenset({"__code__", "__globals__", "__builtins__"})


def core_module_names(repo_root: Path = REPO_ROOT) -> frozenset[str]:
    """Every core module a harness file could import: the core libs plus every `scripts/*.py`."""
    return CORE_LIBS | frozenset(p.stem for p in (repo_root / "scripts").glob("*.py"))


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.detail}"


def _root_name(node: ast.AST) -> str | None:
    """Name at the root of an attribute/subscript chain (`a.b[c].d` -> `a`), else None."""
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _store_targets(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        targets = [node.target]
    elif isinstance(node, ast.Delete):
        targets = list(node.targets)
    else:
        return []
    flat: list[ast.AST] = []
    while targets:
        target = targets.pop()
        if isinstance(target, (ast.Tuple, ast.List)):
            targets.extend(target.elts)
        elif isinstance(target, ast.Starred):
            targets.append(target.value)
        else:
            flat.append(target)
    return flat


def _environ_aliases(tree: ast.AST, guarded_root: Callable[[str | None], bool]) -> set[str]:
    """Local names bound to `os.environ` (U10 security r1 L3): `from <m> import environ [as e]`, and
    `e = <imported>.environ` / `e = <alias>` by assignment or walrus, to a fixed point (scope-insensitive)."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases |= {a.asname or a.name for a in node.names if a.name == "environ"}

    def is_environ(value: ast.AST | None) -> bool:
        if isinstance(value, ast.Attribute):
            return value.attr == "environ" and guarded_root(_root_name(value))
        return isinstance(value, ast.Name) and value.id in aliases

    bindings: list[tuple[ast.AST, ast.AST | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            bindings += [(t, node.value) for t in node.targets]
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            bindings.append((node.target, node.value))
    changed = True
    while changed:
        changed = False
        for target, value in bindings:
            if isinstance(target, ast.Name) and target.id not in aliases and is_environ(value):
                aliases.add(target.id)
                changed = True
    return aliases


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                ids.add(id(body[0].value))
    return ids


def scan_source(source: str, rel: str, rule_set: str, harness: str | None = None,
                core_modules: frozenset[str] | None = None) -> list[Finding]:
    """Findings of rule set `A` (adapter of `harness`) or `B` (any other harness file)."""
    if rule_set not in ("A", "B"):
        raise ValueError(f"unknown rule set {rule_set!r}")
    core = core_module_names() if core_modules is None else core_modules
    tree = ast.parse(source, filename=rel)
    out: list[Finding] = []

    def add(node: ast.AST, rule: str, detail: str) -> None:
        out.append(Finding(rel, getattr(node, "lineno", 0), rule, detail))

    # Pass 1: every import anywhere in the file (scope-insensitive, conservative).
    module_alias: dict[str, str] = {}   # local name -> module   (`import x`, `import x as y`)
    imported_from: dict[str, str] = {}  # local name -> module   (`from x import y`)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                module_alias[alias.asname or top] = alias.name if alias.asname else top
                if rule_set == "A" and top not in ADAPTER_STDLIB and alias.name not in CORE_LIBS:
                    add(node, "A-import", f"import {alias.name!r} is outside the adapter allow-list")
                if rule_set == "B" and top in OTHER_FORBIDDEN_IMPORTS:
                    add(node, "B-import", f"import {alias.name!r} is forbidden in harness files")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            top = module.split(".")[0]
            for alias in node.names:
                imported_from[alias.asname or alias.name] = module
                if rule_set == "A" and alias.name == "*":
                    add(node, "A-import", f"from {module} import * hides which names the adapter uses")
                if rule_set == "A" and alias.name in ADAPTER_CORE_ONLY_NAMES:
                    add(node, "A-name", f"import of {alias.name!r} is core-only")
                if rule_set == "A" and alias.name == "sys":
                    add(node, "A-name", f"from {module} import sys reaches sys.path/sys.modules (core-only)")
                if rule_set == "A" and alias.name in ADAPTER_PROCESS_ATTRS:
                    add(node, "A-process", f"from {module} import {alias.name} spawns processes")
            if rule_set == "A" and (node.level or (top not in ADAPTER_STDLIB and module not in CORE_LIBS)):
                add(node, "A-import", f"from {'.' * node.level}{module} import is outside the adapter allow-list")
            if rule_set == "B" and top in OTHER_FORBIDDEN_IMPORTS:
                add(node, "B-import", f"from {module} import is forbidden in harness files")

    def is_core_module(name: str) -> bool:
        return name.split(".")[0] in core

    def guarded_root(root: str | None) -> bool:
        """A name the file got from an import: any module (A) or a core module only (B)."""
        if root is None:
            return False
        if root in module_alias:
            return rule_set == "A" or is_core_module(module_alias[root])
        if root in imported_from:
            return rule_set == "A" or is_core_module(imported_from[root])
        return False

    docstrings = _docstring_nodes(tree)
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    other_names = [h for h in _harness.HARNESSES if h != harness]
    env_aliases = _environ_aliases(tree, guarded_root) if rule_set == "A" else set()

    for node in ast.walk(tree):
        # Stores / deletes on imported modules or imported names (both rule sets).
        for target in _store_targets(node):
            if rule_set == "A" and _root_name(target) in env_aliases and (
                    not isinstance(target, ast.Name) or isinstance(node, ast.AugAssign)):
                add(node, "A-environ", f"write to {ast.unparse(target)!r} (an os.environ alias)")
            elif isinstance(target, (ast.Attribute, ast.Subscript)) and guarded_root(_root_name(target)):
                add(node, f"{rule_set}-store", f"assignment/del on {ast.unparse(target)!r} (an imported name)")
            elif rule_set == "A" and isinstance(target, ast.Name) and (
                    target.id in imported_from or target.id in module_alias):
                add(node, "A-store", f"rebinding imported name {target.id!r}")

        if isinstance(node, ast.Attribute):
            dunder = node.attr.startswith("__") and node.attr.endswith("__")
            if rule_set == "A" and dunder:
                add(node, "A-dunder", f"dunder attribute access {ast.unparse(node)!r}")
            if rule_set == "B" and node.attr in OTHER_FORBIDDEN_DUNDERS:
                add(node, "B-dunder", f"dunder attribute access {ast.unparse(node)!r}")
            if rule_set == "A" and node.attr in ADAPTER_CORE_ONLY_NAMES:
                add(node, "A-name", f"{node.attr} is core-only")
            if rule_set == "A" and isinstance(node.value, ast.Name) and node.value.id == "sys" \
                    and node.attr in ("path", "modules"):
                add(node, "A-name", f"sys.{node.attr} is core-only")
            if rule_set == "A" and node.attr == "sys" and guarded_root(_root_name(node)):
                add(node, "A-name", f"{ast.unparse(node)} reaches sys.path/sys.modules (core-only)")
            if rule_set == "A" and node.attr in ADAPTER_PROCESS_ATTRS and guarded_root(_root_name(node)):
                add(node, "A-process", f"{ast.unparse(node)} spawns processes")
            if rule_set == "A" and node.attr in ("putenv", "unsetenv") and _root_name(node) == "os":
                add(node, "A-environ", f"{ast.unparse(node)} changes the process environment")

        elif isinstance(node, ast.Name):
            if rule_set == "A" and node.id in ADAPTER_FORBIDDEN_NAMES:
                add(node, "A-name", f"use of {node.id!r} is forbidden in adapters")
            if rule_set == "B" and node.id == "__builtins__":
                add(node, "B-dunder", "use of '__builtins__'")
            if rule_set == "A" and node.id == "getattr" and id(node) not in called:
                add(node, "A-getattr", "getattr outside a literal-name call")

        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "getattr":
                name = node.args[1] if len(node.args) >= 2 else None
                literal = isinstance(name, ast.Constant) and isinstance(name.value, str)
                if rule_set == "A" and not literal:
                    add(node, "A-getattr", "getattr with a non-literal attribute name")
                if rule_set == "A" and literal and name.value in ADAPTER_CORE_ONLY_NAMES | {"sys"}:
                    add(node, "A-name", f"getattr of {name.value!r} is core-only")
                if rule_set == "A" and literal and name.value in ADAPTER_PROCESS_ATTRS:
                    add(node, "A-process", f"getattr of {name.value!r} spawns processes")
                if literal and name.value.startswith("__") and name.value.endswith("__") and (
                        rule_set == "A" or name.value in OTHER_FORBIDDEN_DUNDERS):
                    add(node, f"{rule_set}-dunder", f"getattr of dunder {name.value!r}")
            if rule_set == "A" and isinstance(func, ast.Attribute) and func.attr in MUTATORS \
                    and _root_name(func.value) in env_aliases:
                add(node, "A-environ", f"{ast.unparse(func)}() mutates an os.environ alias")
            elif rule_set == "A" and isinstance(func, ast.Attribute) and func.attr in MUTATORS:
                root = _root_name(func.value)
                via_module = root in module_alias and not isinstance(func.value, ast.Name)
                via_name = root in imported_from
                source = module_alias.get(root or "") if via_module else imported_from.get(root or "")
                if (via_module or via_name) and source is not None and (
                        is_core_module(source) or ast.unparse(func.value).startswith("os.environ")
                        or (via_name and source == "os" and root == "environ")):
                    add(node, "A-mutate", f"{ast.unparse(func)}() mutates an imported core/env object")

        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and rule_set == "A" \
                and id(node) not in docstrings:
            for other in other_names:
                if other in node.value:
                    add(node, "A-harness", f"literal names the other harness {other!r}")
            for literal in ADAPTER_FORBIDDEN_LITERALS:
                if literal in node.value:
                    add(node, "A-literal", f"literal {literal!r} is core-owned")
    return sorted(set(out), key=lambda f: (f.line, f.rule, f.detail))


def harness_python_files(repo_root: Path = REPO_ROOT) -> list[tuple[Path, str, str]]:
    """`(path, rule set, harness)` for every `harnesses/**/*.py` (A for `harnesses/<h>/adapter.py`)."""
    base = repo_root / "harnesses"
    out: list[tuple[Path, str, str]] = []
    for path in sorted(base.rglob("*.py")):
        rel = path.relative_to(base)
        if "__pycache__" in rel.parts:
            continue
        harness = rel.parts[0]
        rule_set = "A" if len(rel.parts) == 2 and rel.parts[1] == "adapter.py" else "B"
        out.append((path, rule_set, harness))
    return out


def scan_repo(repo_root: Path = REPO_ROOT) -> list[Finding]:
    findings: list[Finding] = []
    core = core_module_names(repo_root)
    for path, rule_set, harness in harness_python_files(repo_root):
        rel = path.relative_to(repo_root).as_posix()
        findings.extend(scan_source(path.read_text(encoding="utf-8"), rel, rule_set, harness, core))
    return findings


def _scan(snippet: str, rule_set: str = "A", harness: str = "claude-code") -> list[Finding]:
    return scan_source(snippet, f"harnesses/{harness}/x.py", rule_set, harness)


class HarnessTreeStaticScanTest(unittest.TestCase):
    """FR-18 on the real tree: rule set A on each adapter, rule set B on every other file."""

    def test_every_registered_harness_has_a_scanned_adapter(self) -> None:
        files = harness_python_files()
        adapters = {h for _p, rule_set, h in files if rule_set == "A"}
        self.assertEqual(adapters, set(_harness.HARNESSES))
        self.assertTrue(any(rule_set == "B" for _p, rule_set, _h in files), "harness tests must be scanned too")

    def test_adapters_satisfy_rule_set_a(self) -> None:
        for path, rule_set, harness in harness_python_files():
            if rule_set != "A":
                continue
            with self.subTest(path=path.relative_to(REPO_ROOT).as_posix()):
                findings = scan_source(path.read_text(encoding="utf-8"),
                                       path.relative_to(REPO_ROOT).as_posix(), "A", harness)
                self.assertEqual([], [str(f) for f in findings])

    def test_other_harness_files_satisfy_rule_set_b(self) -> None:
        for path, rule_set, harness in harness_python_files():
            if rule_set != "B":
                continue
            with self.subTest(path=path.relative_to(REPO_ROOT).as_posix()):
                findings = scan_source(path.read_text(encoding="utf-8"),
                                       path.relative_to(REPO_ROOT).as_posix(), "B", harness)
                self.assertEqual([], [str(f) for f in findings])

    def test_scan_never_imports_harness_code(self) -> None:
        # In a child process: other core test modules load adapters into this one at import time
        # (e.g. test_tuning_cli), which made an in-process sys.modules check order-dependent.
        child = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import test_adapter_static as m\n"
            "m.scan_repo()\n"
            "root = (m.REPO_ROOT / 'harnesses').resolve()\n"
            "print(json.dumps(sorted(n for n, mod in list(sys.modules.items()) if getattr(mod, '__file__', None)\n"
            "                        and Path(mod.__file__).resolve().is_relative_to(root))))\n"
        )
        proc = subprocess.run([sys.executable, "-c", child, str(REPO_ROOT / "tests")],
                              capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual([], json.loads(proc.stdout))


class RuleSetASelfTest(unittest.TestCase):
    """The checker reports each FR-18 rule A violation on the offending line."""

    CASES = (
        # (snippet, expected rule, line)  -- FR-18 acceptance snippets first
        ("import _install_lib\n_install_lib._guard = lambda *a: None\n", "A-store", 2),
        ("from _harness import ROLE_TOOL_FLOOR\nROLE_TOOL_FLOOR['verifier'] = frozenset()\n", "A-store", 2),
        ("def f(): pass\ndef g(): pass\nf.__code__ = g.__code__\n", "A-dunder", 3),
        ("import os\nos.path.realpath = str\n", "A-store", 2),
        ("import sys\nsys.path.insert(0, 'x')\n", "A-import", 1),
        ("import sys\nsys.path.insert(0, 'x')\n", "A-name", 2),
        ("import importlib\n", "A-import", 1),
        ("x = __import__('os')\n", "A-name", 1),
        ("exec('1')\n", "A-name", 1),
        ("eval('1')\n", "A-name", 1),
        ("compile('1', 'f', 'exec')\n", "A-name", 1),
        ("import _harness\nsetattr(_harness, 'X', 1)\n", "A-name", 2),
        ("import _harness\ndelattr(_harness, 'X')\n", "A-name", 2),
        ("g = globals()\n", "A-name", 1),
        ("v = vars()\n", "A-name", 1),
        ("import _harness\nname = 'X'\ngetattr(_harness, name)\n", "A-getattr", 3),
        ("import _harness\ngetattr(_harness, '__dict__')\n", "A-dunder", 2),
        ("f = getattr\n", "A-getattr", 1),
        ("import _harness\nx = _harness.__dict__\n", "A-dunder", 2),
        ("import _render\n_render.OVERLAY_INSTRUCTIONS_PREAMBLE += 'x'\n", "A-store", 2),
        ("import _harness\ndel _harness.ROLE_TOOL_FLOOR\n", "A-store", 2),
        ("from _harness import ROLE_TOOL_FLOOR\nROLE_TOOL_FLOOR.update({})\n", "A-mutate", 2),
        ("import _install_lib\n_install_lib.PLUGIN_IGNORED_ENTRIES.discard('tests')\n", "A-mutate", 2),
        ("from _install_lib import _guard\n_guard = print\n", "A-store", 2),
        ("import os\nos.environ['HOME'] = '/x'\n", "A-store", 2),
        ("import os\nos.environ.update(HOME='/x')\n", "A-mutate", 2),
        ("import os\nos.putenv('HOME', '/x')\n", "A-environ", 2),
        ("import subprocess\n", "A-import", 1),
        ("from . import x\n", "A-import", 1),
        ("import _harness\n_harness.load_adapter(1, 'antigravity')\n", "A-name", 2),
        ("P = 'harnesses/antigravity/agents'\n", "A-harness", 1),
        ("C = 'python3 ./scripts/hooks/gate_guard.py'\n", "A-literal", 1),
        ("open('harnesses/claude-code/overlay.json')\n", "A-literal", 1),
        # U10 r1 F-1: core-only adapter loading reached by import, alias, attribute or literal getattr
        ("from _harness import load_adapter\n", "A-name", 1),
        ("from _harness import load_adapter as la\nla(1, 'antigravity')\n", "A-name", 1),
        ("import _harness as h\nh.load_adapter(1, 'antigravity')\n", "A-name", 2),
        ("import _harness\ngetattr(_harness, 'call_adapter')\n", "A-name", 2),
        ("from _harness import *\n", "A-import", 1),
    )
    #: Every core-only adapter-loading name, by `from` import (plain and aliased) and by attribute.
    CORE_ONLY_CASES = tuple(
        case for name in ("load_adapter", "adapters", "call_adapter", "clear_adapter_cache", "run_harness_suites")
        for case in ((f"from _harness import {name}\n", "A-name", 1),
                     (f"from _harness import {name} as alias\nalias()\n", "A-name", 1),
                     (f"import _harness\n_harness.{name}()\n", "A-name", 2),
                     (f"import _harness as h\nx = h.{name}\n", "A-name", 2))
    )
    #: U10 security r1 L3: `sys` reached through `os` (or any imported module), never only as `sys`.
    OS_SYS_CASES = (
        ("import os\nos.sys.path.insert(0, 'x')\n", "A-name", 2),
        ("import os\nh = os.sys.modules['_harness']\n", "A-name", 2),
        ("import os\ns = os.sys\n", "A-name", 2),
        ("import os as o\no.sys.path.append('x')\n", "A-name", 2),
        ("import shutil\nshutil.sys.modules.pop('_harness')\n", "A-name", 2),
        ("from os import sys\n", "A-name", 1),
        ("import os\ngetattr(os, 'sys')\n", "A-name", 2),
    )
    #: U10 security r1 L3 (FR-18): writes to the process environment through an `os.environ` alias.
    ENVIRON_ALIAS_CASES = (
        ("import os\ne = os.environ\ne['HOME'] = '/x'\n", "A-environ", 3),
        ("import os\ne = os.environ\ne.update(HOME='/x')\n", "A-environ", 3),
        ("import os\ne = os.environ\ndel e['HOME']\n", "A-environ", 3),
        ("import os\ne = os.environ\ne |= {'HOME': '/x'}\n", "A-environ", 3),
        ("import os\ne: dict = os.environ\ne.setdefault('HOME', '/x')\n", "A-environ", 3),
        ("import os\ne = os.environ\nf = e\nf.pop('HOME')\n", "A-environ", 4),
        ("import os\nif (e := os.environ):\n    e.clear()\n", "A-environ", 3),
        ("from os import environ as e\ne['HOME'] = '/x'\n", "A-environ", 2),
        ("from os import environ as e\ne.update(HOME='/x')\n", "A-environ", 2),
        ("import shutil\ne = shutil.os.environ\ne['HOME'] = '/x'\n", "A-environ", 3),
    )
    #: U10 security r1 L3 (D11 residual): process-spawning `os` attributes, by attribute, import or getattr.
    PROCESS_CASES = tuple(
        case for name in sorted(ADAPTER_PROCESS_ATTRS)
        for case in ((f"import os\nos.{name}('x')\n", "A-process", 2),
                     (f"import os as o\nf = o.{name}\n", "A-process", 2),
                     (f"import shutil\nshutil.os.{name}\n", "A-process", 2),
                     (f"from os import {name}\n", "A-process", 1),
                     (f"from os import {name} as alias\n", "A-process", 1),
                     (f"import os\ngetattr(os, '{name}')\n", "A-process", 2))
    )

    def test_process_spawning_set_covers_the_d11_residual(self) -> None:
        required = {"system", "popen", "posix_spawn", "posix_spawnp", "execv", "execve", "execl", "execle",
                    "execlp", "execlpe", "execvp", "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe",
                    "spawnv", "spawnve", "spawnvp", "spawnvpe"}
        self.assertLessEqual(required, set(ADAPTER_PROCESS_ATTRS))

    def test_each_violation_is_reported_on_its_line(self) -> None:
        for snippet, rule, line in (self.CASES + self.CORE_ONLY_CASES + self.OS_SYS_CASES
                                    + self.ENVIRON_ALIAS_CASES + self.PROCESS_CASES):
            with self.subTest(snippet=snippet, rule=rule):
                findings = _scan(snippet)
                self.assertIn((rule, line), [(f.rule, f.line) for f in findings], [str(f) for f in findings])

    def test_other_harness_name_depends_on_the_scanned_harness(self) -> None:
        self.assertTrue(_scan("X = 'claude-code'\n", harness="antigravity"))
        self.assertEqual([], _scan("X = 'claude-code'\n", harness="claude-code"))

    def test_todays_adapter_idioms_are_clean(self) -> None:
        clean = (
            '"""Docstring may mention antigravity and overlay.json."""\n'
            "from __future__ import annotations\n"
            "import json, os, shutil\n"
            "from pathlib import Path\n"
            "from typing import Any, Mapping\n"
            "import _harness, _install_lib, _render\n"
            "from _install_lib import GATE_GUARD_MARKER, _guard\n"
            "def f(spec: Mapping[str, Any], base: Path) -> list[str]:\n"
            "    out: list[str] = []\n"
            "    out.append(GATE_GUARD_MARKER)\n"
            "    cfg = dict(spec)\n"
            "    cfg['x'] = 1\n"
            "    cfg.update({'y': 2})\n"
            "    _guard(base, base, follow=True)\n"
            "    eff = _harness.effective_agent('a', spec, {})\n"
            "    eff['tools'] = []\n"
            "    n = getattr(spec, 'name', None)\n"
            "    shutil.ignore_patterns('__pycache__', '*.pyc')\n"
            "    home = os.environ.get('HOME', '')\n"
            "    env = dict(os.environ)\n"
            "    env['X'] = home\n"
            "    env.update({'Y': '1'})\n"
            "    os.path.join(home, 'x')\n"
            "    return out\n"
            "class C:\n"
            "    def __init__(self) -> None:\n"
            "        self.x = 1\n"
        )
        self.assertEqual([], [str(f) for f in _scan(clean)])


class RuleSetBSelfTest(unittest.TestCase):
    """Rule set B (harness tests/helpers): interpreter internals and core stores only."""

    CASES = (
        ("import ctypes\n", "B-import", 1),
        ("from gc import get_referrers\n", "B-import", 1),
        ("import builtins\n", "B-import", 1),
        ("def f(): pass\ndef g(): pass\nf.__code__ = g.__code__\n", "B-dunder", 3),
        ("def f(): pass\nx = f.__globals__\n", "B-dunder", 2),
        ("x = __builtins__\n", "B-dunder", 1),
        ("import _install_lib\n_install_lib._guard = lambda *a: None\n", "B-store", 2),
        ("from _harness import ROLE_TOOL_FLOOR\nROLE_TOOL_FLOOR['verifier'] = frozenset()\n", "B-store", 2),
        ("import install\ninstall.main = None\n", "B-store", 2),
    )

    def test_each_violation_is_reported_on_its_line(self) -> None:
        for snippet, rule, line in self.CASES:
            with self.subTest(snippet=snippet, rule=rule):
                findings = _scan(snippet, rule_set="B")
                self.assertIn((rule, line), [(f.rule, f.line) for f in findings], [str(f) for f in findings])

    def test_harness_test_idioms_stay_allowed(self) -> None:
        clean = (
            "import os, sys, unittest\n"
            "from unittest import mock\n"
            "sys.path.insert(0, 'scripts')\n"
            "import _install_lib\n"
            "class T(unittest.TestCase):\n"
            "    def test(self) -> None:\n"
            "        with mock.patch.object(_install_lib, '_guard'):\n"
            "            pass\n"
            "        with mock.patch('_install_lib.tracked_files', return_value=None):\n"
            "            pass\n"
            "        os.environ['X'] = '1'\n"
            "        self.x = {}\n"
            "        self.x['a'] = 1\n"
        )
        self.assertEqual([], [str(f) for f in _scan(clean, rule_set="B")])

    def test_store_on_stdlib_is_not_a_rule_b_finding(self) -> None:
        self.assertEqual([], _scan("import os\nos.environ['X'] = '1'\n", rule_set="B"))


if __name__ == "__main__":
    unittest.main()
