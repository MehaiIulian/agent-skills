"""Harness isolation gate and CI workflow contract (U7: BR-3, BR-13d, FR-10, NFR-5, NFR-9).

* The CI workflow (`.github/workflows/ci.yml`) is read with a small stdlib YAML
  subset reader and checked against FR-10 / NFR-9: an allow-list of every key
  (no `if`/`env`/path filters, one job, a 30-minute timeout), least privilege, fail-fast
  bash, and the exact step list in order (`EXPECTED_STEPS`): two pinned actions, then
  this contract, the existing checks, the mkdir + 4 literal OC-1 installs under
  `$RUNNER_TEMP`, the isolation step, the core security tests and the full discover.
  Every `run` line must match exactly (blank lines and `#` comments aside), and the
  checkout carries PHASE1_BASE for the harness parity suites.
* What this catches: an accidentally weakened workflow, when the contract runs. CI runs
  `CiWorkflowTest` in its own early step and again in the full discover, so skipping one
  of those steps is caught by the other. It cannot stop a deliberate edit to both ci.yml
  and this file: that needs branch protection with the CI job as a required check plus
  CODEOWNERS on `.github/workflows/` and `tests/test_harness_isolation.py` (U9).
* Any new workflow key, step, action ref or run line must be added to the allow-list
  here first; valid GitHub syntax outside it (`on: [push]`, flow mappings, a SHA-pinned
  action, `concurrency:`) is rejected on purpose, with a clear message.
* The isolation check and the OC-4 acceptance scenario run installs and
  `validate.py` as child processes on a temp copy of the tracked tree. Nothing
  here imports harness code in-process (BR-13d).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CI_YAML = ROOT / ".github" / "workflows" / "ci.yml"
GIT = shutil.which("git")
BASH = shutil.which("bash")
PHASE1_BASE_PREFIX = "5e3f338"

EXISTING_CHECKS = (
    "python3 scripts/validate.py",
    "python3 scripts/evals.py validate",
    "python3 scripts/tune.py apply --check",
)
ISOLATION_CMD = "python3 scripts/check_install_parity.py isolation"
CORE_SECURITY_MODULES = (
    "test_harness_policy", "test_overlay_validation", "test_harness_registry",
    "test_install_invariants", "test_adapter_static", "test_core_cutover",
)
CORE_CMD = "python3 -m unittest -v " + " ".join(CORE_SECURITY_MODULES)
FULL_DISCOVER = "python3 -m unittest discover -v tests"
CONTRACT_CMD = "python3 -m unittest -v test_harness_isolation.CiWorkflowTest"
_OC1 = "$RUNNER_TEMP/oc1"
INSTALL_LINES = (
    "mkdir -p " + " ".join(f'"{_OC1}/{d}"' for d in (
        "home-claude-code-user", "home-claude-code-project", "home-antigravity-user",
        "home-antigravity-project", "proj-claude-code", "proj-antigravity")),
    f'HOME="{_OC1}/home-claude-code-user" python3 scripts/install.py claude-code --scope user',
    f'HOME="{_OC1}/home-claude-code-project" python3 scripts/install.py claude-code --scope project'
    f' --project "{_OC1}/proj-claude-code" --with-hooks',
    f'HOME="{_OC1}/home-antigravity-user" python3 scripts/install.py antigravity --scope user',
    f'HOME="{_OC1}/home-antigravity-project" python3 scripts/install.py antigravity --scope project'
    f' --project "{_OC1}/proj-antigravity"',
)


def _load_core_script(name: str) -> ModuleType:
    """Load a core script (never a harness file) by path, without touching sys.path."""
    spec = importlib.util.spec_from_file_location(f"u7_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


PARITY = _load_core_script("check_install_parity")
FRONTMATTER = _load_core_script("_frontmatter")


# --------------------------------------------------------------------------- YAML subset reader

_KEY_RE = re.compile(r"([A-Za-z_][\w.-]*)\s*:(?:\s+(.*))?")


def _strip_comment(text: str) -> str:
    quote = None
    for i, ch in enumerate(text):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
    return text.strip()


def _scalar(text: str) -> Any:
    text = _strip_comment(text)
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        return json.loads(text)
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_scalar(part.strip()) for part in inner.split(",")] if inner else []
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text in ("", "~", "null"):
        return None
    return text


class _Yaml:
    """Block mappings, block sequences, `|` literals, flow lists and plain/quoted scalars only.

    Anything else raises, so an unsupported construct in ci.yml fails loudly instead of
    being read wrongly.
    """

    def __init__(self, text: str) -> None:
        if "\t" in text:
            raise ValueError("tabs are not supported")
        self.lines = text.split("\n")
        self.i = 0

    def _peek(self) -> tuple[int, str] | None:
        while self.i < len(self.lines):
            stripped = self.lines[self.i].strip()
            if stripped and not stripped.startswith("#"):
                line = self.lines[self.i]
                return len(line) - len(line.lstrip(" ")), stripped
            self.i += 1
        return None

    def parse(self) -> Any:
        value = self._block(0)
        if self._peek() is not None:
            raise ValueError(f"unparsed content at line {self.i + 1}")
        return value

    def _block(self, indent: int) -> Any:
        peek = self._peek()
        if peek is None or peek[0] < indent:
            return None
        if peek[1] == "-" or peek[1].startswith("- "):
            return self._seq(peek[0])
        return self._map(peek[0])

    def _seq(self, indent: int) -> list:
        items: list = []
        while (peek := self._peek()) is not None and peek[0] == indent and (peek[1] == "-" or peek[1].startswith("- ")):
            rest = peek[1][1:].lstrip(" ")
            if not rest:
                self.i += 1
                items.append(self._block(indent + 1))
            elif _KEY_RE.fullmatch(rest):
                inner = indent + len(peek[1]) - len(rest)
                self.lines[self.i] = " " * inner + rest
                items.append(self._map(inner))
            else:
                self.i += 1
                items.append(_scalar(rest))
        if peek is not None and peek[0] > indent:
            raise ValueError(f"bad indentation at line {self.i + 1}")
        return items

    def _map(self, indent: int) -> dict:
        out: dict = {}
        while (peek := self._peek()) is not None and peek[0] >= indent:
            if peek[0] > indent:
                raise ValueError(f"bad indentation at line {self.i + 1}")
            match = _KEY_RE.fullmatch(peek[1])
            if not match:
                if peek[1].startswith("- "):
                    break
                raise ValueError(f"unsupported line {self.i + 1}: {peek[1]!r}")
            key, rest = match.group(1), _strip_comment(match.group(2) or "")
            if key in out:
                raise ValueError(f"duplicate key {key!r} at line {self.i + 1}")
            self.i += 1
            if rest in ("|", "|-"):
                out[key] = self._literal(indent, keep_newline=rest == "|")
            elif rest == "":
                nxt = self._peek()
                same_indent_seq = nxt is not None and nxt[0] == indent and nxt[1].startswith("- ")
                out[key] = self._seq(indent) if same_indent_seq else self._block(indent + 1)
            elif rest[0] in "|>&*!{":
                raise ValueError(f"unsupported value at line {self.i}: {rest!r}")
            else:
                out[key] = _scalar(rest)
        return out

    def _literal(self, indent: int, keep_newline: bool) -> str:
        body: list[str] = []
        block_indent = None
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip():
                current = len(line) - len(line.lstrip(" "))
                if current <= indent:
                    break
                block_indent = current if block_indent is None else block_indent
                if current < block_indent:
                    raise ValueError(f"bad literal indentation at line {self.i + 1}")
                body.append(line[block_indent:])
            else:
                body.append("")
            self.i += 1
        while body and body[-1] == "":
            body.pop()
        return "\n".join(body) + ("\n" if keep_newline and body else "")


def parse_yaml(text: str) -> Any:
    return _Yaml(text).parse()


def _run_lines(step: dict) -> list[str]:
    run = step.get("run")
    if run is None:
        return []
    return [line.strip() for line in str(run).splitlines() if line.strip() and not line.strip().startswith("#")]


# --------------------------------------------------------------------------- workflow contract

# Security r1 M-1: every key in ci.yml is allow-listed, so a PR cannot skip a gate with
# `if:`, a path filter, an env override, or a second trigger/job. Unknown keys fail.
FORBIDDEN_KEYS = frozenset({"if", "env", "paths", "paths-ignore", "continue-on-error"})
TOP_KEYS = frozenset({"name", "on", "permissions", "defaults", "jobs"})
TRIGGER = {"branches": ["main"]}
JOB_KEYS = frozenset({"runs-on", "timeout-minutes", "steps"})
JOB_TIMEOUT_MINUTES = 30
RUNS_ON = "ubuntu-latest"
DEFAULTS = {"run": {"shell": "bash"}}
# Security r2 F-5/F-6: the exact step list, in order. Each step is its `name` (free text)
# plus exactly these keys; `run` is compared line by line after dropping blank lines and
# `#` comments only, so no `exit`, `trap`, `set +o errexit`, function shadowing, `cd` or
# `git checkout` can turn a gate into a no-op. Two pinned actions, then the run steps.
EXPECTED_STEPS: tuple[dict[str, Any], ...] = (
    {"uses": "actions/checkout@v4", "with": {"fetch-depth": 0, "persist-credentials": False}},
    {"uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}},
    {"working-directory": "tests", "run": (CONTRACT_CMD,)},
    {"run": EXISTING_CHECKS},
    {"run": INSTALL_LINES},
    {"run": (ISOLATION_CMD,)},
    {"working-directory": "tests", "run": (CORE_CMD,)},
    {"run": (FULL_DISCOVER,)},
)


def _forbidden_keys(node: Any, where: str = "") -> list[str]:
    if isinstance(node, dict):
        errors = [f"forbidden key {key!r} at {where or '<top>'}" for key in node if key in FORBIDDEN_KEYS]
        for key, value in node.items():
            errors += _forbidden_keys(value, f"{where}.{key}" if where else str(key))
        return errors
    if isinstance(node, list):
        return [error for i, item in enumerate(node) for error in _forbidden_keys(item, f"{where}[{i}]")]
    return []


def _unknown(node: Any, allowed: frozenset, where: str) -> list[str]:
    if not isinstance(node, dict):
        return [f"{where} must be a mapping"]
    return [f"unknown key {key!r} at {where}" for key in node if key not in allowed]


def _step_errors(step: Any, expected: dict[str, Any], where: str) -> list[str]:
    errors = _unknown(step, frozenset({"name", *expected}), where)
    if not isinstance(step, dict):
        return errors
    if not isinstance(step.get("name"), str):
        errors.append(f"{where} needs a name")
    for key, want in expected.items():
        if key not in step:
            errors.append(f"{where} needs {key}")
            continue
        got = tuple(_run_lines(step)) if key == "run" else step[key]
        if got != want:
            errors.append(f"{where}.{key} must be exactly {want!r}, got {got!r}")
    return errors


def ci_contract_errors(text: str) -> list[str]:
    """Allow-list check of the CI workflow text; an empty list means the contract holds."""
    try:
        workflow = parse_yaml(text)
    except ValueError as exc:
        return [f"unparsable workflow: {exc}"]
    errors = _forbidden_keys(workflow) + _unknown(workflow, TOP_KEYS, "<top>")
    if not isinstance(workflow, dict):
        return errors
    on = workflow.get("on")
    errors += _unknown(on, frozenset({"pull_request", "push"}), "on")
    if isinstance(on, dict):
        if "pull_request" not in on:
            errors.append("on.pull_request is required")
        errors += [f"on.{event} must be exactly {TRIGGER}" for event, value in on.items() if value != TRIGGER]
    if workflow.get("permissions") != {"contents": "read"}:
        errors.append("permissions must be exactly {contents: read}")
    if workflow.get("defaults") != DEFAULTS:
        errors.append("defaults must be exactly {run: {shell: bash}}")
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict) or len(jobs) != 1:
        return errors + ["jobs must hold exactly one job"]
    name, job = next(iter(jobs.items()))
    where = f"jobs.{name}"
    errors += _unknown(job, JOB_KEYS, where)
    if not isinstance(job, dict):
        return errors
    errors += [f"{where} needs {key}" for key in sorted(JOB_KEYS - job.keys())]
    if job.get("timeout-minutes") != JOB_TIMEOUT_MINUTES:
        errors.append(f"{where}.timeout-minutes must be {JOB_TIMEOUT_MINUTES}")
    if job.get("runs-on") != RUNS_ON:
        errors.append(f"{where}.runs-on must be exactly {RUNS_ON!r}")
    steps = job.get("steps")
    if not isinstance(steps, list) or len(steps) != len(EXPECTED_STEPS):
        errors.append(f"{where}.steps must be exactly {len(EXPECTED_STEPS)} steps")
    for i, (step, expected) in enumerate(zip(steps if isinstance(steps, list) else [], EXPECTED_STEPS)):
        errors += _step_errors(step, expected, f"{where}.steps[{i}]")
    return errors


# --------------------------------------------------------------------------- tests


class YamlReaderSelfTest(unittest.TestCase):
    def test_reader_handles_the_constructs_ci_uses(self) -> None:
        text = (
            "name: CI\non:\n  pull_request:\n    branches: [main]\npermissions:\n  contents: read\n"
            "jobs:\n  j:\n    steps:\n      - name: A  # comment\n        uses: x/y@v1\n        with:\n"
            "          fetch-depth: 0\n          python-version: \"3.12\"\n      - name: B\n"
            "        run: |\n          echo 1\n          # c\n          echo '#2'\n"
        )
        data = parse_yaml(text)
        self.assertEqual(data["on"], {"pull_request": {"branches": ["main"]}})
        steps = data["jobs"]["j"]["steps"]
        self.assertEqual(steps[0], {"name": "A", "uses": "x/y@v1", "with": {"fetch-depth": 0, "python-version": "3.12"}})
        self.assertEqual(steps[1]["run"], "echo 1\n# c\necho '#2'\n")
        self.assertEqual(_run_lines(steps[1]), ["echo 1", "echo '#2'"])

    def test_reader_rejects_unsupported_constructs(self) -> None:
        for bad in ("a: &x 1\n", "a:\n\tb: 1\n", "a: 1\na: 2\n", "a: >\n  folded\n", "a:\n  - b\n   c: 1\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_yaml(bad)


class CiWorkflowTest(unittest.TestCase):
    """FR-10, NFR-9, BR-13d and the U7 PHASE1_BASE fetch binding, read from ci.yml."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.text = CI_YAML.read_text(encoding="utf-8")
        cls.workflow = parse_yaml(cls.text)
        jobs = cls.workflow["jobs"]
        assert len(jobs) == 1, "FR-10 orders steps within one job"
        cls.job = next(iter(jobs.values()))
        cls.steps = cls.job["steps"]
        cls.lines = [(index, line) for index, step in enumerate(cls.steps) for line in _run_lines(step)]

    def _position(self, predicate) -> int:
        hits = [pos for pos, (_idx, line) in enumerate(self.lines) if predicate(line)]
        self.assertEqual(len(hits), 1, f"expected exactly one matching command, got {len(hits)}")
        return hits[0]

    def _install_lines(self) -> list[tuple[int, str]]:
        return [(idx, line) for idx, line in self.lines if "scripts/install.py" in line]

    def test_fr_10_runs_on_every_pull_request(self) -> None:
        self.assertIn("pull_request", self.workflow["on"])

    def test_nfr_9_permissions_contents_read_only(self) -> None:
        self.assertEqual(self.workflow.get("permissions"), {"contents": "read"})
        self.assertIn("contents: read", self.text)
        for job in self.workflow["jobs"].values():
            self.assertIn(job.get("permissions", {"contents": "read"}), ({"contents": "read"}, {}))
        self.assertNotRegex(self.text, r":\s*write\b")
        self.assertNotIn("write-all", self.text)

    def test_nfr_9_checkout_does_not_persist_credentials(self) -> None:
        checkout = self.steps[0]
        self.assertTrue(str(checkout.get("uses", "")).startswith("actions/checkout@"))
        self.assertIs(checkout.get("with", {}).get("persist-credentials"), False)

    def test_u7_binding_checkout_fetches_phase1_base(self) -> None:
        # U4 verifier r2 F-5: the harness parity suites need PHASE1_BASE in the clone.
        checkout = next(step for step in self.steps if str(step.get("uses", "")).startswith("actions/checkout@"))
        full_history = checkout.get("with", {}).get("fetch-depth") in (0, "0")
        explicit_fetch = any(line.startswith("git fetch") and PHASE1_BASE_PREFIX in line for _i, line in self.lines)
        self.assertTrue(full_history or explicit_fetch, "checkout must fetch PHASE1_BASE (fetch-depth: 0)")
        checkout_index = self.steps.index(checkout)
        first_test = self._position(lambda line: line == FULL_DISCOVER)
        self.assertLess(checkout_index, self.lines[first_test][0])

    def test_fr_10_python_312(self) -> None:
        setup = [step for step in self.steps if str(step.get("uses", "")).startswith("actions/setup-python@")]
        self.assertEqual(len(setup), 1)
        self.assertEqual(setup[0]["with"]["python-version"], "3.12")

    def test_fr_10_failures_fail_the_job(self) -> None:
        self.assertNotIn("continue-on-error", self.text)
        self.assertEqual(self.workflow.get("defaults", {}).get("run", {}).get("shell"), "bash")
        for step in self.steps:
            self.assertIn(step.get("shell", "bash"), ("bash",), step.get("name"))
        # Shell tricks (`|| true`, `exit`, `set +e`, ...) are rejected by the exact run-line
        # allow-list in ci_contract_errors (security r2 F-5), not by a deny-list here.

    def test_fr_10_existing_checks_kept(self) -> None:
        commands = [line for _idx, line in self.lines]
        for check in (*EXISTING_CHECKS, FULL_DISCOVER):
            self.assertIn(check, commands)

    def test_fr_10_step_order(self) -> None:
        order = [self._position(lambda line, c=c: line == c) for c in EXISTING_CHECKS]
        installs = [pos for pos, (_i, line) in enumerate(self.lines) if "scripts/install.py" in line]
        self.assertEqual(len(installs), 4)
        isolation = self._position(lambda line: line == ISOLATION_CMD)
        core = self._position(lambda line: line == CORE_CMD)
        full = self._position(lambda line: line == FULL_DISCOVER)
        contract = self._position(lambda line: line == CONTRACT_CMD)
        sequence = [contract, *order, min(installs), max(installs), isolation, core, full]
        self.assertEqual(sequence, sorted(sequence), sequence)
        # Each gate is its own step from the isolation check on, so the log names the failure.
        self.assertEqual(len({self.lines[p][0] for p in (contract, isolation, core, full)}), 4)
        self.assertLess(self.lines[contract][0], self.lines[min(order)][0])
        self.assertLess(self.lines[max(order)][0], self.lines[min(installs)][0])

    def test_fr_10_core_security_step_before_full_discover(self) -> None:
        core = self._position(lambda line: line.startswith("python3 -m unittest -v test_") and line != CONTRACT_CMD)
        step = self.steps[self.lines[core][0]]
        self.assertEqual(step.get("working-directory"), "tests")
        self.assertEqual(shlex.split(self.lines[core][1]), ["python3", "-m", "unittest", "-v", *CORE_SECURITY_MODULES])
        self.assertEqual(_run_lines(step), [self.lines[core][1]], "the core security step runs alone")
        self.assertLess(core, self._position(lambda line: line == FULL_DISCOVER))

    def test_fr_10_four_oc1_installs_literal(self) -> None:
        seen = []
        for _idx, line in self._install_lines():
            words = shlex.split(line)
            self.assertTrue(words[0].startswith("HOME="), line)
            self.assertEqual(words[1:3], ["python3", "scripts/install.py"], line)
            args = words[3:]
            template = tuple(None if i > 0 and args[i - 1] == "--project" else word for i, word in enumerate(args))
            seen.append(template)
        self.assertEqual(sorted(seen, key=repr), sorted(PARITY.COMMANDS.values(), key=repr))
        self.assertEqual(len({self._install_lines()[0][0], *(i for i, _l in self._install_lines())}), 1,
                         "the 4 installs share one step")

    def test_nfr_9_every_install_path_starts_with_runner_temp(self) -> None:
        install_steps = {idx for idx, _line in self._install_lines()}
        self.assertEqual(len(install_steps), 1)
        paths = []
        for line in _run_lines(self.steps[install_steps.pop()]):
            words = shlex.split(line)
            paths += [word.split("=", 1)[1] for word in words if word.startswith("HOME=")]
            paths += [words[i + 1] for i, word in enumerate(words[:-1]) if word in ("--project", "--target-dir")]
            if words[0] == "mkdir":
                paths += [word for word in words[1:] if not word.startswith("-")]
            self.assertFalse(any(word.startswith("--target-dir") for word in words), line)
        self.assertGreaterEqual(len(paths), 6)
        for path in paths:
            self.assertTrue(path.startswith("$RUNNER_TEMP/"), path)
            self.assertNotIn("..", path)

    @unittest.skipUnless(BASH, "bash is required to run the CI install step")
    def test_nfr_9_install_step_writes_only_under_runner_temp(self) -> None:
        step = self.steps[self._install_lines()[0][0]]
        tmp = Path(tempfile.mkdtemp(prefix="u7-ci-install-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        runner_temp, sentinel_home = tmp / "runner-temp", tmp / "real-home"
        runner_temp.mkdir()
        sentinel_home.mkdir()
        before = self._git_status()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(RUNNER_TEMP=str(runner_temp), HOME=str(sentinel_home))
        proc = subprocess.run([BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(sentinel_home.iterdir()), [], "the real HOME stays untouched")
        installed = {p.relative_to(runner_temp).as_posix() for p in runner_temp.rglob("*")}
        self.assertTrue(any(p.endswith(".claude/agents/verifier.md") for p in installed))
        self.assertTrue(any(p.endswith(".agents/plugins/agent-skills/plugin.json") for p in installed))
        self.assertTrue(any(".gemini/" in p for p in installed))
        self.assertEqual(self._git_status(), before, "the checkout is unchanged")

    @staticmethod
    def _git_status() -> str | None:
        if not GIT:
            return None
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run([GIT, "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all"],
                              env=env, capture_output=True, text=True).stdout

    def test_m1_workflow_matches_the_allow_list_contract(self) -> None:
        self.assertEqual(ci_contract_errors(self.text), [])

    def test_l3_job_has_a_30_minute_timeout(self) -> None:
        # Security r1 L-3: a hung step cannot hold the runner for the 6 h default.
        self.assertEqual(self.job.get("timeout-minutes"), 30)

    def _variant(self, old: str, new: str) -> str:
        self.assertEqual(self.text.count(old), 1, f"variant anchor must be unique: {old!r}")
        return self.text.replace(old, new)

    def test_m1_contract_rejects_skipped_gates(self) -> None:
        # Each in-memory variant skips or weakens a gate; the contract must name the reason.
        isolation = "      - name: Harness isolation check\n"
        core = "      - name: Core security tests\n"
        pull = "  pull_request:\n    branches: [main]\n"
        push = "  push:\n    branches: [main]\n"
        runs_on = "    runs-on: ubuntu-latest\n"
        validate = "          python3 scripts/validate.py\n"
        validate_run = "        run: |\n" + validate
        validate_step = ("      - name: Validate skills, evals, agents, and config sync\n        run: |\n"
                         + "".join(f"          {line}\n" for line in EXISTING_CHECKS) + "\n")
        contract = ("      - name: CI workflow contract\n        working-directory: tests\n"
                    f"        run: {CONTRACT_CMD}\n\n")
        install = '          HOME="$RUNNER_TEMP/oc1/home-claude-code-user"'
        isolation_run = f"        run: {ISOLATION_CMD}\n"
        core_run = f"        run: {CORE_CMD}\n"
        discover = f"        run: {FULL_DISCOVER}\n"
        variants = {
            "if false on isolation": (isolation, isolation + "        if: false\n", "forbidden key 'if'"),
            "if push on core security": (core, core + "        if: github.event_name == 'push'\n",
                                         "forbidden key 'if'"),
            "paths-ignore harnesses": (pull, pull + '    paths-ignore: ["harnesses/**"]\n',
                                       "forbidden key 'paths-ignore'"),
            "job env PYTHONPATH": (runs_on, runs_on + "    env:\n      PYTHONPATH: harnesses/claude-code\n",
                                   "forbidden key 'env'"),
            "paths on push": (push, push + "    paths: [scripts/**]\n", "forbidden key 'paths'"),
            "continue-on-error on core": (core, core + "        continue-on-error: true\n",
                                          "forbidden key 'continue-on-error'"),
            "job-level if": (runs_on, runs_on + "    if: false\n", "forbidden key 'if'"),
            "step env": (core, core + "        env:\n          PYTHONPATH: harnesses\n", "forbidden key 'env'"),
            "quoted if key": (isolation, isolation + '        "if": false\n', "unparsable workflow"),
            "upper-case IF key": (isolation, isolation + "        IF: false\n", "unknown key 'IF'"),
            "step shell override": (core, core + "        shell: sh\n", "unknown key 'shell'"),
            "branches-ignore": (pull, pull + "    branches-ignore: [main]\n", "on.pull_request must be exactly"),
            "pull_request to other branch": (pull, "  pull_request:\n    branches: [release]\n",
                                             "on.pull_request must be exactly"),
            "extra trigger": (push, push + "  workflow_dispatch:\n", "unknown key 'workflow_dispatch' at on"),
            "pull_request dropped": (pull, "", "on.pull_request is required"),
            "job permissions": (runs_on, runs_on + "    permissions:\n      contents: write\n",
                                "unknown key 'permissions' at jobs."),
            "job strategy": (runs_on, runs_on + "    strategy:\n      fail-fast: false\n", "unknown key 'strategy'"),
            "top-level env": ("permissions:\n", "env:\n  PYTHONPATH: harnesses\npermissions:\n",
                              "forbidden key 'env' at <top>"),
            "timeout removed": ("    timeout-minutes: 30\n", "", "needs timeout-minutes"),
            "timeout raised": ("    timeout-minutes: 30\n", "    timeout-minutes: 360\n", "timeout-minutes must be 30"),
            "second job": ("jobs:\n", "jobs:\n  skip:\n    runs-on: ubuntu-latest\n    steps:\n"
                           "      - name: noop\n        run: \"true\"\n", "exactly one job"),
            "extra checkout input": ("          persist-credentials: false\n",
                                     "          persist-credentials: false\n          ref: refs/heads/other\n",
                                     "with must be exactly"),
            "foreign action": ("        uses: actions/setup-python@v5\n", "        uses: evil/setup-python@v5\n",
                               "uses must be exactly"),
            "action ref moved": ("actions/checkout@v4", "actions/checkout@main", "uses must be exactly"),
            "working-directory elsewhere": (core + "        working-directory: tests\n",
                                            core + "        working-directory: harnesses/claude-code/tests\n",
                                            "working-directory must be exactly"),
            "validate run from tests": (validate_run, "        working-directory: tests\n" + validate_run,
                                        "unknown key 'working-directory'"),
            "self-hosted runner": (runs_on, "    runs-on: self-hosted\n", "runs-on must be exactly"),
            "defaults removed": ("defaults:\n  run:\n    shell: bash\n", "", "defaults must be exactly"),
            "contract step dropped": (contract, "", "steps must be exactly"),
            "contract step after validate": (contract + validate_step, validate_step + contract, "run must be exactly"),
            # Security r2 F-5: run content is an exact allow-list, so no shell trick makes a gate a no-op.
            "bare exit before validate": (validate, "          exit\n" + validate, "run must be exactly"),
            "exit 00 before validate": (validate, "          exit 00\n" + validate, "run must be exactly"),
            "trap exit 00 on ERR": (validate, "          trap 'exit 00' ERR\n" + validate, "run must be exactly"),
            "set +o errexit": (validate, "          set +o errexit\n" + validate, "run must be exactly"),
            "python3 shadowed before validate": (validate, "          python3() { :; }\n" + validate,
                                                 "run must be exactly"),
            "exit before installs": (install, "          exit\n" + install, "run must be exactly"),
            "checkout main in validate": (validate, "          git checkout origin/main -- .\n" + validate,
                                          "run must be exactly"),
            "cd elsewhere in validate": (validate, "          cd harnesses/claude-code\n" + validate,
                                         "run must be exactly"),
            "python3 shadowed in discover": (discover, "        run: |\n          python3() { :; }\n"
                                             "          python3 -m unittest discover -v tests\n",
                                             "run must be exactly"),
            "multi-line isolation block": (isolation_run, "        run: |\n          " + ISOLATION_CMD + "\n"
                                           "          exit 0\n", "run must be exactly"),
            "core chained with or-true": (core_run, core_run.rstrip("\n") + " || true\n", "run must be exactly"),
            "core module dropped": ("test_harness_policy test_overlay", "test_overlay", "run must be exactly"),
        }
        for label, (old, new, reason) in variants.items():
            with self.subTest(variant=label):
                errors = ci_contract_errors(self._variant(old, new))
                self.assertTrue(any(reason in error for error in errors), (reason, errors))

    def test_f6_contract_step_runs_first_and_alone(self) -> None:
        # Security r2 F-6: the contract runs in its own early step and again in the full
        # discover, so a skipped contract step or a skipped discover step is still caught.
        first_run = next(step for step in self.steps if "run" in step)
        self.assertEqual(_run_lines(first_run), [CONTRACT_CMD])
        self.assertEqual(first_run.get("working-directory"), "tests")
        self.assertEqual(self.steps.index(first_run), 2, "right after checkout and setup-python")
        module, cls = shlex.split(CONTRACT_CMD)[-1].split(".")
        self.assertEqual((module, cls), (Path(__file__).stem, CiWorkflowTest.__name__))
        self.assertTrue((ROOT / "tests" / f"{module}.py").is_file(), "the full discover runs it too")
        self.assertEqual(shlex.split(FULL_DISCOVER)[-1], "tests")

    def test_fr_10_isolation_step_runs_alone(self) -> None:
        isolation = self._position(lambda line: line == ISOLATION_CMD)
        self.assertEqual(_run_lines(self.steps[self.lines[isolation][0]]), [ISOLATION_CMD])


@unittest.skipUnless(GIT, "git is required for the isolation check")
class IsolationTest(unittest.TestCase):
    """BR-3, NFR-5, OC-4: harness dirs do not leak into each other's installs."""

    def _env(self, home: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["HOME"] = str(home)
        return env

    def _tree_copy(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="u7-oc4-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        copy = tmp / "repo"
        PARITY.copy_tracked_tree(ROOT, copy)
        return copy

    def _edit_overlay(self, repo: Path, harness: str, edit) -> str:
        overlay = repo / "harnesses" / harness / "overlay.json"
        data = json.loads(overlay.read_text(encoding="utf-8"))
        edit(data)
        overlay.unlink()
        overlay.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return f"harnesses/{harness}/overlay.json"

    def _validate(self, repo: Path) -> subprocess.CompletedProcess:
        home = Path(tempfile.mkdtemp(prefix="u7-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        return subprocess.run([sys.executable, str(repo / "scripts" / "validate.py")], cwd=repo,
                              env=self._env(home), capture_output=True, text=True, timeout=300)

    def test_br_3_nfr_5_isolation_check_passes(self) -> None:
        home = Path(tempfile.mkdtemp(prefix="u7-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        proc = subprocess.run([sys.executable, str(SCRIPTS / "check_install_parity.py"), "isolation"],
                              env=self._env(home), capture_output=True, text=True, timeout=600)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("FAIL", proc.stdout)
        self.assertNotIn("skipped", proc.stdout)
        for harness, other in (("claude-code", "antigravity"), ("antigravity", "claude-code")):
            probe = re.search(rf"^isolation probe harnesses/{harness} \((\d+) files\) -> {other}: OK$",
                              proc.stdout, re.M)
            self.assertIsNotNone(probe, proc.stdout)
            self.assertGreater(int(probe.group(1)), 0, "the probe overwrote at least one harness file")
            self.assertRegex(proc.stdout, rf"(?m)^isolation scenario harnesses/{harness} model override -> {other}: OK$")
        self.assertEqual(list(home.iterdir()), [])

    def test_u7_binding_isolation_override_is_a_core_tier(self) -> None:
        # Binding (U2 verifier r2): the Antigravity override must be a core tier, so the
        # scenario exercises a *valid* overlay rather than one validate.py would reject.
        self.assertIn(PARITY.OVERLAY_MODEL_OVERRIDE["antigravity"], FRONTMATTER.VALID_MODELS)

    def test_oc_4_antigravity_model_override_leaves_claude_unchanged(self) -> None:
        repo = self._tree_copy()
        core_tier = json.loads((repo / "config" / "config.json").read_text(encoding="utf-8"))["agents"]["architect"]["model"]
        tier = next(t for t in FRONTMATTER.VALID_MODELS if t not in (core_tier, "inherit"))
        claude_cmds = PARITY.HARNESS_COMMANDS["claude-code"]
        ag_cmds = PARITY.HARNESS_COMMANDS["antigravity"]
        before = PARITY.snapshot(repo, (*claude_cmds, *ag_cmds))

        def override(data: dict) -> None:
            data.setdefault("models", {}).setdefault("agents", {})["architect"] = tier
        self._edit_overlay(repo, "antigravity", override)
        # A Phase-2 overlay change regenerates the committed Antigravity agents, then validates.
        home = Path(tempfile.mkdtemp(prefix="u7-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        proc = subprocess.run([sys.executable, str(repo / "scripts" / "tune.py"), "apply"], cwd=repo,
                              env=self._env(home), capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(home.iterdir()), [])

        proc = self._validate(repo)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        after = PARITY.snapshot(repo, (*claude_cmds, *ag_cmds))
        self.assertEqual(PARITY.compare_manifests(before, after, claude_cmds), [], "0 Claude changes")
        ag_diffs = PARITY.compare_manifests(before, after, ag_cmds)
        self.assertTrue(ag_diffs, "the override took effect in the Antigravity install")
        self.assertTrue(all(key.endswith("agents/architect.md") for _c, _cmd, key in ag_diffs), ag_diffs)

    def test_oc_4_governance_key_in_overlay_fails_validate(self) -> None:
        for harness in ("antigravity", "claude-code"):
            with self.subTest(harness=harness):
                repo = self._tree_copy()
                rel = self._edit_overlay(repo, harness,
                                         lambda data: data.__setitem__("require_verifier_for_code_changes", True))
                proc = self._validate(repo)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn(f"{rel}: require_verifier_for_code_changes", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
