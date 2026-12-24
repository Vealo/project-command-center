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
import tomllib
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

MANIFEST_REL = ".hermes/dashboard.toml"
MAX_MANIFEST_BYTES = 32 * 1024
MANIFEST_VERSION = 1
MANIFEST_KINDS = ("metrics", "table", "list", "text", "markdown")
MANIFEST_SOURCES = ("script", "builtin", "skill")
DEFAULT_TTL = 3600
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 120
SOURCE_RANK = {"skill": 1, "builtin": 2, "script": 3}
_BLOCK_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")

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


# --- Manifest ----------------------------------------------------------------


def manifest_path(folder: Any) -> Path:
    return Path(folder).expanduser() / MANIFEST_REL


def _manifest_roots(folders: Any) -> list[Path]:
    if isinstance(folders, (str, os.PathLike)):
        return [Path(folders)]
    return [Path(folder) for folder in (folders or [])]


def _inside_root(target: Path, root: Path) -> bool:
    return target == root or root in target.parents


def _manifest_fail(result: dict[str, Any], message: str) -> dict[str, Any]:
    result.update(ok=False, code="bad_manifest", error=message, data=None)
    return result


def _validate_block(entry: dict[str, Any], index: int, refresh: dict[str, Any],
                    root: Path, warnings: list[str]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    known = ("id", "title", "kind", "source", "command", "skill", "priority", "ttl", "timeout")
    label = entry.get("id") if isinstance(entry.get("id"), str) else f"#{index}"
    for key in entry:
        if key not in known:
            warnings.append(f"block {label}: unknown field {key!r} ignored")
    block_id = entry.get("id")
    if not isinstance(block_id, str) or not _BLOCK_ID_RE.fullmatch(block_id):
        return None, f"blocks[{index}]: id must match [a-z0-9_-]{{1,32}}"
    source = entry.get("source")
    if not isinstance(source, str) or source not in MANIFEST_SOURCES:
        return None, f"block {block_id}: source must be one of script, builtin, skill"
    kind = entry.get("kind", "metrics")
    if not isinstance(kind, str) or kind not in MANIFEST_KINDS:
        return None, f"block {block_id}: unknown kind {kind!r}"
    title = entry.get("title", block_id)
    if not isinstance(title, str) or not title.strip():
        warnings.append(f"block {block_id}: title must be a non-empty string; using the id")
        title = block_id
    elif len(title) > 80:
        return None, f"block {block_id}: title is longer than 80 characters"
    priority = entry.get("priority", BLOCK_PRIORITY)
    if isinstance(priority, bool) or not isinstance(priority, int):
        warnings.append(f"block {block_id}: priority must be an integer; using {BLOCK_PRIORITY}")
        priority = BLOCK_PRIORITY
    ttl = entry.get("ttl", refresh["ttl"])
    if isinstance(ttl, bool) or not isinstance(ttl, int):
        warnings.append(f"block {block_id}: ttl must be an integer; using {refresh['ttl']}")
        ttl = refresh["ttl"]
    elif ttl <= 0:
        return None, f"block {block_id}: ttl must be greater than 0"
    timeout = entry.get("timeout", refresh["timeout"])
    if isinstance(timeout, bool) or not isinstance(timeout, int):
        warnings.append(f"block {block_id}: timeout must be an integer; using {refresh['timeout']}")
        timeout = refresh["timeout"]
    elif timeout <= 0:
        return None, f"block {block_id}: timeout must be greater than 0"
    elif timeout > MAX_TIMEOUT:
        return None, f"block {block_id}: timeout must be at most {MAX_TIMEOUT}"

    block: dict[str, Any] = {
        "id": block_id, "title": title, "kind": kind, "source": source,
        "priority": priority, "ttl": ttl, "timeout": timeout,
    }
    if source == "script":
        if "skill" in entry:
            warnings.append(f"block {block_id}: skill is ignored for a script block")
        command = entry.get("command")
        if (not isinstance(command, list) or not command
                or any(not isinstance(part, str) or "\x00" in part for part in command)
                or not command[0].strip()):
            return None, f"block {block_id}: script block needs a command array of strings"
        first = command[0].strip()
        if Path(first).is_absolute():
            return None, f"block {block_id}: command path {first!r} must be relative"
        try:
            target = (root / first).resolve()
        except (OSError, RuntimeError, ValueError):
            return None, f"block {block_id}: command path {first!r} cannot be resolved"
        if not _inside_root(target, root):
            return None, f"block {block_id}: command path {first!r} is outside the project folder"
        block["command"] = list(command)
    else:
        if "command" in entry:
            return None, f"block {block_id}: command is only allowed on script blocks"
        if source == "skill":
            skill = entry.get("skill")
            if not isinstance(skill, str) or not skill.strip():
                return None, f"block {block_id}: skill block needs a skill name"
            block["skill"] = skill.strip()
        elif "skill" in entry:
            warnings.append(f"block {block_id}: skill is ignored for a builtin block")
    return block, None


def _validate_manifest(raw: dict[str, Any], root: Path,
                       warnings: list[str]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    for key in raw:
        if key not in ("version", "refresh", "blocks"):
            warnings.append(f"unknown top-level field {key!r} ignored")
    version = raw.get("version")
    if isinstance(version, bool) or version != MANIFEST_VERSION:
        return None, "version must be 1"
    refresh_raw = raw.get("refresh", {})
    if not isinstance(refresh_raw, dict):
        return None, "[refresh] must be a table"
    refresh: dict[str, Any] = {"ttl": DEFAULT_TTL, "timeout": DEFAULT_TIMEOUT}
    for key, value in refresh_raw.items():
        if key == "ttl":
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return None, "[refresh].ttl must be a positive integer"
            refresh["ttl"] = value
        elif key == "timeout":
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return None, "[refresh].timeout must be a positive integer"
            if value > MAX_TIMEOUT:
                return None, f"[refresh].timeout must be at most {MAX_TIMEOUT}"
            refresh["timeout"] = value
        elif key == "auto":
            if not isinstance(value, bool):
                return None, "[refresh].auto must be a boolean"
            refresh["auto"] = value
        else:
            warnings.append(f"[refresh]: unknown field {key!r} ignored")
    blocks_raw = raw.get("blocks", [])
    if not isinstance(blocks_raw, list):
        return None, "blocks must be an array of tables"
    blocks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(blocks_raw):
        if not isinstance(entry, dict):
            return None, f"blocks[{index}] must be a table"
        block, error = _validate_block(entry, index, refresh, root, warnings)
        if error:
            return None, error
        assert block is not None
        if block["id"] in seen:
            return None, f"duplicate block id {block['id']!r}"
        seen.add(block["id"])
        blocks.append(block)
    return {"version": MANIFEST_VERSION, "refresh": refresh, "blocks": blocks}, None


def read_manifest(folder: Any) -> dict[str, Any]:
    """Read and validate ``.hermes/dashboard.toml`` in *folder* (or the first of several).

    Absence is not an error: ``exists: false, ok: true``. The first existing file wins; a file
    that is not TOML, is over 32 KiB, resolves outside its project folder, breaks a field shape
    or repeats an id is ``ok: false, code: "bad_manifest"``. Unknown or wrongly typed optional
    fields collect a warning instead.
    """
    result: dict[str, Any] = {
        "ok": True, "exists": False, "code": None, "error": None,
        "path": None, "mtime": None, "sha": None, "data": None, "warnings": [],
    }
    for root in _manifest_roots(folder):
        try:
            root = root.expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        target = root / MANIFEST_REL
        try:
            present = target.exists() or target.is_symlink()
        except OSError:
            present = False
        if not present:
            continue
        result["exists"] = True
        try:
            resolved = target.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            return _manifest_fail(result, "manifest cannot be resolved")
        if not _inside_root(resolved, root):
            return _manifest_fail(result, "manifest path is outside the project folder")
        if not resolved.is_file():
            return _manifest_fail(result, "manifest is not a regular file")
        try:
            stat = resolved.stat()
            if stat.st_size > MAX_MANIFEST_BYTES:
                return _manifest_fail(result, "manifest is larger than 32 KiB")
            raw_bytes = resolved.read_bytes()
        except OSError as exc:
            return _manifest_fail(result, f"manifest cannot be read: {exc.strerror or exc}")
        result["path"] = str(resolved)
        result["mtime"] = stat.st_mtime
        result["sha"] = hashlib.sha1(raw_bytes).hexdigest()
        try:
            raw = tomllib.loads(raw_bytes.decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            return _manifest_fail(result, f"manifest is not valid TOML: {exc}")
        warnings: list[str] = []
        data, error = _validate_manifest(raw, root, warnings)
        result["warnings"] = warnings
        if error:
            return _manifest_fail(result, error)
        result["data"] = data
        return result
    return result


def _priority(block: dict[str, Any]) -> int:
    value = block.get("priority", BLOCK_PRIORITY)
    if isinstance(value, bool) or not isinstance(value, int):
        return BLOCK_PRIORITY
    return value


def merge_blocks(builtin: Any, declared: Any) -> list[dict[str, Any]]:
    """Merge declared and builtin blocks: dedupe by id, then sort by ``(priority, id)``.

    On a shared id the smaller priority wins; at equal priority ``script`` > ``builtin`` >
    ``skill``. At a full tie a block that already carries data keeps it.
    """
    chosen: dict[str, dict[str, Any]] = {}
    for block in [*(builtin or []), *(declared or [])]:
        if not isinstance(block, dict) or not isinstance(block.get("id"), str):
            continue
        block_id = block["id"]
        prior = chosen.get(block_id)
        if prior is None:
            chosen[block_id] = block
            continue
        new_priority, old_priority = _priority(block), _priority(prior)
        if new_priority < old_priority:
            chosen[block_id] = block
        elif new_priority == old_priority:
            new_rank = SOURCE_RANK.get(str(block.get("source") or ""), 0)
            old_rank = SOURCE_RANK.get(str(prior.get("source") or ""), 0)
            if new_rank > old_rank:
                chosen[block_id] = block
            elif new_rank == old_rank and prior.get("result") is None and block.get("result") is not None:
                chosen[block_id] = block
    return sorted(chosen.values(), key=_priority)


def declared_block(block: dict[str, Any]) -> dict[str, Any]:
    """The response shape of one block declared in the manifest, before any script runs."""
    entry: dict[str, Any] = {
        "id": block["id"], "title": block["title"], "kind": block["kind"],
        "source": block["source"], "priority": block["priority"],
        "ttl": block.get("ttl", DEFAULT_TTL), "timeout": block.get("timeout", DEFAULT_TIMEOUT),
    }
    if block["source"] == "script":
        entry["command"] = list(block.get("command") or [])
    if block["source"] == "skill":
        entry["skill"] = block.get("skill")
    return entry


def _declared_state(block: dict[str, Any], cached: Any) -> dict[str, Any]:
    entry = declared_block(block)
    if (isinstance(cached, dict) and cached.get("source") == entry["source"]
            and cached.get("status") in ("ok", "error")
            and (cached.get("result") is not None or cached.get("error"))):
        entry["status"] = cached["status"]
        if cached.get("result") is not None:
            entry["result"] = cached["result"]
        entry["error"] = cached.get("error")
        entry["updated_at"] = cached.get("updated_at")
        entry["duration_ms"] = cached.get("duration_ms", 0)
        entry["input_hash"] = cached.get("input_hash")
    else:
        entry["status"] = "missing"
        entry["error"] = None
    return entry


def _manifest_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    if not manifest.get("exists"):
        return {"exists": False}
    summary: dict[str, Any] = {
        "exists": True, "path": manifest.get("path"), "mtime": manifest.get("mtime"),
        "warnings": list(manifest.get("warnings") or []),
    }
    if not manifest.get("ok"):
        summary["code"] = "bad_manifest"
        summary["error"] = manifest.get("error")
    return summary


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


def read_dashboard(project_id: str, folder: Any, repo: Any,
                   folders: Any = None) -> dict[str, Any]:
    """Build the ``GET /dashboard`` answer, merging the manifest blocks and refreshing the cache.

    Builtin blocks (``git``, ``gates``) and blocks declared in ``.hermes/dashboard.toml`` are
    merged by ``merge_blocks``. A declared block with no cached result yet is ``missing`` and
    carries no ``result``; nothing is executed here (a script runs only on ``refresh``). A
    broken manifest answers ``ok: false, code: "bad_manifest"`` and draws no blocks at all.
    A cache write failure is logged and never costs the caller its page.
    """
    now = _now_iso()
    path = str(Path(folder))
    roots = list(folders) if folders else [folder]
    manifest = read_manifest(roots)
    if manifest.get("exists") and not manifest.get("ok"):
        summary = _manifest_summary(manifest)
        return {"ok": False, "code": "bad_manifest", "error": manifest.get("error"),
                "project_id": project_id, "path": path, "manifest": summary,
                "blocks": [], "fetched_at": now}
    existing = load_cache(project_id) or {}
    raw_blocks = existing.get("blocks")
    cached_blocks: dict[str, Any] = raw_blocks if isinstance(raw_blocks, dict) else {}
    builtin = builtin_blocks(project_id, folder, repo)
    declared: list[dict[str, Any]] = []
    data = manifest.get("data") if manifest.get("ok") else None
    if isinstance(data, dict):
        for block in data.get("blocks") or []:
            declared.append(_declared_state(block, cached_blocks.get(block["id"])))
    blocks = merge_blocks(builtin, declared)
    runs = existing.get("runs") if isinstance(existing.get("runs"), list) else []
    manifest_cache: dict[str, Any] = {}
    if manifest.get("exists"):
        manifest_cache = {"path": manifest.get("path"), "mtime": manifest.get("mtime"),
                          "sha": manifest.get("sha")}
    cache = {
        "version": CACHE_VERSION,
        "project_id": project_id,
        "path": path,
        "manifest": manifest_cache,
        "blocks": {block["id"]: block for block in blocks},
        "runs": runs,
        "fetched_at": now,
    }
    try:
        save_cache(project_id, cache)
    except (OSError, ValueError) as exc:
        log.warning("project-command-center: dashboard cache write failed for %s: %s", project_id, exc)
    return {"ok": True, "project_id": project_id, "path": path,
            "manifest": _manifest_summary(manifest), "blocks": blocks, "fetched_at": now}
