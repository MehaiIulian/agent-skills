#!/usr/bin/env python3
"""Per-project AI-DLC agent and skill tuning.

A project can override parts of the global `config/config.json` by storing a sparse
`<project>/.aidlc/tuning.json` (a sibling of the volume `profile.json`). Only the fields a
project sets are stored; every other field follows the global config, so later global
changes still reach the project. A list field that is set (tools, skills, custom
instructions, skill allow-list) is stored whole and replaces the global list.

Sections (all optional):
  agents.<name>    enabled, model, tools, skills, custom_instructions,
                   can_spawn_subagents, max_subagents (agent must exist globally)
  orchestration    the limits `tune.py set-orchestration` manages, minus the locked
                   verification settings (those stay global-only)
  skills           skill allow-list (absent/null = every repo skill)
  set_by, updated_at, history (capped at HISTORY_CAP)

Volume (`profile.json`) keeps owning mode, default depth and security-audit scope. Tuning
cannot weaken verification: orchestrator/verifier stay enabled, read-only roles cannot
gain write- or spawn-class tools (D16), and the locked orchestration keys cannot be overridden.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from _frontmatter import VALID_ANTIGRAVITY_TOOLS_SET, VALID_MODELS, VALID_MODELS_SET, discover_skills

TUNING_FILE = "tuning.json"
HISTORY_CAP = 50  # tuning.json keeps the last N changes
TUNING_VERSION = 1

TOP_LEVEL_KEYS = ("version", "agents", "orchestration", "skills", "set_by", "updated_at", "history")
AGENT_FIELDS = (
    "enabled",
    "model",
    "tools",
    "skills",
    "custom_instructions",
    "can_spawn_subagents",
    "max_subagents",
)
# D4: Antigravity-only runtime fields live in the Antigravity overlay, never in config or tuning.
RUNTIME_AGENT_FIELDS = ("commandExecutionPolicy", "inheritMcp", "inheritCustomizations")
RUNTIME_OVERLAY_POINTER = "harnesses/antigravity/overlay.json agent_runtime"


def runtime_fields_error(where: str, name: str, fields: Any) -> str:
    """The single D4 error for Antigravity runtime fields set outside the Antigravity overlay."""
    return (
        f"{where}: {', '.join(sorted(fields))} moved to {RUNTIME_OVERLAY_POINTER} "
        f"(agents.{name}; D4) and cannot be set here."
    )


LOCKED_ORCHESTRATION_KEYS = (
    "require_verifier_for_code_changes",
    "require_security_audit_for_sensitive_changes",
    "require_traceability_for_operation",
    "fast_track_conductor_may_author",
)
ALWAYS_ENABLED_AGENTS = ("orchestrator", "verifier")
READ_ONLY_AGENTS = ("researcher", "verifier", "security")
WRITE_TOOLS = ("edit_file", "write_file")
# D16: read-only roles never get spawn-class canonical tools either (BR-6), globally or per project.
SPAWN_TOOLS = ("define_subagent", "invoke_subagent", "run_workflow")
READ_ONLY_LOCKED_TOOLS = WRITE_TOOLS + SPAWN_TOOLS

# Same choices/ranges as `tune.py set-orchestration`.
_INT_RANGES: dict[str, tuple[int, int]] = {
    "max_nesting_depth": (1, 5),
    "max_parallel_subagents": (1, 12),
    "max_review_rounds": (1, 10),
    "context_rotation_threshold_pct": (20, 90),
    "max_steps_before_handoff": (5, 100),
}
_CHOICES: dict[str, tuple[str, ...]] = {
    "protocol": ("hybrid", "subagents", "swarm", "workflow"),
    "default_dynamic_subagent_model": VALID_MODELS,
    "workspace_isolation_for_parallel_authors": ("share", "branch"),
}
_BOOL_KEYS = ("allow_dynamic_subagents", "fresh_subagent_per_unit")
ORCHESTRATION_KEYS = (*_INT_RANGES, *_CHOICES, *_BOOL_KEYS)
MAX_SUBAGENTS_RANGE = (0, 12)


class TuningError(ValueError):
    """Raised when a project tuning file is unreadable or invalid."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors: list[str] = list(errors or [])


def tuning_path(project: Path) -> Path:
    return project / ".aidlc" / TUNING_FILE


def path_present(path: Path) -> bool:
    """True when anything (even a broken symlink) exists at `path`, False when nothing does.

    Unlike Path.exists(), an lstat failure other than "no such file" / "not a directory"
    (e.g. an untraversable parent) raises TuningError instead of reading as absent.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise TuningError(f"{path} could not be checked ({exc}).") from exc
    return True


def tuning_present(project: Path) -> bool:
    """True when `<project>/.aidlc/tuning.json` exists in any form; TuningError if uncheckable."""
    return path_present(tuning_path(project))


def load_tuning(project: Path) -> dict[str, Any] | None:
    """Return the project tuning, or None when the project has no tuning file.

    None only when nothing exists at the path (not even a symlink). A directory, a broken
    symlink, an unreadable or non-UTF-8 file, or anything that is not a JSON object raises
    TuningError, so a damaged tuning is never silently treated as "untuned". So does a path
    that cannot be checked at all (e.g. an untraversable `.aidlc`).
    """
    path = tuning_path(project)
    if not path_present(path):
        return None
    if not path.is_file():
        raise TuningError(f"{path} is not a readable regular file.")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise TuningError(f"{path} could not be read ({exc}).") from exc
    except UnicodeDecodeError as exc:
        raise TuningError(f"{path} is not valid UTF-8 JSON ({exc}).") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TuningError(f"{path} is not valid JSON ({exc}).") from exc
    except RecursionError as exc:
        raise TuningError(f"{path} is not valid JSON (too deeply nested).") from exc
    if not isinstance(data, dict):
        raise TuningError(f"{path} must contain a JSON object.")
    return data


# --- validation ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _validate_agent_field(where: str, field: str, value: Any, known_skills: set[str]) -> list[str]:
    if field in ("enabled", "can_spawn_subagents"):
        return [] if isinstance(value, bool) else [f"{where}.{field} must be boolean."]
    if field == "model":
        if not isinstance(value, str) or value not in VALID_MODELS_SET:
            return [f"{where}.model {value!r} is not a valid model ({', '.join(VALID_MODELS)})."]
        return []
    if field == "max_subagents":
        lo, hi = MAX_SUBAGENTS_RANGE
        if not _is_int(value) or not lo <= value <= hi:
            return [f"{where}.max_subagents must be an integer {lo}-{hi}."]
        return []
    if not _is_str_list(value):
        return [f"{where}.{field} must be a list of strings."]
    if field == "tools":
        unknown = [t for t in value if t not in VALID_ANTIGRAVITY_TOOLS_SET]
        return [f"{where}.tools has unknown tool(s): {', '.join(unknown)}."] if unknown else []
    if field == "skills":
        unknown = [s for s in value if s not in known_skills]
        return [f"{where}.skills has unknown skill(s): {', '.join(unknown)}."] if unknown else []
    return []  # custom_instructions: any list of strings


def _validate_agents(agents: Any, cfg: dict[str, Any], known_skills: set[str]) -> list[str]:
    if not isinstance(agents, dict):
        return ["agents must be an object keyed by agent name."]
    errors: list[str] = []
    global_agents = cfg.get("agents") or {}
    for name, override in agents.items():
        where = f"agents.{name}"
        if name not in global_agents:
            errors.append(f"{where}: unknown agent '{name}' (not in config/config.json).")
            continue
        if not isinstance(override, dict):
            errors.append(f"{where} must be an object.")
            continue
        runtime = set(override) & set(RUNTIME_AGENT_FIELDS)
        if runtime:
            errors.append(runtime_fields_error(where, name, runtime))
        unknown = sorted(set(override) - set(AGENT_FIELDS) - runtime)
        if unknown:
            errors.append(
                f"{where} has unknown or non-tunable field(s): {', '.join(unknown)} "
                f"(allowed: {', '.join(AGENT_FIELDS)})."
            )
        for field in AGENT_FIELDS:
            if field in override:
                errors.extend(_validate_agent_field(where, field, override[field], known_skills))
        if name in ALWAYS_ENABLED_AGENTS and override.get("enabled") is False:
            errors.append(f"{where}.enabled: '{name}' cannot be disabled per project (locked, global-only).")
    return errors


def _validate_orchestration(orch: Any) -> list[str]:
    if not isinstance(orch, dict):
        return ["orchestration must be an object."]
    errors: list[str] = []
    for key, value in orch.items():
        where = f"orchestration.{key}"
        if key in LOCKED_ORCHESTRATION_KEYS:
            errors.append(f"{where} is locked (global-only) and cannot be overridden per project.")
        elif key in _INT_RANGES:
            lo, hi = _INT_RANGES[key]
            if not _is_int(value) or not lo <= value <= hi:
                errors.append(f"{where} must be an integer {lo}-{hi}.")
        elif key in _CHOICES:
            if not isinstance(value, str) or value not in _CHOICES[key]:
                errors.append(f"{where} must be one of: {', '.join(_CHOICES[key])}.")
        elif key in _BOOL_KEYS:
            if not isinstance(value, bool):
                errors.append(f"{where} must be boolean.")
        else:
            errors.append(
                f"{where}: unknown or non-tunable orchestration key (allowed: {', '.join(ORCHESTRATION_KEYS)})."
            )
    return errors


def _validate_metadata(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if "version" in data and (not _is_int(data["version"]) or data["version"] != TUNING_VERSION):
        errors.append(f"version must be {TUNING_VERSION}.")
    for key in ("set_by", "updated_at"):
        if key in data and not isinstance(data[key], str):
            errors.append(f"{key} must be a string.")
    if "history" in data and not isinstance(data["history"], list):
        errors.append("history must be a list.")
    return errors


def _effective_agent(name: str, cfg: dict[str, Any], agents: dict[str, Any]) -> dict[str, Any]:
    spec = dict((cfg.get("agents") or {}).get(name) or {})
    override = agents.get(name)
    if isinstance(override, dict):
        spec.update({k: v for k, v in override.items() if k in AGENT_FIELDS})
    return spec


def _read_only_error(name: str, tools: list[Any]) -> str | None:
    """BR-4/D16: the error for a read-only role holding write- or spawn-class tools, else None."""
    if name not in READ_ONLY_AGENTS:
        return None
    gained = [t for t in READ_ONLY_LOCKED_TOOLS if t in tools]
    if not gained:
        return None
    return (f"agents.{name}: read-only role cannot have {', '.join(gained)} "
            "(read-only roles never get write- or spawn-class tools, globally or per project).")


def read_only_violations(cfg: dict[str, Any]) -> list[str]:
    """BR-4/D16 on the global config alone: read-only roles with write- or spawn-class tools."""
    errors: list[str] = []
    for name, spec in (cfg.get("agents") or {}).items():
        tools = spec.get("tools") if isinstance(spec, dict) and _is_str_list(spec.get("tools")) else []
        error = _read_only_error(name, tools)
        if error:
            errors.append(error)
    return errors


def _validate_effective_agents(data: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    """BR-4 read-only tools and BR-5 allow-list coverage, checked on effective agent specs."""
    agents = data.get("agents") if isinstance(data.get("agents"), dict) else {}
    allow = data.get("skills")
    allow_set = set(allow) if _is_str_list(allow) else None
    errors: list[str] = []
    for name in cfg.get("agents") or {}:
        spec = _effective_agent(name, cfg, agents)
        tools = spec.get("tools") if _is_str_list(spec.get("tools")) else []
        error = _read_only_error(name, tools)
        if error:
            errors.append(error)
        if allow_set is None or spec.get("enabled", True) is False:
            continue
        skills = spec.get("skills") if _is_str_list(spec.get("skills")) else []
        missing = [s for s in skills if s not in allow_set]
        if missing:
            errors.append(
                f"skills: allow-list is missing {', '.join(missing)} bound to enabled agent '{name}' "
                "(add the skill, drop it from the agent, or disable the agent)."
            )
    return errors


def validate_tuning(data: dict[str, Any], cfg: dict[str, Any], known_skills: set[str]) -> list[str]:
    """Return every readable problem with `data` (empty list = valid). Never mutates inputs."""
    if not isinstance(data, dict):
        return ["tuning must be a JSON object."]
    errors: list[str] = []
    unknown = sorted(set(data) - set(TOP_LEVEL_KEYS))
    if unknown:
        errors.append(f"unknown top-level key(s): {', '.join(unknown)} (allowed: {', '.join(TOP_LEVEL_KEYS)}).")
    errors.extend(_validate_metadata(data))
    if "agents" in data:
        errors.extend(_validate_agents(data["agents"], cfg, known_skills))
    if "orchestration" in data:
        errors.extend(_validate_orchestration(data["orchestration"]))
    allow = data.get("skills")
    if allow is not None:
        if not _is_str_list(allow):
            errors.append("skills must be null or a list of skill names.")
        else:
            unknown_skills = [s for s in allow if s not in known_skills]
            if unknown_skills:
                errors.append(f"skills has unknown skill(s): {', '.join(unknown_skills)}.")
    errors.extend(_validate_effective_agents(data, cfg))
    return errors


# --- merge & queries ----------------------------------------------------------------------


def _restore_global_field(target: dict[str, Any], global_spec: dict[str, Any], field: str) -> None:
    """Put the global value of `field` back on `target` (or drop it when the global has none)."""
    if field in global_spec:
        target[field] = copy.deepcopy(global_spec[field])
    else:
        target.pop(field, None)


def _apply_agent_locks(name: str, target: dict[str, Any], override: dict[str, Any], cfg: dict[str, Any]) -> None:
    """Undo BR-4-locked parts of `override` on the merged agent spec `target` (in place).

    Type-robust for callers that skip validation: an always-enabled agent keeps its global
    `enabled` unless the override is exactly True, and a read-only role keeps its global
    tools unless the override is a list of strings (which then loses the write tools).
    """
    global_spec = cfg["agents"][name]
    if name in ALWAYS_ENABLED_AGENTS and "enabled" in override and override["enabled"] is not True:
        _restore_global_field(target, global_spec, "enabled")
    if name in READ_ONLY_AGENTS and "tools" in override:
        if _is_str_list(override["tools"]):
            target["tools"] = [t for t in target["tools"] if t not in READ_ONLY_LOCKED_TOOLS]
        else:
            _restore_global_field(target, global_spec, "tools")


def effective_config(cfg: dict[str, Any], tuning: dict[str, Any] | None) -> dict[str, Any]:
    """Deep copy of `cfg` with tuning applied to `agents` and `orchestration` only.

    Only allowed fields are applied (locked keys, unknown agents/fields are ignored here;
    `validate_tuning` reports them). List fields replace the global list. Never mutates inputs.

    BR-4 locks are enforced here too, on what the tuning supplies (an untuned or empty
    tuning still returns `cfg` unchanged): `enabled: false` is ignored for orchestrator and
    verifier, and write- and spawn-class tools (`READ_ONLY_LOCKED_TOOLS`) are dropped from tool lists the tuning sets for
    researcher, verifier and security. `validate_tuning` still reports these as errors.
    """
    out = copy.deepcopy(cfg)
    if not tuning:
        return out
    agents = tuning.get("agents")
    if isinstance(agents, dict):
        for name, override in agents.items():
            target = (out.get("agents") or {}).get(name)
            if not isinstance(target, dict) or not isinstance(override, dict):
                continue
            for field in AGENT_FIELDS:
                if field in override:
                    target[field] = copy.deepcopy(override[field])
            _apply_agent_locks(name, target, override, cfg)
    orch = tuning.get("orchestration")
    if isinstance(orch, dict) and isinstance(out.get("orchestration"), dict):
        for key in ORCHESTRATION_KEYS:
            if key in orch:
                out["orchestration"][key] = copy.deepcopy(orch[key])
    return out


def effective_skills(tuning: dict[str, Any] | None, known_skills: set[str]) -> list[str]:
    """Sorted skill names the project installs: the allow-list (known names only), else all."""
    allow = (tuning or {}).get("skills")
    if not isinstance(allow, list):
        return sorted(known_skills)
    return sorted({s for s in allow if isinstance(s, str) and s in known_skills})


def overridden_fields(tuning: dict[str, Any] | None) -> dict[str, set[str]]:
    """Map of overridden sections: {"agents.<name>": fields, "orchestration": keys, "skills": names}."""
    out: dict[str, set[str]] = {}
    if not tuning:
        return out
    agents = tuning.get("agents")
    if isinstance(agents, dict):
        for name, override in agents.items():
            if isinstance(override, dict) and override:
                out[f"agents.{name}"] = set(override)
    orch = tuning.get("orchestration")
    if isinstance(orch, dict) and orch:
        out["orchestration"] = set(orch)
    allow = tuning.get("skills")
    if isinstance(allow, list):
        out["skills"] = {s for s in allow if isinstance(s, str)}
    return out


# --- persistence --------------------------------------------------------------------------


def _existing_history(path: Path) -> list[dict[str, Any]]:
    """Best-effort read of the current history so a rewrite keeps it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    history = data.get("history") if isinstance(data, dict) else None
    return [h for h in history if isinstance(h, dict)] if isinstance(history, list) else []


def _check_shape(data: Any) -> None:
    """Raise TuningError when `data` cannot be stored as a tuning document."""
    if not isinstance(data, dict):
        raise TuningError("tuning must be a JSON object.")
    errors: list[str] = []
    agents = data.get("agents")
    if agents is not None:
        if not isinstance(agents, dict):
            errors.append("agents must be an object keyed by agent name.")
        else:
            bad = [name for name, override in agents.items() if not isinstance(override, dict)]
            errors.extend(f"agents.{name} must be an object." for name in bad)
    orch = data.get("orchestration")
    if orch is not None and not isinstance(orch, dict):
        errors.append("orchestration must be an object.")
    allow = data.get("skills")
    if allow is not None and not _is_str_list(allow):
        errors.append("skills must be null or a list of skill names.")
    if errors:
        raise TuningError("tuning is malformed: " + "; ".join(errors), errors)


def write_tuning(project: Path, data: dict[str, Any], set_by: str, change: str) -> dict[str, Any]:
    """Atomically store the sparse overrides in `data`, appending a capped history entry.

    Callers validate first (`validate_tuning`); structurally malformed sections (agents or
    orchestration not an object, an agent entry not an object, skills not null or a list of
    strings) raise TuningError before anything is written. A null section counts as absent.
    Empty sections are dropped; history comes from the file on disk. Returns the stored document.
    """
    _check_shape(data)
    path = tuning_path(project)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    history = _existing_history(path)
    history.append({"change": change, "set_by": set_by, "at": now})
    stored: dict[str, Any] = {"version": TUNING_VERSION}
    agents = data.get("agents")
    if isinstance(agents, dict):
        sparse = {name: copy.deepcopy(o) for name, o in agents.items() if o}
        if sparse:
            stored["agents"] = sparse
    if data.get("orchestration"):
        stored["orchestration"] = copy.deepcopy(data["orchestration"])
    if data.get("skills") is not None:
        stored["skills"] = copy.deepcopy(data["skills"])
    stored.update({"set_by": set_by, "updated_at": now, "history": history[-HISTORY_CAP:]})

    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique temp file in the same directory (same filesystem, so the rename is atomic and
    # concurrent writers never share a temp name); removed on any failure.
    fd, tmp_name = tempfile.mkstemp(prefix=f".{TUNING_FILE}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(stored, indent=2) + "\n")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return stored


# --- snapshot & summary -------------------------------------------------------------------


def tuning_digest(tuning: dict[str, Any] | None) -> str | None:
    """sha256 hex of the canonical JSON of agents/orchestration/skills (metadata excluded).

    Canonical form: empty agent entries and empty/null sections are dropped, and a string
    skill allow-list is sorted and de-duplicated (an empty allow-list stays distinct from null).
    """
    if tuning is None:
        return None
    agents = tuning.get("agents") or {}
    if isinstance(agents, dict):
        agents = {name: o for name, o in agents.items() if not (isinstance(o, dict) and not o)}
    allow = tuning.get("skills")
    if _is_str_list(allow):
        allow = sorted(set(allow))
    payload = {
        "agents": agents,
        "orchestration": tuning.get("orchestration") or {},
        "skills": allow,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _fmt_value(value: Any) -> str:
    return json.dumps(value) if isinstance(value, bool) else str(value)


def describe_tuning(tuning: dict[str, Any] | None) -> str:
    """One-line summary for the CLI, state and hook ('' when the project has no tuning).

    Never raises for any JSON value (the hook calls it on unvalidated data): a non-object
    tuning is reported as invalid, malformed sections are skipped, and only string skill
    names are counted.
    """
    if tuning is None:
        return ""
    if not isinstance(tuning, dict):
        return "Project tuning: invalid (not a JSON object)"
    parts: list[str] = []
    agents = tuning.get("agents") if isinstance(tuning.get("agents"), dict) else {}
    named = [
        f"{name} off" if override.get("enabled") is False else str(name)
        for name, override in sorted(agents.items(), key=lambda item: str(item[0]))
        if isinstance(override, dict) and override
    ]
    if named:
        parts.append(f"{len(named)} agent override(s) ({', '.join(named)})")
    orch = tuning.get("orchestration") if isinstance(tuning.get("orchestration"), dict) else {}
    if orch:
        parts.append(
            "orchestration "
            + " ".join(f"{k}={_fmt_value(v)}" for k, v in sorted(orch.items(), key=lambda item: str(item[0])))
        )
    allow = tuning.get("skills")
    if isinstance(allow, list):
        count = len({s for s in allow if isinstance(s, str)})
        parts.append(f"{count} skill{'' if count == 1 else 's'} allowed")
    return "Project tuning: " + (", ".join(parts) if parts else "no overrides")


def load_effective(project: Path, cfg: dict[str, Any], repo_root: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Load + validate the project's tuning and merge it: (effective_cfg, tuning_or_None).

    Raises TuningError (with `.errors`) when the file is malformed or invalid.
    """
    tuning = load_tuning(project)
    if tuning is None:
        return effective_config(cfg, None), None
    errors = validate_tuning(tuning, cfg, discover_skills(repo_root))
    if errors:
        raise TuningError(f"{tuning_path(project)} is invalid: " + "; ".join(errors), errors)
    return effective_config(cfg, tuning), tuning
