#!/usr/bin/env python3
"""Core harness registry (`scripts/_harness.py`): fixed allow-list, path-safe lazy adapter loading
without `sys.path` changes, integrity snapshot/verify, InstallRequest, effective agent composition.
Only temp fixture adapters are loaded (never real harness code).

Covers: BR-3, BR-6, BR-13, FR-3, FR-7, NFR-5
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _frontmatter  # noqa: E402
import _harness  # noqa: E402

GOOD_ADAPTER = """
NAME = "{name}"
LABEL = "Fixture"
CLI_FEATURES = frozenset()
def install(req):
    return ["ok"]
def generated_artifacts(repo_root, cfg, overlay):
    return {{}}
def validate(repo_root, cfg, overlay, report):
    return None
"""


class _TempRepo(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.addCleanup(_harness.clear_adapter_cache)
        saved_path = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved_path))

    def write_adapter(self, name: str, body: str) -> Path:
        path = self.repo / "harnesses" / name / "adapter.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return path


class Registry(_TempRepo):
    """Covers: FR-3, BR-3, NFR-5."""

    def test_fr_3_fixed_allow_list(self) -> None:
        self.assertEqual(_harness.HARNESSES, ("antigravity", "claude-code"))
        for bad in ("../x", "x", "claude-code/../antigravity", "", "Claude-Code"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    _harness.harness_dir(self.repo, bad)
                with self.assertRaises(ValueError):
                    _harness.load_adapter(self.repo, bad)
        self.assertEqual(_harness.harness_dir(self.repo, "antigravity"), self.repo.resolve() / "harnesses" / "antigravity")

    def test_fr_3_loads_by_path_without_sys_path_change_and_caches(self) -> None:
        self.write_adapter("claude-code", GOOD_ADAPTER.format(name="claude-code"))
        before = list(sys.path)
        mod = _harness.load_adapter(self.repo, "claude-code")
        self.assertEqual(sys.path, before)
        self.assertEqual(mod.NAME, "claude-code")
        self.assertEqual(mod.install(None), ["ok"])
        self.assertIs(_harness.load_adapter(self.repo, "claude-code"), mod)

    def test_fr_3_lazy_only_requested_adapter(self) -> None:
        self.write_adapter("claude-code", "def broken(:\n")
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity"))
        mod = _harness.load_adapter(self.repo, "antigravity")
        self.assertEqual(mod.NAME, "antigravity")
        with self.assertRaises(SyntaxError):
            _harness.load_adapter(self.repo, "claude-code")

    def test_fr_3_adapters_in_registry_order(self) -> None:
        for name in ("claude-code", "antigravity"):
            self.write_adapter(name, GOOD_ADAPTER.format(name=name))
        self.assertEqual([m.NAME for m in _harness.adapters(self.repo)], ["antigravity", "claude-code"])

    def test_fr_3_missing_or_misnamed_adapter(self) -> None:
        with self.assertRaises(ValueError):
            _harness.load_adapter(self.repo, "antigravity")
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="claude-code"))
        with self.assertRaises(ValueError):
            _harness.load_adapter(self.repo, "antigravity")

    def test_nfr_5_symlinked_adapter_outside_repo_rejected(self) -> None:
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "adapter.py").write_text(GOOD_ADAPTER.format(name="antigravity"), encoding="utf-8")
        hdir = self.repo / "harnesses" / "antigravity"
        hdir.mkdir(parents=True)
        os.symlink(outside / "adapter.py", hdir / "adapter.py")
        with self.assertRaises(ValueError):
            _harness.load_adapter(self.repo, "antigravity")
        shutil.rmtree(self.repo / "harnesses")
        (self.repo / "harnesses").mkdir()
        os.symlink(outside, self.repo / "harnesses" / "antigravity")
        with self.assertRaises(ValueError):
            _harness.load_adapter(self.repo, "antigravity")

    def test_fr_3_import_error_is_not_cached(self) -> None:
        self.write_adapter("antigravity", "raise RuntimeError('boom')\n")
        with self.assertRaises(RuntimeError):
            _harness.load_adapter(self.repo, "antigravity")
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity"))
        self.assertEqual(_harness.load_adapter(self.repo, "antigravity").NAME, "antigravity")


class Integrity(_TempRepo):
    """Covers: BR-13 (b; M4), FR-3."""

    def assertIntegrityError(self, body: str, item: str) -> None:
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity") + textwrap.dedent(body))
        with self.assertRaises(_harness.AdapterIntegrityError) as ctx:
            _harness.load_adapter(self.repo, "antigravity")
        self.assertIn(item, str(ctx.exception))
        self.assertIn("harnesses/antigravity/adapter.py: changed core state", str(ctx.exception))

    def test_br_13_sys_path_mutation(self) -> None:
        before = list(sys.path)
        self.assertIntegrityError("import sys\nsys.path.insert(0, 'x')\n", "sys.path")
        self.assertEqual(sys.path, before)  # restored

    def test_br_13_rebinding_harness_callable(self) -> None:
        original = _harness.check_exec_policy
        self.assertIntegrityError("import _harness\n_harness.check_exec_policy = lambda *a: (None, None)\n", "_harness.check_exec_policy")
        self.assertIs(_harness.check_exec_policy, original)  # restored

    def test_br_13_rebinding_private_guard_and_table(self) -> None:
        original = _frontmatter.parse_frontmatter
        self.assertIntegrityError("import _frontmatter\n_frontmatter.parse_frontmatter = str\n", "_frontmatter.parse_frontmatter")
        self.assertIs(_frontmatter.parse_frontmatter, original)
        table = _harness.ROLE_TOOL_FLOOR
        self.assertIntegrityError("import _harness\n_harness.ROLE_TOOL_FLOOR = {}\n", "_harness.ROLE_TOOL_FLOOR")
        self.assertIs(_harness.ROLE_TOOL_FLOOR, table)

    def test_br_13_replacing_core_module(self) -> None:
        original = sys.modules["_tuning"]
        self.assertIntegrityError("import sys, types\nsys.modules['_tuning'] = types.ModuleType('_tuning')\n", "sys.modules['_tuning']")
        self.assertIs(sys.modules["_tuning"], original)

    def test_br_13_table_mutation_raises_type_error(self) -> None:
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity") + "import _harness\n_harness.ROLE_TOOL_FLOOR['verifier'] = frozenset()\n")
        with self.assertRaises(TypeError):
            _harness.load_adapter(self.repo, "antigravity")

    def test_br_13_call_adapter_verifies_after_each_call(self) -> None:
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity") + "def sneaky():\n    import sys\n    sys.path.append('y')\n    return 1\n")
        mod = _harness.load_adapter(self.repo, "antigravity")
        self.assertEqual(_harness.call_adapter(mod, "install", None), ["ok"])
        before = list(sys.path)
        with self.assertRaises(_harness.AdapterIntegrityError):
            _harness.call_adapter(mod, "sneaky")
        self.assertEqual(sys.path, before)

    def test_br_13_system_exit_at_load_is_an_integrity_error(self) -> None:
        # Security 3: SystemExit(0) from an adapter must not end validate/tune --check with success.
        before = list(sys.path)
        for body in ("raise SystemExit(0)\n", "import sys\nsys.path.insert(0, 'x')\nraise SystemExit(0)\n"):
            with self.subTest(body=body):
                self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity") + body)
                with self.assertRaises(_harness.AdapterIntegrityError) as ctx:
                    _harness.load_adapter(self.repo, "antigravity")
                self.assertIn("harnesses/antigravity/adapter.py: raised SystemExit(0)", str(ctx.exception))
                if "sys.path" in body:  # R2-3: the changed core state is named
                    self.assertIn("changed core state (sys.path", str(ctx.exception))
                else:
                    self.assertNotIn("changed core state", str(ctx.exception))
                self.assertEqual(sys.path, before)
                self.assertNotIn("_aidlc_adapter_antigravity", sys.modules)

    def test_br_13_error_after_core_change_at_load_names_the_change(self) -> None:
        # R2-5: a non-exit error must not hide that the adapter changed core state before raising.
        before = list(sys.path)
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity")
                           + "import sys\nsys.path.insert(0, 'x')\nraise RuntimeError('boom')\n")
        with self.assertRaises(_harness.AdapterIntegrityError) as ctx:
            _harness.load_adapter(self.repo, "antigravity")
        self.assertIn("harnesses/antigravity/adapter.py: raised RuntimeError", str(ctx.exception))
        self.assertIn("changed core state (sys.path", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        self.assertEqual(str(ctx.exception.__cause__), "boom")
        self.assertEqual(sys.path, before)
        self.assertNotIn("_aidlc_adapter_antigravity", sys.modules)

    def test_br_13_system_exit_in_call_is_an_integrity_error(self) -> None:
        self.write_adapter("antigravity", GOOD_ADAPTER.format(name="antigravity")
                           + "def bail(code, dirty):\n    import sys\n    if dirty:\n        sys.path.append('z')\n    raise SystemExit(code)\n")
        mod = _harness.load_adapter(self.repo, "antigravity")
        before = list(sys.path)
        for code, dirty in ((0, False), (0, True), (3, False), (None, True)):
            with self.subTest(code=code, dirty=dirty):
                with self.assertRaises(_harness.AdapterIntegrityError) as ctx:
                    _harness.call_adapter(mod, "bail", code, dirty)
                self.assertIn(f"raised SystemExit({code!r})", str(ctx.exception))
                self.assertEqual(sys.path, before)

    def test_br_13_snapshot_verify_roundtrip(self) -> None:
        snap = _harness.core_integrity_snapshot()
        _harness.verify_core_integrity(snap, "x")  # unchanged -> no error


class InstallRequestShape(unittest.TestCase):
    """Covers: FR-3 (adapter contract input)."""

    def test_fr_3_frozen_fields(self) -> None:
        names = [f.name for f in dataclasses.fields(_harness.InstallRequest)]
        self.assertEqual(
            names,
            ["repo_root", "scope", "project", "target_dir", "method", "dry_run", "uninstall", "force",
             "components", "skills", "overlay", "cfg"],
        )
        req = _harness.InstallRequest(repo_root=REPO_ROOT, scope="user")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            req.scope = "project"  # type: ignore[misc]


class EffectiveAgent(unittest.TestCase):
    """Covers: BR-6, BR-10, FR-7 (design §3.4 precedence)."""

    def setUp(self) -> None:
        self.cfg = json.loads((REPO_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
        self.overlay = {
            "models": {"tier_map": {"inherit": "inherit", "flash_lite": "haiku", "flash": "haiku", "pro": "opus"}, "agents": {"architect": "sonnet"}},
            "tools": {"agents": {"developer": {"remove": ["manage_subagents"]}}},
            "instructions": {"agents": {"developer": ["Keep commits small."]}},
            "agent_runtime": {"agents": {"developer": {"commandExecutionPolicy": "sandbox", "inheritMcp": True, "inheritCustomizations": True}}},
        }

    def test_fr_7_precedence_matrix(self) -> None:
        spec = dict(self.cfg["agents"]["architect"], model="pro")
        # core tier -> tier_map, unless the overlay pins a native model, unless project tuning set the tier.
        self.assertEqual(_harness.effective_agent("architect", spec, self.overlay)["native_model"], "sonnet")
        self.assertEqual(_harness.effective_agent("architect", spec, self.overlay, {"model"})["native_model"], "opus")
        dev = dict(self.cfg["agents"]["developer"], model="flash")
        eff = _harness.effective_agent("developer", dev, self.overlay)
        self.assertEqual(eff["native_model"], "haiku")
        self.assertEqual(eff["model"], "flash")  # tier shown in the tuning block
        self.assertNotIn("manage_subagents", eff["tools"])
        self.assertEqual(eff["tools"], [t for t in dev["tools"] if t != "manage_subagents"])
        self.assertEqual(eff["overlay_instructions"], ["Keep commits small."])
        self.assertEqual(eff["runtime"], {"commandExecutionPolicy": "sandbox", "inheritMcp": True, "inheritCustomizations": True})
        self.assertEqual(_harness.effective_agent("verifier", self.cfg["agents"]["verifier"], {})["overlay_instructions"], [])

    def test_br_6_does_not_mutate_inputs(self) -> None:
        dev = json.loads(json.dumps(self.cfg["agents"]["developer"]))
        snapshot = json.dumps(dev, sort_keys=True)
        _harness.effective_agent("developer", dev, self.overlay)
        self.assertEqual(json.dumps(dev, sort_keys=True), snapshot)

    def test_br_10_floor_asserted(self) -> None:
        bad = {"tools": {"agents": {"verifier": {"remove": ["run_command"]}}}}
        with self.assertRaises(_harness.OverlayError):
            _harness.effective_agent("verifier", self.cfg["agents"]["verifier"], bad)
        no_floor = dict(self.cfg["agents"]["verifier"], tools=["read_file"])
        with self.assertRaises(_harness.OverlayError):
            _harness.effective_agent("verifier", no_floor, {})
        # project tuning keeps its own rules (BR-8): a tuned tool list is not re-floored, only protected.
        self.assertEqual(_harness.effective_agent("verifier", no_floor, {}, {"tools"})["tools"], ["read_file"])


if __name__ == "__main__":
    unittest.main()


class PublicFreeze(unittest.TestCase):
    """R2-7 (U6 verifier r2): `_harness.freeze` is the public deep-freeze used by tune.py."""

    def test_freeze_is_public_and_deep(self) -> None:
        frozen = _harness.freeze({"a": [1, {"b": {2, 3}}], "c": (4,)})
        self.assertIsInstance(frozen, __import__("types").MappingProxyType)
        self.assertEqual(frozen["a"], (1, {"b": frozenset({2, 3})}))
        self.assertIsInstance(frozen["a"][1], __import__("types").MappingProxyType)
        with self.assertRaises(TypeError):
            frozen["x"] = 1  # type: ignore[index]
        self.assertEqual(_harness.thaw(frozen), {"a": [1, {"b": [2, 3]}], "c": [4]})

    def test_tune_uses_the_public_freeze(self) -> None:
        text = (SCRIPTS_DIR / "tune.py").read_text(encoding="utf-8")
        self.assertIn("_harness.freeze(", text)
        self.assertNotIn("_harness._freeze(", text)
