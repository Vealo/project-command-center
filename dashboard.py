"""Project dashboard state: the builtin ``git`` and ``gates`` blocks, plus a local cache.

The dashboard is a page section on ``ProjectDetailPage``. This module is the half that turns the
data the plugin already has into blocks; it reads no manifest and runs no script:

  * ``git`` comes from the existing ``/repo`` payload (branch, short HEAD, dirty counts,
    ahead/behind). A folder outside a git work tree has no ``git`` block.
  * ``gates`` comes from ``<folder>/.hermes/gates.json`` (JSON, at most 32 KiB), written by a
    project's verify script or an agent: ``{"verify": {"status", "exit_code", "summary", "at"},
    "migrations": {...}}``. No file, a broken file or a file with no valid gate has no ``gates``
    block: no input data, no block.

The cache lives in ``<hermes home>/plugin-data/project-command-center/dashboard/<project_id>.json``
and is written atomically (temp file beside the target, then ``os.replace``) under a per-project
lock file in the same directory. Nothing is written inside a project folder, and ``state.db`` is
never touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

try:  # POSIX only; tests and Linux desktop both have it
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback keeps the in-process lock
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

PLUGIN_NAME = "project-command-center"
DASHBOARD_DIR = "dashboard"
CACHE_VERSION = 1
MAX_GATES_BYTES = 32 * 1024
GATES_REL = (".hermes", "gates.json")
GATES_ORDER = ("verify", "migrations")
GATES_STATUSES = ("ok", "fail")
BLOCK_PRIORITY = 100

# A project id names one cache file, so it is kept to the shape the Desktop syncs (``p_...``): no
# separators, no leading dot, no traversal. Anything else is refused before it reaches a path.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_LOCK = threading.Lock()


def _data_dir() -> Path:
    """``<hermes home>/plugin-data/project-command-center`` through the published storage helper.

    The import is lazy and optional, the same rule ``providers.py`` follows: this module is also
    loaded by path from a test where the Hermes tree may not be importable.
    """
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:  # no Hermes tree on this interpreter: the same layout from the environment
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        return home / "plugin-data" / PLUGIN_NAME
    try:
        return plugin_data_dir(PLUGIN_NAME)
    except Exception:  # a deleted profile: report, never raise from a dashboard read
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        return home / "plugin-data" / PLUGIN_NAME


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# --- Cache -------------------------------------------------------------------


def cache_path(project_id: str) -> Path:
    """The one cache file for a project: ``<plugin-data>/dashboard/<project_id>.json``."""
    pid = str(project_id or "").strip()
    if not _PROJECT_ID_RE.fullmatch(pid):
        raise ValueError(f"invalid project id: {project_id!r}")
    return _data_dir() / DASHBOARD_DIR / f"{pid}.json"


@contextmanager
def _cache_lock(project_id: str) -> Iterator[None]:
    """One process lock plus a ``flock`` on a lock file beside the cache, never in the project."""
    path = cache_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = None
    with _LOCK:
        try:
            if fcntl is not None:
                handle = open(path.with_name(f".{path.name}.lock"), "a+", encoding="utf-8")
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if handle is not None:
                if fcntl is not None:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                handle.close()


def _read_cache_file(path: Path) -> Optional[dict[str, Any]]:
    try:
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def load_cache(project_id: str) -> Optional[dict[str, Any]]:
    """The cached dashboard for *project_id*, or ``None`` when missing or unreadable."""
    try:
        path = cache_path(project_id)
    except ValueError:
        return None
    try:
        with _cache_lock(project_id):
            return _read_cache_file(path)
    except OSError:
        return None


def save_cache(project_id: str, data: dict[str, Any]) -> Path:
    """Atomically write the dashboard cache: temp file beside the target, fsync, ``os.replace``.

    The project folder is never touched; only the plugin data directory holds the temp file and
    the lock file. A failure removes the temp file and leaves the previous cache in place.
    """
    if not isinstance(data, dict):
        raise ValueError("dashboard cache must be a JSON object")
    path = cache_path(project_id)
    payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with _cache_lock(project_id):
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        try:
            with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise
    return path


# --- Gates file --------------------------------------------------------------


def gates_path(folder: Any) -> Path:
    return Path(folder).expanduser() / GATES_REL[0] / GATES_REL[1]


def _gates_digest(folder: Any) -> str:
    """Last line of identification for the gates block: mtime plus size of the source file."""
    try:
        stat = gates_path(folder).stat()
    except OSError:
        return ""
    return hashlib.sha1(f"{stat.st_mtime_ns}:{stat.st_size}".encode("utf-8")).hexdigest()


def gates_from_file(folder: Any) -> Optional[dict[str, dict[str, Any]]]:
    """Read and validate ``<folder>/.hermes/gates.json``; ``None`` when absent or unusable.

    Only a file that actually resolves inside the project folder is read, at most 32 KiB. Each
    known gate (``verify``, ``migrations``) must be an object whose ``status`` is ``ok`` or
    ``fail``; a file with no valid gate is ``None`` so the block is not built.
    """
    try:
        root = Path(folder).expanduser().resolve(strict=True)
        target = gates_path(root)
        if not target.is_file():
            return None
        resolved = target.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if root not in resolved.parents:
        return None
    try:
        if resolved.stat().st_size > MAX_GATES_BYTES:
            return None
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(raw, dict):
        return None

    gates: dict[str, dict[str, Any]] = {}
    for name in GATES_ORDER:
        entry = raw.get(name)
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "").strip().lower()
        if status not in GATES_STATUSES:
            continue
        gate: dict[str, Any] = {"status": status}
        exit_code = entry.get("exit_code")
        if isinstance(exit_code, int) and not isinstance(exit_code, bool):
            gate["exit_code"] = exit_code
        summary = entry.get("summary")
        if isinstance(summary, str) and summary.strip():
            gate["summary"] = summary.strip()[:200]
        at = entry.get("at")
        if isinstance(at, str) and at.strip():
            gate["at"] = at.strip()[:64]
        gates[name] = gate
    return gates or None


# --- Blocks ------------------------------------------------------------------


def _git_items(repo: dict[str, Any]) -> list[dict[str, Any]]:
    branch = str(repo.get("branch") or "")
    head = str(repo.get("head") or "")
    dirty = repo.get("dirty") if isinstance(repo.get("dirty"), dict) else {}
    count = _int(dirty.get("count"))
    staged = _int(dirty.get("staged"))
    unstaged = _int(dirty.get("unstaged"))
    untracked = _int(dirty.get("untracked"))
    ahead = _int(repo.get("ahead"))
    behind = _int(repo.get("behind"))
    branch_item: dict[str, Any] = {"label": "Branch", "value": branch or "—", "tone": "neutral"}
    if repo.get("detached"):
        branch_item["hint"] = "detached HEAD"
    return [
        branch_item,
        {"label": "HEAD", "value": head or "—", "tone": "neutral"},
        {"label": "Dirty", "value": f"{count} changed" if count else "clean",
         "tone": "warn" if count else "ok",
         "hint": f"staged {staged} · unstaged {unstaged} · untracked {untracked}"},
        {"label": "Ahead / behind", "value": f"{ahead} ahead, {behind} behind", "tone": "neutral"},
    ]


def _git_digest(repo: dict[str, Any]) -> str:
    parts = [str(repo.get("head") or ""), str(repo.get("branch") or ""),
             json.dumps(repo.get("dirty") if isinstance(repo.get("dirty"), dict) else {},
                        sort_keys=True), str(repo.get("ahead")), str(repo.get("behind"))]
    return hashlib.sha1(":".join(parts).encode("utf-8")).hexdigest()


def _gates_items(gates: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name in GATES_ORDER:
        gate = gates.get(name)
        if not gate:
            continue
        if not isinstance(gate, dict):
            continue
        exit_code = gate.get("exit_code")
        value = f"EXIT={exit_code}" if isinstance(exit_code, int) else str(gate.get("status") or "").upper()
        item: dict[str, Any] = {"label": name, "value": value,
                                "tone": "ok" if gate.get("status") == "ok" else "bad"}
        if gate.get("summary"):
            item["hint"] = gate["summary"]
        items.append(item)
    return items


def _block(block_id: str, title: str, items: list[dict[str, Any]], *, digest: str,
           updated_at: str, duration_ms: int) -> dict[str, Any]:
    return {
        "id": block_id,
        "title": title,
        "kind": "metrics",
        "source": "builtin",
        "priority": BLOCK_PRIORITY,
        "status": "ok",
        "result": {"v": 1, "title": title, "kind": "metrics", "data": {"items": items},
                   "updated_at": updated_at},
        "updated_at": updated_at,
        "duration_ms": duration_ms,
        "error": None,
        "input_hash": digest,
    }


def builtin_blocks(project_id: str, folder: Any, repo: Any) -> list[dict[str, Any]]:
    """The builtin blocks with data: ``git`` from the ``/repo`` payload and ``gates`` from file.

    No data — a folder outside git, no ``.hermes/gates.json`` — means no block at all, so a
    project with neither answers an empty list and the page draws no section.
    """
    del project_id  # the id names the cache, not the block; kept in the signature for callers
    blocks: list[dict[str, Any]] = []
    if isinstance(repo, dict) and repo.get("ok") and repo.get("root"):
        started = time.monotonic()
        now = _now_iso()
        blocks.append(_block("git", "Git", _git_items(repo), digest=_git_digest(repo),
                             updated_at=now,
                             duration_ms=int((time.monotonic() - started) * 1000)))
    gates = gates_from_file(folder)
    if gates:
        started = time.monotonic()
        now = _now_iso()
        blocks.append(_block("gates", "Gates", _gates_items(gates),
                             digest=_gates_digest(folder), updated_at=now,
                             duration_ms=int((time.monotonic() - started) * 1000)))
    blocks.sort(key=lambda block: block["priority"])
    return blocks


def read_dashboard(project_id: str, folder: Any, repo: Any) -> dict[str, Any]:
    """Build the ``GET /dashboard`` answer and refresh the cache atomically.

    ``manifest.exists`` is always ``False`` in this slice: the manifest is a later feature and
    is not read here. A cache write failure is logged and never costs the caller its page.
    """
    now = _now_iso()
    path = str(Path(folder))
    blocks = builtin_blocks(project_id, folder, repo)
    cache = {
        "version": CACHE_VERSION,
        "project_id": project_id,
        "path": path,
        "manifest": {"exists": False},
        "blocks": {block["id"]: block for block in blocks},
        "runs": [],
        "fetched_at": now,
    }
    try:
        save_cache(project_id, cache)
    except (OSError, ValueError) as exc:
        log.warning("project-command-center: dashboard cache write failed for %s: %s", project_id, exc)
    return {"ok": True, "project_id": project_id, "path": path,
            "manifest": {"exists": False}, "blocks": blocks, "fetched_at": now}
