#!/usr/bin/env python3
"""Append-only, hash-chained AI-DLC audit trail (`.aidlc/audit/audit.jsonl`).

Every state mutation appends one JSON line. Each entry stores the SHA-256 of the
previous entry (`prev_hash`) and its own canonical hash (`hash`), so editing,
reordering or deleting any line breaks the chain. The latest hash is mirrored
into `state.json["audit_head"]`, so truncating the tail is detected as well.

Callers must hold the `.aidlc` state lock while appending.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
AUDIT_DIRNAME = "audit"
AUDIT_FILENAME = "audit.jsonl"


def audit_path(aidlc_dir: Path) -> Path:
    return aidlc_dir / AUDIT_DIRNAME / AUDIT_FILENAME


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def entry_hash(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return sha256_hex(canonical(body))


def os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # pragma: no cover - platform dependent
        return os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"


def read_entries(aidlc_dir: Path) -> list[dict[str, Any]]:
    p = audit_path(aidlc_dir)
    if not p.is_file():
        return []
    entries: list[dict[str, Any]] = []
    # Not splitlines(): it also splits at U+2028, U+2029 and U+0085, which canonical() writes unescaped.
    for lineno, line in enumerate(p.read_bytes().split(b"\n"), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line.decode("utf-8"))
            if not isinstance(entry, dict) or not isinstance(entry.get("data"), dict) or "_corrupt" in entry:
                raise ValueError("not an audit entry")
            entry_hash(entry)  # raises on a lone surrogate, which verify_chain() could not hash either
        except (ValueError, RecursionError) as exc:
            entry = {"_corrupt": True, "_line": lineno, "_error": str(exc)}
        entries.append(entry)
    return entries


def run_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entries of the current run: from the last `init` on, or all of them if there is none."""
    for idx in range(len(entries) - 1, -1, -1):
        if entries[idx].get("event") == "init":
            return entries[idx:]
    return entries


def open_rollback_data(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Data of the current run's last `rollback` event if no later `ack_rollback` names it, else {}."""
    opened: dict[str, Any] = {}
    for entry in run_entries(entries):
        data = entry.get("data") or {}
        if entry.get("event") == "rollback":
            opened = data
        elif entry.get("event") == "ack_rollback" and data.get("id") == opened.get("id"):
            opened = {}
    return opened


def open_rollback(entries: list[dict[str, Any]]) -> str | None:
    """ID of the rollback that still waits for its review, else None."""
    return open_rollback_data(entries).get("id")


def last_hash(aidlc_dir: Path) -> str:
    entries = read_entries(aidlc_dir)
    if not entries:
        return GENESIS_HASH
    return str(entries[-1].get("hash", GENESIS_HASH))


def append_event(
    aidlc_dir: Path,
    event: str,
    data: dict[str, Any] | None = None,
    *,
    actor: str = "",
    phase: str | None = None,
) -> dict[str, Any]:
    """Append one chained entry. Returns the full entry including `hash`."""
    entries = read_entries(aidlc_dir)
    prev = str(entries[-1].get("hash", GENESIS_HASH)) if entries else GENESIS_HASH
    entry: dict[str, Any] = {
        "seq": len(entries) + 1,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": event,
        "actor": actor or "cli",
        "os_user": os_user(),
        "phase": phase,
        "data": data or {},
        "prev_hash": prev,
    }
    entry["hash"] = entry_hash(entry)
    p = audit_path(aidlc_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    before = p.read_bytes() if p.is_file() else b""
    separator = "\n" if before and not before.endswith(b"\n") else ""
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(separator + canonical(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return entry


def verify_chain(aidlc_dir: Path, expected_head: str | None = None) -> list[str]:
    """Return a list of integrity errors (empty list means the chain is intact)."""
    errors: list[str] = []
    entries = read_entries(aidlc_dir)
    prev = GENESIS_HASH
    for idx, entry in enumerate(entries, start=1):
        if entry.get("_corrupt"):
            errors.append(f"line {entry['_line']}: corrupt entry ({entry['_error']})")
            prev = "<corrupt>"
            continue
        if entry.get("seq") != idx:
            errors.append(f"line {idx}: seq={entry.get('seq')!r}, expected {idx} (entry removed or reordered)")
        if entry.get("prev_hash") != prev:
            errors.append(f"line {idx}: prev_hash mismatch (chain broken before seq {entry.get('seq')})")
        actual = entry_hash(entry)
        if entry.get("hash") != actual:
            errors.append(f"line {idx}: hash mismatch (entry seq {entry.get('seq')} was modified)")
        prev = str(entry.get("hash"))
    if expected_head is not None:
        head = prev if entries else GENESIS_HASH
        if head != expected_head:
            errors.append(
                "audit head mismatch: state.json audit_head does not match the last log entry "
                "(log truncated, replaced, or state.json edited by hand)"
            )
    return errors
