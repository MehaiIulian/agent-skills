"""Core harness registry, overlay validation and immutable security policy (ADR-004, ADR-009).

Core-owned anti-corruption layer between the shared AI-DLC core and the per-harness adapters
under `harnesses/<name>/`. Nothing in this module is harness-configurable: every policy table is
immutable at every depth (`MappingProxyType` / `frozenset` / `tuple`), and changing one is a core PR.

- Registry: `HARNESSES`, `harness_dir`, `load_adapter` (by file path, lazy, no `sys.path` change,
  integrity-checked), `adapters`, `call_adapter`, `InstallRequest`.
- Overlays: `load_overlay` (fail closed, deep-frozen; `thaw` for a mutable copy) and `validate_overlay` (errors + warnings as
  `(file, "<dotted.key>: reason")`), `effective_agent` (design §3.4 precedence, role floor asserted).
- Policy: capability table (`NATIVE_CLASS`, `CANONICAL_CLASS`), `ROLE_TOOL_FLOOR`, `HOOK_FLOOR`,
  exec-policy bounds (`check_exec_policy`, D10), artifact paths (`check_artifact_path`), loaded-file
  allow-lists (`check_plugin_manifest`, `check_agent_frontmatter`, `check_claude_settings`).
- Integrity: `core_integrity_snapshot` / `verify_core_integrity` (sys.path + core module callables
  and constants).
- Harness suites: `run_harness_suites` runs each `harnesses/<h>/tests/` in a child process.

Stdlib only.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, Iterable, Mapping

import _frontmatter
import _tuning

_VALID_MODELS: tuple[str, ...] = tuple(_frontmatter.VALID_MODELS)

_SCRIPTS_DIR = Path(__file__).resolve().parent


def _freeze(value: Any) -> Any:
    """Deep-freeze plain data: dict -> MappingProxyType, list/tuple -> tuple, set -> frozenset."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(v) for v in value)
    return value


# Public deep-freeze for core callers (R2-7): `tune.py` and adapters use this, not `_freeze`.
freeze = _freeze


def thaw(value: Any) -> Any:
    """Deep mutable copy of frozen data (e.g. `load_overlay` output) as plain JSON-ready values.

    Mapping -> dict, list/tuple -> list, set/frozenset -> sorted list. The frozen input is untouched.
    """
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((thaw(v) for v in value), key=repr)
    return value


# ---------------------------------------------------------------------------
# Registry tables
# ---------------------------------------------------------------------------
HARNESSES: tuple[str, ...] = ("antigravity", "claude-code")
CORE_MODULES: tuple[str, ...] = ("_harness", "_install_lib", "_render", "_frontmatter", "_tuning")
SUITE_TIMEOUT_SECONDS = 600
SUITE_DRAIN_SECONDS = 5  # output drain bound after a timeout kill (security L-1)
TOKEN_PATTERN = r"[A-Za-z0-9._:-]{1,64}"
AGENT_NAME_PATTERN = r"[a-z][a-z0-9-]{0,63}"

# ---------------------------------------------------------------------------
# Capability table and role floor (BR-10, BR-6)
# ---------------------------------------------------------------------------
NATIVE_CLASS: Mapping[str, str] = _freeze({
    "Read": "read", "Glob": "read", "Grep": "read", "WebSearch": "read", "AskUserQuestion": "read",
    "Edit": "write", "Write": "write", "MultiEdit": "write", "NotebookEdit": "write",
    "Bash": "exec",
    "Agent": "spawn",
})
CANONICAL_CLASS: Mapping[str, str] = _freeze({
    "read_file": "read", "search_web": "read", "ask_question": "read",
    "edit_file": "write", "write_file": "write",
    "run_command": "exec", "manage_task": "exec",
    "define_subagent": "spawn", "invoke_subagent": "spawn", "run_workflow": "spawn",
    "send_message": "coordination", "manage_subagents": "coordination", "schedule": "coordination",
})
DEFAULT_ROLE_FLOOR: frozenset[str] = frozenset({"read_file"})
ROLE_TOOL_FLOOR: Mapping[str, frozenset[str]] = _freeze({
    "orchestrator": {"read_file", "run_command", "ask_question", "invoke_subagent"},
    "researcher": {"read_file"},
    "architect": {"read_file"},
    "designer": {"read_file"},
    "developer": {"read_file"},
    "verifier": {"read_file", "run_command"},
    "security": {"read_file", "run_command"},
    "operator": {"read_file"},
})
# Pinned natives of every floor tool (BR-10): an overlay map may add natives to a floor tool but never
# drop these, and installed agents must carry them, whatever the overlay map says.
FLOOR_NATIVES: Mapping[str, frozenset[str]] = _freeze({
    "read_file": {"Read"}, "ask_question": {"AskUserQuestion"}, "run_command": {"Bash"}, "invoke_subagent": {"Agent"},
})
_FLOOR_TOOLS: frozenset[str] = frozenset(DEFAULT_ROLE_FLOOR).union(*ROLE_TOOL_FLOOR.values())
READ_ONLY: frozenset[str] = frozenset(_tuning.READ_ONLY_AGENTS)
_PRIVILEGED_CLASSES = ("write", "spawn")

# ---------------------------------------------------------------------------
# Exec-policy bounds (BR-11, D10)
# ---------------------------------------------------------------------------
EXEC_POLICIES: tuple[str, ...] = tuple(_frontmatter.VALID_EXEC_POLICIES)
READ_ONLY_EXEC_POLICIES: frozenset[str] = frozenset({"sandbox", "off"})
WARN_EXEC_POLICIES: frozenset[str] = frozenset({"auto", "eager"})
_RUNTIME_KEYS = ("commandExecutionPolicy", "inheritMcp", "inheritCustomizations")

# ---------------------------------------------------------------------------
# Hook floor (BR-9, M2)
# ---------------------------------------------------------------------------
HOOK_FLOOR: Mapping[str, Mapping[str, Any]] = _freeze({
    "claude-code": {
        "events": ("SessionStart", "PreToolUse"),
        "matcher_event": "PreToolUse",
        "matcher_pattern": r"[A-Za-z]+(\|[A-Za-z]+)*",
        "required_matcher_tokens": frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"}),
        "hook_type": "command",
        "timeout_min": 10,
        "timeout_max": 60,
    },
    "antigravity": {
        "top_key": "gate-guard",
        "keys": ("enabled", "SessionStart", "PreInvocation", "PreToolUse"),
        "hook_events": ("SessionStart", "PreInvocation"),
        "matcher_event": "PreToolUse",
        "matcher_pattern": r"[A-Za-z_]+(\|[A-Za-z_]+)*",
        "required_matcher_tokens": frozenset({"write_file", "edit_file"}),
        "command": "python3 ./scripts/hooks/gate_guard.py",
        "hook_type": "command",
        "timeout_min": 10,
        "timeout_max": 60,
    },
})

# ---------------------------------------------------------------------------
# Artifact paths (BR-13a, M3, N12)
# ---------------------------------------------------------------------------
_SETTINGS_ARTIFACT = ".claude/settings.json"
ARTIFACT_PATTERNS: Mapping[str, Mapping[str, tuple[str, ...]]] = _freeze({
    "antigravity": {
        "generated": ("harnesses/antigravity/agents/{agent}.md",),
        "custom_agent": ("harnesses/antigravity/agents/{agent}.md",),
    },
    "claude-code": {
        "generated": (".claude/agents/{agent}.md", _SETTINGS_ARTIFACT),
        "custom_agent": (".claude/agents/{agent}.md",),
    },
})

# ---------------------------------------------------------------------------
# Loaded-file allow-lists (BR-14, N2)
# ---------------------------------------------------------------------------
_PLUGIN_NAME = "agent-skills"
PLUGIN_JSON_KEYS: frozenset[str] = frozenset({
    "$schema", "name", "displayName", "version", "description", "logo", "suggestedPrompts",
    "author", "homepage", "repository", "license", "keywords",
})
PLUGIN_AUTHOR_KEYS: frozenset[str] = frozenset({"name", "url"})
ANTIGRAVITY_FRONTMATTER_ORDER: tuple[str, ...] = (
    "name", "description", "model", "mainAgent", "subagent", "commandExecutionPolicy",
    "tools", "skills", "inheritMcp", "inheritCustomizations",
)
AGENT_FRONTMATTER_KEYS: Mapping[str, tuple[frozenset[str], frozenset[str]]] = _freeze({
    "antigravity": (frozenset(ANTIGRAVITY_FRONTMATTER_ORDER), frozenset()),
    "claude-code": (frozenset({"name", "description", "tools"}), frozenset({"model"})),
})
CLAUDE_SETTINGS_KEYS: frozenset[str] = frozenset({"hooks", "permissions"})
CLAUDE_PERMISSIONS_KEYS: frozenset[str] = frozenset({"deny"})
ANTIGRAVITY_HARNESS_ENTRIES: tuple[str, ...] = ("agents", "hooks.json", "plugin.json")
FORBIDDEN_PLUGIN_FILES: frozenset[str] = frozenset({"mcp_config.json", "mcp.json", ".antigravity-plugin"})

# ---------------------------------------------------------------------------
# Overlay allow-list (BR-1, BR-2, design §3.3) and FR-19 vocabulary
# ---------------------------------------------------------------------------
OVERLAY_TOP_KEYS: Mapping[str, tuple[str, ...]] = _freeze({
    "claude-code": ("$schema", "version", "harness", "models", "tools", "hooks", "instructions"),
    "antigravity": ("$schema", "version", "harness", "models", "tools", "hooks", "instructions", "agent_runtime"),
})
GOVERNANCE_WORDS: tuple[str, ...] = (
    "approve", "approval", "gate", "skip", "bypass", "signoff", "sign-off", "--approved-by", "advance",
)
# Substrings (casefolded) that mark a forbidden top-level key as core governance vocabulary.
GOVERNANCE_KEY_HINTS: tuple[str, ...] = (
    "governance", "orchestration", "volume", "verif", "approv", "gate", "signoff", "sign_off",
    "require", "depth", "mode", "max_", "review", "traceab", "audit", "security",
)
_GOVERNANCE_HINT = "governance, verification, volume and orchestration settings stay in config/config.json"
_MAX_TEXT = 500
_LINE_BREAKS = frozenset("\n\r\x85  ")


class OverlayError(ValueError):
    """An overlay is missing, unparsable or violates the core allow-list (fail closed)."""


class AdapterIntegrityError(RuntimeError):
    """An adapter changed core state (sys.path, core modules or their callables/constants)."""


@dataclass
class OverlayReport:
    errors: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class InstallRequest:
    """Input of `adapter.install(req)`; `overlay` is already validated by core."""

    repo_root: Path
    scope: str
    project: Path | None = None
    target_dir: Path | None = None
    method: str = "copy"
    dry_run: bool = False
    uninstall: bool = False
    force: bool = False
    components: frozenset[str] | None = None
    skills: tuple[str, ...] | None = None
    overlay: Mapping[str, Any] = field(default_factory=dict)
    cfg: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CoreSnapshot:
    sys_path: tuple[str, ...]
    modules: Mapping[str, ModuleType | None]
    attrs: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True)
class SuiteResult:
    harness: str
    argv: tuple[str, ...]
    returncode: int | None
    output: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def role_floor(agent: str) -> frozenset[str]:
    """Canonical tools an agent can never lose through an overlay (BR-10)."""
    return ROLE_TOOL_FLOOR.get(agent, DEFAULT_ROLE_FLOOR)


def _cfg_agents(cfg: Any) -> dict[str, Any]:
    agents = cfg.get("agents") if isinstance(cfg, Mapping) else None
    return dict(agents) if isinstance(agents, Mapping) else {}


def _is_token(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(TOKEN_PATTERN, value) is not None


def _text_problem(value: Any, *, allow_pipe: bool = True, allow_empty: bool = False) -> str | None:
    """Strict single-line ASCII-printable text check (NFR-3, L1, N11)."""
    if not isinstance(value, str):
        return "must be a string"
    if not value and not allow_empty:
        return "must not be empty"
    if len(value) > _MAX_TEXT:
        return f"must be at most {_MAX_TEXT} characters"
    if any(ch in _LINE_BREAKS or unicodedata.category(ch) in ("Cc", "Cf") for ch in value):
        return "must be a single line without control or format characters"
    if any(not 0x20 <= ord(ch) <= 0x7E for ch in value):
        return "must be ASCII-printable (U+0020..U+007E)"
    if "<!--" in value or "-->" in value:
        return "must not contain HTML comment markers"
    if not allow_pipe and "|" in value:
        return "must not contain '|' (Markdown table injection)"
    return None


def governance_words(text: str) -> list[str]:
    """Governance words found in `text` after NFKC + casefold (FR-19)."""
    norm = unicodedata.normalize("NFKC", text).casefold()
    return [w for w in GOVERNANCE_WORDS if w in norm]


class _Issues:
    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.items: list[tuple[str, str]] = []

    def add(self, key: str, msg: str) -> None:
        self.items.append((self.rel_path, f"{key}: {msg}"))

    def unknown(self, obj: Mapping[str, Any], allowed: Iterable[str], prefix: str, why: str = "") -> None:
        allowed = tuple(allowed)
        for key in obj:
            if key not in allowed:
                self.add(f"{prefix}.{key}" if prefix else str(key), f"not allowed (allowed: {', '.join(allowed)}){why}")

    def mapping(self, value: Any, key: str) -> bool:
        if isinstance(value, Mapping):
            return True
        self.add(key, "must be an object")
        return False


# ---------------------------------------------------------------------------
# Exec policy, tools (BR-6, BR-10, BR-11)
# ---------------------------------------------------------------------------
def check_exec_policy(agent: str, value: Any) -> tuple[str | None, str | None]:
    """(error, warning) for a `commandExecutionPolicy` value (D10)."""
    if not isinstance(value, str) or value not in EXEC_POLICIES:
        return (f"commandExecutionPolicy {value!r} is not one of {', '.join(EXEC_POLICIES)}", None)
    if agent in READ_ONLY and value not in READ_ONLY_EXEC_POLICIES:
        return (f"{agent} is a read-only role; commandExecutionPolicy must be one of sandbox, off (got {value!r})", None)
    if value in WARN_EXEC_POLICIES:
        return (None, f"commandExecutionPolicy {value!r} for {agent} runs commands outside the sandbox; prefer 'sandbox'")
    return (None, None)


def check_canonical_tools(agent: str, tools: Iterable[Any]) -> list[str]:
    """Problems with an agent's canonical tool list (capability table, read-only rule, role floor)."""
    tools = list(tools)
    out = [f"{t!r} is not a canonical tool" for t in tools if t not in CANONICAL_CLASS]
    if agent in READ_ONLY:
        for t in tools:
            cls = CANONICAL_CLASS.get(t)
            if cls in _PRIVILEGED_CLASSES:
                out.append(f"{t!r} is a {cls}-class tool; read-only role {agent} may not have it")
    missing = sorted(role_floor(agent) - set(tools))
    if missing:
        out.append(f"missing core floor tool(s) for {agent}: {', '.join(missing)}")
    return out


def check_native_tools(agent: str, natives: Iterable[Any], tool_map: Mapping[str, Any] | None = None) -> list[str]:
    """Problems with an installed Claude agent's native tools (FR-16 helper)."""
    natives = list(natives)
    out = [f"{n!r} is an unknown native (not in the core capability table)" for n in natives if n not in NATIVE_CLASS]
    if agent in READ_ONLY:
        for n in natives:
            cls = NATIVE_CLASS.get(n)
            if cls in _PRIVILEGED_CLASSES:
                out.append(f"{n!r} is a {cls}-class native; read-only role {agent} may not have it")
    present = set(natives)
    for tool in sorted(role_floor(agent)):
        required = set(FLOOR_NATIVES.get(tool, ()))
        if tool_map is not None:
            required |= set(_mapped_natives(tool_map.get(tool)))
        missing = sorted(required - present)
        if not required or missing:
            out.append(f"core floor tool {tool} of {agent} needs native(s) {', '.join(missing) or '(none mapped)'} in the tool list")
    return out


def _mapped_natives(entry: Any) -> tuple[str, ...]:
    """Natives of one tool-map entry: overlay `{"native": [...]}` or install-style `(natives, note)`."""
    if isinstance(entry, Mapping):
        natives = entry.get("native", ())
    elif isinstance(entry, (list, tuple)) and entry:
        natives = entry[0]
    else:
        natives = ()
    return tuple(n for n in natives if isinstance(n, str)) if isinstance(natives, (list, tuple)) else ()


# ---------------------------------------------------------------------------
# Hook floor (BR-9)
# ---------------------------------------------------------------------------
def _check_timeout(issues: _Issues, value: Any, key: str, floor: Mapping[str, Any]) -> None:
    lo, hi = floor["timeout_min"], floor["timeout_max"]
    if type(value) is not int or not lo <= value <= hi:
        issues.add(key, f"must be an integer in {lo}..{hi}")


def _check_matcher(issues: _Issues, value: Any, key: str, floor: Mapping[str, Any]) -> None:
    if not isinstance(value, str) or re.fullmatch(floor["matcher_pattern"], value) is None:
        issues.add(key, "must be a literal '|'-separated list of tool names (no other regex characters)")
        return
    missing = sorted(floor["required_matcher_tokens"] - set(value.split("|")))
    if missing:
        issues.add(key, f"must include {', '.join(missing)}")


def _check_hook_list(issues: _Issues, value: Any, key: str, command: str, floor: Mapping[str, Any]) -> None:
    if not isinstance(value, list) or len(value) != 1:
        issues.add(key, "must be a list with exactly one gate_guard command hook")
        return
    hook, hkey = value[0], f"{key}[0]"
    if not issues.mapping(hook, hkey):
        return
    issues.unknown(hook, ("type", "command", "timeout"), hkey)
    if hook.get("type") != floor["hook_type"]:
        issues.add(f"{hkey}.type", f"must be {floor['hook_type']!r}")
    if hook.get("command") != command:
        issues.add(f"{hkey}.command", f"must be the core gate_guard command {command!r}")
    _check_timeout(issues, hook.get("timeout"), f"{hkey}.timeout", floor)


def _claude_overlay_hooks(issues: _Issues, data: Any, floor: Mapping[str, Any]) -> None:
    if not issues.mapping(data, "hooks"):
        return
    issues.unknown(data, ("timeout", "events"), "hooks", "; the hook command is fixed by core")
    _check_timeout(issues, data.get("timeout"), "hooks.timeout", floor)
    events = data.get("events")
    if not isinstance(events, list):
        issues.add("hooks.events", "must be a list")
        return
    seen: list[str] = []
    for i, entry in enumerate(events):
        key = f"hooks.events[{i}]"
        if not issues.mapping(entry, key):
            continue
        issues.unknown(entry, ("event", "matcher"), key)
        name = entry.get("event")
        if name not in floor["events"]:
            issues.add(f"{key}.event", f"{name!r} is not allowed (allowed: {', '.join(floor['events'])}; adding hooks is a core PR)")
            continue
        if name in seen:
            issues.add(f"{key}.event", f"duplicate event {name!r} (one entry each)")
            continue
        seen.append(name)
        if name == floor["matcher_event"]:
            _check_matcher(issues, entry.get("matcher"), f"{key}.matcher", floor)
        elif "matcher" in entry:
            issues.add(f"{key}.matcher", f"{name} takes no matcher")
    for name in floor["events"]:
        if name not in seen:
            issues.add("hooks.events", f"missing event {name}")


def _claude_settings_hooks(issues: _Issues, data: Any, command: str, floor: Mapping[str, Any]) -> None:
    if not issues.mapping(data, "hooks"):
        return
    issues.unknown(data, floor["events"], "hooks", "; adding hooks is a core PR")
    for name in floor["events"]:
        key = f"hooks.{name}"
        if name not in data:
            issues.add(key, "missing (required gate_guard event)")
            continue
        groups = data[name]
        if not isinstance(groups, list) or len(groups) != 1:
            issues.add(key, "must be a list with exactly one gate_guard group")
            continue
        group, gkey = groups[0], f"{key}[0]"
        if not issues.mapping(group, gkey):
            continue
        is_matcher_event = name == floor["matcher_event"]
        for k in group:
            if k == "matcher" and not is_matcher_event:
                issues.add(f"{gkey}.matcher", f"{name} takes no matcher")
            elif k not in ("matcher", "hooks"):
                issues.add(f"{gkey}.{k}", "not allowed (allowed: matcher, hooks)")
        if is_matcher_event:
            _check_matcher(issues, group.get("matcher"), f"{gkey}.matcher", floor)
        _check_hook_list(issues, group.get("hooks"), f"{gkey}.hooks", command, floor)


def _antigravity_hooks(issues: _Issues, data: Any, floor: Mapping[str, Any]) -> None:
    top = floor["top_key"]
    if not issues.mapping(data, "(root)"):
        return
    issues.unknown(data, (top,), "", "; adding hooks is a core PR")
    if top not in data:
        issues.add(top, "missing (required)")
        return
    gg = data[top]
    if not issues.mapping(gg, top):
        return
    issues.unknown(gg, floor["keys"], top, "; adding hooks is a core PR")
    if gg.get("enabled") is not True:
        issues.add(f"{top}.enabled", "must be true")
    for name in floor["hook_events"]:
        key = f"{top}.{name}"
        if name not in gg:
            issues.add(key, "missing (required)")
        else:
            _check_hook_list(issues, gg[name], key, floor["command"], floor)
    name = floor["matcher_event"]
    key = f"{top}.{name}"
    if name not in gg:
        issues.add(key, "missing (required)")
        return
    groups = gg[name]
    if not isinstance(groups, list) or len(groups) != 1:
        issues.add(key, "must be a list with exactly one gate_guard group")
        return
    group, gkey = groups[0], f"{key}[0]"
    if not issues.mapping(group, gkey):
        return
    issues.unknown(group, ("matcher", "hooks"), gkey)
    _check_matcher(issues, group.get("matcher"), f"{gkey}.matcher", floor)
    _check_hook_list(issues, group.get("hooks"), f"{gkey}.hooks", floor["command"], floor)


def validate_hook_wiring(harness: str, data: Any, rel_path: str, expected_command: str | None) -> list[tuple[str, str]]:
    """Check hook wiring against the core `HOOK_FLOOR` (BR-9).

    - `antigravity`: a whole `hooks.json` document; the command is fixed by the floor.
    - `claude-code` with `expected_command=None`: the overlay `hooks` section (`timeout`, `events`).
    - `claude-code` with a command: a `settings.json` `hooks` object (installed or tracked).

    Plain JSON data and frozen data (`load_overlay` output) are both accepted (checked on a `thaw` copy).
    """
    if harness not in HOOK_FLOOR:
        raise ValueError(f"unknown harness {harness!r}")
    data = thaw(data)
    issues = _Issues(rel_path)
    floor = HOOK_FLOOR[harness]
    if harness == "antigravity":
        _antigravity_hooks(issues, data, floor)
    elif expected_command is None:
        _claude_overlay_hooks(issues, data, floor)
    else:
        _claude_settings_hooks(issues, data, expected_command, floor)
    return issues.items


# ---------------------------------------------------------------------------
# Overlay validation (BR-1, BR-2, BR-6, BR-7, BR-10, BR-11, FR-19, NFR-3)
# ---------------------------------------------------------------------------
def _not_allowed_message(key: str, harness: str) -> str:
    allowed = [k for k in OVERLAY_TOP_KEYS[harness] if k not in ("$schema", "version", "harness")]
    msg = f"not allowed in a harness overlay (allowed: {', '.join(allowed)})"
    folded = key.casefold()
    if any(hint in folded for hint in GOVERNANCE_KEY_HINTS):
        msg += f"; {_GOVERNANCE_HINT}"
    return msg


def _model_problem(value: Any, harness: str) -> str | None:
    if harness == "antigravity":
        if isinstance(value, str) and value in _VALID_MODELS:
            return None
        return f"must be a core model tier ({', '.join(_VALID_MODELS)}); Antigravity frontmatter accepts only these"
    return None if _is_token(value) else f"must be a model token matching {TOKEN_PATTERN}"


def _validate_models(issues: _Issues, models: Any, agents: Mapping[str, Any], harness: str) -> None:
    if not issues.mapping(models, "models"):
        return
    issues.unknown(models, ("tier_map", "agents"), "models")
    tier_map = models.get("tier_map")
    if tier_map is None:
        issues.add("models.tier_map", "required")
    elif issues.mapping(tier_map, "models.tier_map"):
        for tier, native in tier_map.items():
            key = f"models.tier_map.{tier}"
            if tier not in _VALID_MODELS:
                issues.add(key, f"unknown model tier (allowed: {', '.join(_VALID_MODELS)})")
            elif (problem := _model_problem(native, harness)):
                issues.add(key, problem)
        missing = [m for m in _VALID_MODELS if m not in tier_map]
        if missing:
            issues.add("models.tier_map", f"must map every model tier; missing: {', '.join(missing)}")
    per_agent = models.get("agents", {})
    if issues.mapping(per_agent, "models.agents"):
        for name, value in per_agent.items():
            key = f"models.agents.{name}"
            if name not in agents:
                issues.add(key, "unknown agent (not in config/config.json)")
            elif isinstance(value, Mapping):
                for sub in value:
                    issues.add(f"{key}.{sub}", "not allowed (models.agents.<agent> must be a model token string)")
            elif (problem := _model_problem(value, harness)):
                issues.add(key, problem)


def _validate_tool_map(issues: _Issues, tool_map: Any) -> None:
    if not issues.mapping(tool_map, "tools.map"):
        return
    missing = [t for t in CANONICAL_CLASS if t not in tool_map]
    if missing:
        issues.add("tools.map", f"must list every canonical tool; missing: {', '.join(missing)}")
    for tool, entry in tool_map.items():
        key = f"tools.map.{tool}"
        if tool not in CANONICAL_CLASS:
            issues.add(key, "unknown canonical tool")
            continue
        if not issues.mapping(entry, key):
            continue
        issues.unknown(entry, ("native", "note"), key)
        natives = entry.get("native")
        if not isinstance(natives, list):
            issues.add(f"{key}.native", "required list of native tool names")
        else:
            tool_cls = CANONICAL_CLASS[tool]
            for i, native in enumerate(natives):
                nkey = f"{key}.native[{i}]"
                if not _is_token(native):
                    issues.add(nkey, f"must be a native tool token matching {TOKEN_PATTERN}")
                    continue
                cls = NATIVE_CLASS.get(native)
                if cls is None:
                    issues.add(nkey, f"{native!r} is an unknown native (not in the core capability table)")
                elif tool_cls == "coordination":
                    issues.add(nkey, f"{tool} is a coordination tool and has no natives in Phase 1")
                elif cls != tool_cls:
                    issues.add(nkey, f"{native!r} is a {cls}-class native; {tool} allows only {tool_cls}-class natives")
        if "note" not in entry:
            issues.add(f"{key}.note", "required")
        else:
            problem = _text_problem(entry["note"], allow_pipe=False, allow_empty=True)
            if problem:
                issues.add(f"{key}.note", problem)
    for tool in sorted(_FLOOR_TOOLS):
        entry = tool_map.get(tool)
        natives = entry.get("native") if isinstance(entry, Mapping) else None
        if isinstance(natives, list):
            missing = sorted(FLOOR_NATIVES[tool] - {n for n in natives if isinstance(n, str)})
            if missing:
                issues.add(f"tools.map.{tool}.native",
                           f"{tool} is a core floor tool and must include its core native(s) {', '.join(missing)}")


def _validate_tools(issues: _Issues, tools: Any, harness: str, agents: Mapping[str, Any]) -> None:
    if not issues.mapping(tools, "tools"):
        return
    claude = harness == "claude-code"
    allowed = ("label", "map", "agents") if claude else ("agents",)
    for key in tools:
        if key not in allowed:
            why = " (Claude Code overlay only)" if key in ("label", "map") else ""
            issues.add(f"tools.{key}", f"not allowed (allowed: {', '.join(allowed)}){why}")
    if claude:
        if "label" not in tools:
            issues.add("tools.label", "required")
        else:
            problem = _text_problem(tools["label"], allow_pipe=False)
            if problem:
                issues.add("tools.label", problem)
        if "map" not in tools:
            issues.add("tools.map", "required")
        else:
            _validate_tool_map(issues, tools["map"])
    per_agent = tools.get("agents", {})
    if not issues.mapping(per_agent, "tools.agents"):
        return
    for name, entry in per_agent.items():
        key = f"tools.agents.{name}"
        if name not in agents:
            issues.add(key, "unknown agent (not in config/config.json)")
            continue
        if not issues.mapping(entry, key):
            continue
        issues.unknown(entry, ("remove",), key, "; overlays may only remove tools")
        remove = entry.get("remove", [])
        if not isinstance(remove, list):
            issues.add(f"{key}.remove", "must be a list of canonical tools")
            continue
        floor = role_floor(name)
        for i, tool in enumerate(remove):
            rkey = f"{key}.remove[{i}]"
            if not isinstance(tool, str) or tool not in CANONICAL_CLASS:
                issues.add(rkey, f"{tool!r} is not a canonical tool")
            elif tool in floor:
                issues.add(rkey, f"{tool!r} is in the core tool floor for {name}")


def _validate_read_only(issues: _Issues, data: Mapping[str, Any], agents: Mapping[str, Any]) -> None:
    """BR-6 on the effective canonical tools (core tools minus overlay removals)."""
    tools = data.get("tools") if isinstance(data.get("tools"), Mapping) else {}
    per_agent = tools.get("agents") if isinstance(tools.get("agents"), Mapping) else {}
    for name in sorted(READ_ONLY & set(agents)):
        spec = agents[name] if isinstance(agents[name], Mapping) else {}
        entry = per_agent.get(name) if isinstance(per_agent.get(name), Mapping) else {}
        removed = set(t for t in entry.get("remove", []) if isinstance(t, str)) if isinstance(entry.get("remove"), list) else set()
        for tool in spec.get("tools", []) or []:
            cls = CANONICAL_CLASS.get(tool)
            if tool not in removed and cls in _PRIVILEGED_CLASSES:
                issues.add(f"tools.agents.{name}", f"read-only role {name} would keep {cls}-class tool {tool!r}")


def _validate_instructions(issues: _Issues, warnings: _Issues, instr: Any, agents: Mapping[str, Any]) -> None:
    if not issues.mapping(instr, "instructions"):
        return
    issues.unknown(instr, ("agents",), "instructions")
    per_agent = instr.get("agents", {})
    if not issues.mapping(per_agent, "instructions.agents"):
        return
    for name, items in per_agent.items():
        key = f"instructions.agents.{name}"
        if name not in agents:
            issues.add(key, "unknown agent (not in config/config.json)")
            continue
        if not isinstance(items, list):
            issues.add(key, "must be a list of single-line strings")
            continue
        for i, text in enumerate(items):
            ikey = f"{key}[{i}]"
            problem = _text_problem(text)
            if problem:
                issues.add(ikey, problem)
                continue
            words = governance_words(text)
            if words:
                warnings.add(
                    ikey,
                    f"mentions governance word(s) {', '.join(repr(w) for w in words)}; overlay instructions "
                    "cannot override rules/gates.md, tool boundaries or approvals",
                )


def _validate_agent_runtime(issues: _Issues, warnings: _Issues, runtime: Any, agents: Mapping[str, Any]) -> None:
    if not issues.mapping(runtime, "agent_runtime"):
        return
    issues.unknown(runtime, ("agents",), "agent_runtime")
    per_agent = runtime.get("agents")
    if per_agent is None:
        issues.add("agent_runtime.agents", "required")
        return
    if not issues.mapping(per_agent, "agent_runtime.agents"):
        return
    for name in agents:
        if name not in per_agent:
            issues.add(f"agent_runtime.agents.{name}", "missing (required for every core agent)")
    for name, entry in per_agent.items():
        key = f"agent_runtime.agents.{name}"
        if name not in agents:
            issues.add(key, "unknown agent (not in config/config.json)")
            continue
        if not issues.mapping(entry, key):
            continue
        issues.unknown(entry, _RUNTIME_KEYS, key)
        for field_name in _RUNTIME_KEYS:
            if field_name not in entry:
                issues.add(f"{key}.{field_name}", "missing (required)")
        if "commandExecutionPolicy" in entry:
            error, warning = check_exec_policy(name, entry["commandExecutionPolicy"])
            if error:
                issues.add(f"{key}.commandExecutionPolicy", error)
            if warning:
                warnings.add(f"{key}.commandExecutionPolicy", warning)
        for field_name in ("inheritMcp", "inheritCustomizations"):
            if field_name in entry and not isinstance(entry[field_name], bool):
                issues.add(f"{key}.{field_name}", "must be a JSON boolean")


def validate_overlay(rel_path: str, data: Any, harness: str, cfg: Mapping[str, Any]) -> OverlayReport:
    """Validate a harness overlay against the core allow-list and policy tables (deny by default).

    Accepts plain JSON data or the frozen `load_overlay` output (checked on a `thaw` copy).
    """
    if harness not in HARNESSES:
        raise ValueError(f"unknown harness {harness!r} (allowed: {', '.join(HARNESSES)})")
    data = thaw(data)
    issues, warnings = _Issues(rel_path), _Issues(rel_path)
    report = OverlayReport()
    agents = _cfg_agents(cfg)
    if not isinstance(data, Mapping):
        issues.add("(root)", "overlay must be a JSON object")
        report.errors = issues.items
        return report
    allowed = OVERLAY_TOP_KEYS[harness]
    for key in data:
        if key in allowed:
            continue
        if key == "agent_runtime":
            issues.add(key, "only allowed in the antigravity overlay (D4)")
        else:
            issues.add(str(key), _not_allowed_message(str(key), harness))
    for key in ("version", "harness"):
        if key not in data:
            issues.add(key, "required")
    if "$schema" in data and not isinstance(data["$schema"], str):
        issues.add("$schema", "must be a string")
    if "version" in data and (type(data["version"]) is not int or data["version"] != 1):
        issues.add("version", "must be 1")
    if "harness" in data and data["harness"] != harness:
        issues.add("harness", f"must be {harness!r} (the harness directory name)")
    if "models" in data:
        _validate_models(issues, data["models"], agents, harness)
    else:
        issues.add("models", "required")
    if "tools" in data:
        _validate_tools(issues, data["tools"], harness, agents)
    elif harness == "claude-code":
        issues.add("tools", "required")
    if harness == "claude-code":
        if "hooks" in data:
            issues.items.extend(validate_hook_wiring(harness, data["hooks"], rel_path, None))
        else:
            issues.add("hooks", "required (gate_guard wiring floor)")
    elif "hooks" in data and data["hooks"] != {}:
        issues.add("hooks", "must be absent or {}: Antigravity hook wiring lives in harnesses/antigravity/hooks.json")
    if "instructions" in data:
        _validate_instructions(issues, warnings, data["instructions"], agents)
    if harness == "antigravity":
        if "agent_runtime" in data:
            _validate_agent_runtime(issues, warnings, data["agent_runtime"], agents)
        else:
            issues.add("agent_runtime", "required (commandExecutionPolicy, inheritMcp, inheritCustomizations per agent)")
    _validate_read_only(issues, data, agents)
    report.errors = issues.items
    report.warnings = warnings.items
    return report


def harness_dir(repo_root: Path, name: str) -> Path:
    """`<resolved repo>/harnesses/<name>`; ValueError unless `name` is a registered harness."""
    if not isinstance(name, str) or name not in HARNESSES:
        raise ValueError(f"unknown harness {name!r} (allowed: {', '.join(HARNESSES)})")
    return Path(repo_root).resolve() / "harnesses" / name


def _contained_file(repo_root: Path, name: str, filename: str) -> Path:
    """Path of a harness-owned file; no symlinked component may lead elsewhere."""
    expected = harness_dir(repo_root, name) / filename
    if expected.exists() and expected.resolve() != expected:
        raise ValueError(f"harnesses/{name}/{filename}: must not be reached through a symlink")
    return expected


def load_overlay(repo_root: Path, name: str, defaults: bool = False,
                 cfg: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Parse + validate `harnesses/<name>/overlay(.defaults).json`; OverlayError lists every problem.

    Returns a deep-frozen mapping (lists become tuples) so no adapter can change the validated data;
    `thaw()` gives a mutable JSON-ready copy, and `validate_overlay` accepts the frozen form as is.
    """
    filename = "overlay.defaults.json" if defaults else "overlay.json"
    rel = f"harnesses/{name}/{filename}"
    path = _contained_file(repo_root, name, filename)
    if cfg is None:
        cfg = json.loads((Path(repo_root) / "config" / "config.json").read_text(encoding="utf-8"))
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise OverlayError(f"{rel}: missing overlay file") from None
    except OSError as exc:
        raise OverlayError(f"{rel}: unreadable: {exc}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OverlayError(f"{rel}: invalid JSON: {exc}") from None
    report = validate_overlay(rel, data, name, cfg)
    if report.errors:
        raise OverlayError("\n".join(f"{f}: {m}" for f, m in report.errors))
    return _freeze(data)


def effective_agent(name: str, spec: Mapping[str, Any], overlay: Mapping[str, Any] | None,
                    tuned_fields: Iterable[str] = frozenset()) -> dict[str, Any]:
    """Compose an agent for a harness (design §3.4). Returns a new dict:

    a deep copy of `spec` with `tools` (minus overlay removals), `model` (effective tier),
    `native_model` (tuned tier -> tier_map; else overlay per-agent model; else tier_map[core tier]),
    `overlay_instructions` (list) and `runtime` (Antigravity `agent_runtime` entry or None).
    Raises OverlayError if the result misses a role-floor tool.
    """
    overlay = overlay or {}
    tuned = set(tuned_fields)
    models = overlay.get("models") or {}
    tier_map = models.get("tier_map") or {}
    per_agent_model = models.get("agents") or {}
    tier = spec.get("model", "inherit")
    if "model" in tuned or name not in per_agent_model:
        native = tier_map.get(tier, tier)
    else:
        native = per_agent_model[name]
    tool_rules = ((overlay.get("tools") or {}).get("agents") or {}).get(name) or {}
    removed = set(tool_rules.get("remove") or ())
    source_tools = list(spec.get("tools") or [])
    tools = [t for t in source_tools if t not in removed]
    floor = role_floor(name)
    required = floor & set(source_tools) if "tools" in tuned else floor
    missing = sorted(required - set(tools))
    if missing:
        raise OverlayError(f"{name}: effective tools miss core floor tool(s) {', '.join(missing)}")
    out = copy.deepcopy(dict(spec))
    out["tools"] = tools
    out["model"] = tier
    out["native_model"] = native
    out["overlay_instructions"] = list(((overlay.get("instructions") or {}).get("agents") or {}).get(name) or [])
    runtime = ((overlay.get("agent_runtime") or {}).get("agents") or {}).get(name)
    out["runtime"] = dict(runtime) if isinstance(runtime, Mapping) else None
    return out


# ---------------------------------------------------------------------------
# Artifact paths (BR-13a)
# ---------------------------------------------------------------------------
def check_artifact_path(repo_root: Path, harness: str, path: Path, agent_names: Iterable[str],
                        kind: str = "generated", value: object = ...) -> Path:
    """Return the absolute repo path if an adapter-returned path is allowed; ValueError otherwise.

    `kind="generated"`: `agent_names` = configured agents. `kind="custom_agent"`: `agent_names` =
    {the custom agent being reset}. `.claude/settings.json` requires `value` to be a `str` (N12).
    """
    if harness not in HARNESSES:
        raise ValueError(f"unknown harness {harness!r}")
    if kind not in ARTIFACT_PATTERNS[harness]:
        raise ValueError(f"unknown artifact kind {kind!r}")
    names = set(agent_names)
    root = Path(repo_root).resolve()
    candidate = Path(path)
    if candidate.is_absolute():
        for base in (root, Path(repo_root).absolute()):
            try:
                candidate = candidate.relative_to(base)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"{path}: outside the repository")
    parts = candidate.parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"{path}: not a plain repository-relative path")
    rel = "/".join(parts)
    allowed = False
    for pattern in ARTIFACT_PATTERNS[harness][kind]:
        if "{agent}" in pattern:
            regex = re.escape(pattern).replace(re.escape("{agent}"), f"({AGENT_NAME_PATTERN})")
            match = re.fullmatch(regex, rel)
            if match:
                if match.group(1) not in names:
                    raise ValueError(f"{rel}: {match.group(1)!r} is not an allowed agent for this {kind} artifact")
                allowed = True
        elif rel == pattern:
            if not isinstance(value, str):
                raise ValueError(f"{rel}: content must be a str (the tracked file is never deleted)")
            allowed = True
    if not allowed:
        raise ValueError(f"{rel}: not an allowed {kind} artifact path for {harness}")
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"{rel}: path component {current.relative_to(root)} is a symlink")
    full = root / candidate
    if not full.resolve().is_relative_to(root):
        raise ValueError(f"{rel}: resolves outside the repository")
    return full


# ---------------------------------------------------------------------------
# Loaded-file allow-lists (BR-14)
# ---------------------------------------------------------------------------
def check_plugin_manifest(data: Any, rel_path: str) -> list[tuple[str, str]]:
    """Antigravity `plugin.json` key allow-list (deny by default)."""
    issues = _Issues(rel_path)
    if not issues.mapping(data, "(root)"):
        return issues.items
    for key, value in data.items():
        if key not in PLUGIN_JSON_KEYS:
            issues.add(str(key), f"not allowed in plugin.json (allowed: {', '.join(sorted(PLUGIN_JSON_KEYS))})")
        elif key == "author":
            if issues.mapping(value, "author"):
                for akey, avalue in value.items():
                    if akey not in PLUGIN_AUTHOR_KEYS:
                        issues.add(f"author.{akey}", f"not allowed (allowed: {', '.join(sorted(PLUGIN_AUTHOR_KEYS))})")
                    elif not isinstance(avalue, str):
                        issues.add(f"author.{akey}", "must be a string")
        elif isinstance(value, list):
            for i, item in enumerate(value):
                if not isinstance(item, str):
                    issues.add(f"{key}[{i}]", "must be a string")
        elif not isinstance(value, str):
            issues.add(str(key), "must be a string or a list of strings")
    if data.get("name") != _PLUGIN_NAME:
        issues.add("name", f"must be {_PLUGIN_NAME!r}")
    return issues.items


def check_agent_frontmatter(harness: str, fm: Any, rel_path: str, expected_name: str | None = None,
                            tool_map: Mapping[str, Any] | None = None) -> list[tuple[str, str]]:
    """Agent frontmatter key set (BR-14) plus BR-6/7/10/11 value checks for one harness.

    The declared `name` must equal `expected_name` (default: the `rel_path` file stem), and every
    role check runs against that expected agent. `tool_map` (the validated Claude overlay map) adds
    its mapped natives to the floor check (`check_native_tools`).
    """
    if harness not in AGENT_FRONTMATTER_KEYS:
        raise ValueError(f"unknown harness {harness!r}")
    issues = _Issues(rel_path)
    if not issues.mapping(fm, "(frontmatter)"):
        return issues.items
    required, optional = AGENT_FRONTMATTER_KEYS[harness]
    for key in fm:
        if key not in required | optional:
            issues.add(str(key), f"not allowed in {harness} agent frontmatter")
    for key in sorted(required):
        if key not in fm:
            issues.add(key, "missing (required)")
    expected = expected_name if expected_name is not None else Path(rel_path).stem
    declared = fm.get("name")
    if not isinstance(declared, str) or re.fullmatch(AGENT_NAME_PATTERN, declared) is None:
        issues.add("name", f"must match {AGENT_NAME_PATTERN}")
    elif declared != expected:
        issues.add("name", f"{declared!r} must equal the expected agent {expected!r} (file name)")
    name = expected
    if "description" in fm and not isinstance(fm["description"], str):
        issues.add("description", "must be a string")
    tools = fm.get("tools")
    if "tools" in fm and not (isinstance(tools, list) and all(isinstance(t, str) for t in tools)):
        issues.add("tools", "must be a list of strings")
        tools = None
    if harness == "antigravity":
        order = [k for k in fm if k in required]
        if order != [k for k in ANTIGRAVITY_FRONTMATTER_ORDER if k in fm]:
            issues.add("(frontmatter)", f"keys must follow the order {', '.join(ANTIGRAVITY_FRONTMATTER_ORDER)}")
        if "model" in fm and fm["model"] not in _VALID_MODELS:
            issues.add("model", f"must be one of {', '.join(_VALID_MODELS)}")
        if "commandExecutionPolicy" in fm:
            error, _ = check_exec_policy(name, fm["commandExecutionPolicy"])
            if error:
                issues.add("commandExecutionPolicy", error)
        for key in ("mainAgent", "subagent", "inheritMcp", "inheritCustomizations"):
            if key in fm and not isinstance(fm[key], bool):
                issues.add(key, "must be a boolean")
        if tools is not None and "tools" in fm:
            for problem in check_canonical_tools(name, tools):
                issues.add("tools", problem)
    else:
        if "model" in fm and not _is_token(fm["model"]):
            issues.add("model", f"must be a model token matching {TOKEN_PATTERN}")
        if tools is not None and "tools" in fm:
            for problem in check_native_tools(name, tools, tool_map):
                issues.add("tools", problem)
    return issues.items


def check_claude_settings(data: Any, rel_path: str, expected_command: str, trusted_deny: Iterable[str],
                          tracked: bool) -> list[tuple[str, str]]:
    """Claude `settings.json` allow-list (BR-14) + hook floor (BR-9).

    `tracked=True`: the committed `.claude/settings.json` (top keys exactly {hooks}).
    `tracked=False`: a settings file written into an empty target (hooks, permissions.deny).
    """
    if not isinstance(expected_command, str):
        raise ValueError("expected_command must be the core gate_guard command string")
    issues = _Issues(rel_path)
    if not issues.mapping(data, "(root)"):
        return issues.items
    allowed = ("hooks",) if tracked else tuple(sorted(CLAUDE_SETTINGS_KEYS))
    issues.unknown(data, allowed, "", "; extending the settings allow-list is a core PR")
    if "hooks" not in data:
        issues.add("hooks", "missing (gate_guard wiring required)")
    else:
        issues.items.extend(validate_hook_wiring("claude-code", data["hooks"], rel_path, expected_command))
    if not tracked and "permissions" in data:
        perms = data["permissions"]
        if issues.mapping(perms, "permissions"):
            issues.unknown(perms, tuple(sorted(CLAUDE_PERMISSIONS_KEYS)), "permissions")
            deny = perms.get("deny", [])
            trusted = set(trusted_deny)
            if not isinstance(deny, list):
                issues.add("permissions.deny", "must be a list")
            else:
                for i, entry in enumerate(deny):
                    if not isinstance(entry, str) or entry not in trusted:
                        issues.add(f"permissions.deny[{i}]", f"{entry!r} is not a trusted AI-DLC deny entry")
    return issues.items


# ---------------------------------------------------------------------------
# Integrity (BR-13b)
# ---------------------------------------------------------------------------
_adapter_cache: dict[tuple[str, str], ModuleType] = {}
_adapter_labels: dict[str, str] = {}


def _sys_key(name: str) -> str:
    return __name__ if name == "_harness" else name


def _core_module(name: str) -> ModuleType | None:
    key = _sys_key(name)
    module = sys.modules.get(key)
    if module is None:
        try:
            module = importlib.import_module(key)
        except ImportError:
            module = None
    return module


def _guarded_attrs(module: ModuleType) -> dict[str, Any]:
    return {
        key: value for key, value in vars(module).items()
        if not (key.startswith("__") and key.endswith("__")) and (callable(value) or key.isupper())
    }


def core_integrity_snapshot() -> CoreSnapshot:
    """Record sys.path and the identity of core modules, their callables and constants."""
    modules: dict[str, ModuleType | None] = {}
    attrs: dict[str, dict[str, Any]] = {}
    for name in CORE_MODULES:
        module = _core_module(name)
        modules[name] = module
        attrs[name] = _guarded_attrs(module) if module is not None else {}
    return CoreSnapshot(tuple(sys.path), MappingProxyType(modules), MappingProxyType(attrs))


def _integrity_changes(snap: CoreSnapshot) -> list[str]:
    changes: list[str] = []
    if tuple(sys.path) != snap.sys_path:
        changes.append("sys.path")
    for name, module in snap.modules.items():
        current = sys.modules.get(_sys_key(name))
        if module is None:
            if current is not None:
                origin = getattr(current, "__file__", None)
                if origin is None or Path(origin).resolve() != _SCRIPTS_DIR / f"{name}.py":
                    changes.append(f"sys.modules[{name!r}]")
            continue
        if current is not module:
            changes.append(f"sys.modules[{name!r}]")
        namespace = vars(module)
        for attr, value in snap.attrs[name].items():
            if namespace.get(attr, _MISSING) is not value:
                changes.append(f"{name}.{attr}")
    return changes


_MISSING = object()


def _restore(snap: CoreSnapshot) -> None:
    sys.path[:] = list(snap.sys_path)
    for name, module in snap.modules.items():
        if module is None:
            continue
        sys.modules[_sys_key(name)] = module
        for attr, value in snap.attrs[name].items():
            setattr(module, attr, value)


def _exit_error(who: str, exc: SystemExit, changes: list[str]) -> AdapterIntegrityError:
    msg = f"{who}: raised SystemExit({exc.code!r}); an adapter must raise an exception, never exit the process"
    if changes:
        msg += f"; changed core state ({', '.join(changes)})"
    return AdapterIntegrityError(msg)


def verify_core_integrity(snap: CoreSnapshot, who: str) -> None:
    """Raise AdapterIntegrityError naming every changed item since `snap`."""
    changes = _integrity_changes(snap)
    if changes:
        raise AdapterIntegrityError(f"{who}: changed core state ({', '.join(changes)})")


def _checked(snap: CoreSnapshot, who: str) -> None:
    try:
        verify_core_integrity(snap, who)
    except AdapterIntegrityError:
        _restore(snap)
        raise


# ---------------------------------------------------------------------------
# Registry (FR-3, BR-3)
# ---------------------------------------------------------------------------
def load_adapter(repo_root: Path, name: str) -> ModuleType:
    """Load `harnesses/<name>/adapter.py` by file path (lazy, cached, integrity-checked)."""
    hdir = harness_dir(repo_root, name)
    who = f"harnesses/{name}/adapter.py"
    path = hdir / "adapter.py"
    if not path.is_file():
        raise ValueError(f"{who}: adapter not found")
    if path.resolve() != path:
        raise ValueError(f"{who}: must be a regular file inside the repository (no symlinks)")
    key = (str(hdir.parent.parent), name)
    if key in _adapter_cache:
        return _adapter_cache[key]
    module_name = f"_aidlc_adapter_{name.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"{who}: cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    snap = core_integrity_snapshot()
    previous = sys.modules.get(module_name)
    sys.modules[module_name] = module
    try:
        prev_dont_write = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = prev_dont_write
        _checked(snap, who)
        if getattr(module, "NAME", None) != name:
            raise ValueError(f"{who}: NAME must be {name!r}")
    except BaseException as exc:
        if previous is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous
        changes = _integrity_changes(snap)
        if changes:
            _restore(snap)
        if isinstance(exc, SystemExit):
            raise _exit_error(who, exc, changes) from None
        if changes and isinstance(exc, Exception):
            raise AdapterIntegrityError(
                f"{who}: raised {type(exc).__name__}; changed core state ({', '.join(changes)})") from exc
        raise
    _adapter_cache[key] = module
    _adapter_labels[module_name] = who
    return module


def adapters(repo_root: Path) -> list[ModuleType]:
    """Every registered adapter, in `HARNESSES` order (tune/validate only)."""
    return [load_adapter(repo_root, name) for name in HARNESSES]


def call_adapter(module: ModuleType, attr: str, *args: Any, **kwargs: Any) -> Any:
    """Call an adapter function and verify core integrity afterwards."""
    who = _adapter_labels.get(module.__name__, module.__name__)
    snap = core_integrity_snapshot()
    try:
        result = getattr(module, attr)(*args, **kwargs)
    except SystemExit as exc:
        changes = _integrity_changes(snap)
        if changes:
            _restore(snap)
        raise _exit_error(who, exc, changes) from None
    except BaseException:
        _checked(snap, who)
        raise
    _checked(snap, who)
    return result


def clear_adapter_cache() -> None:
    """Forget loaded adapters (tests)."""
    for module_name in list(_adapter_labels):
        sys.modules.pop(module_name, None)
    _adapter_cache.clear()
    _adapter_labels.clear()


# ---------------------------------------------------------------------------
# Harness suites in child processes (FR-20, BR-13d, advisory L-a)
# ---------------------------------------------------------------------------
def _text(data: Any) -> str:
    if data is None:
        return ""
    return data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill a timed-out suite and, on POSIX, every process in its session/process group."""
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()


def _communicate(proc: subprocess.Popen, timeout: int) -> tuple[Any, Any, bool]:
    """`(stdout, stderr, timed_out)` of a suite; never leaves the suite's process tree running.

    Any interruption (incl. KeyboardInterrupt: the suite has its own session, so Ctrl-C reaches only
    this process) kills the tree and re-raises. After a timeout kill, output is drained for at most
    `SUITE_DRAIN_SECONDS`; a descendant that escaped the group and holds the pipe cannot stall us.
    """
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return stdout, stderr, False
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=SUITE_DRAIN_SECONDS)
        except subprocess.TimeoutExpired as exc:
            stdout, stderr = exc.stdout, exc.stderr  # partial output
        return stdout, stderr, True
    except BaseException:
        _kill_tree(proc)
        raise


def run_harness_suites(root: Path, timeout: int = SUITE_TIMEOUT_SECONDS) -> list[SuiteResult]:
    """Run each `<root>/harnesses/<h>/tests/` with `unittest discover` in a child process.

    A harness dir that does not exist, or holds no Python code yet, is skipped (no-op). A harness
    with Python code but no `tests/` dir fails, and unittest exit 5 (no tests ran) fails (L-a).
    Harness code is never imported in this process. On POSIX each suite runs in its own session and
    a timeout or an interrupt (e.g. Ctrl-C) kills the whole process group (no orphaned grandchildren).
    """
    root = Path(root)
    results: list[SuiteResult] = []
    for name in HARNESSES:
        hdir = root / "harnesses" / name
        if not hdir.is_dir():
            continue
        rel = f"harnesses/{name}/tests"
        if not (hdir / "tests").is_dir():
            if any(hdir.rglob("*.py")):
                results.append(SuiteResult(name, (), None,
                                           f"{rel}/ is missing: a harness with Python code must ship its own test suite"))
            continue
        argv = (sys.executable, "-m", "unittest", "discover", "-s", rel, "-t", rel, "-v")
        session = {"start_new_session": True} if os.name == "posix" else {}
        with subprocess.Popen(list(argv), cwd=str(root), shell=False, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **session) as proc:
            stdout, stderr, timed_out = _communicate(proc, timeout)
            if timed_out:
                output = f"harness suite timed out after {timeout}s\n{_text(stdout)}{_text(stderr)}"
                results.append(SuiteResult(name, argv, None, output))
                continue
        output = _text(stdout) + _text(stderr)
        if proc.returncode == 5:
            output += "\nno tests ran (unittest exit 5 counts as a failure)"
        results.append(SuiteResult(name, argv, proc.returncode, output))
    return results
