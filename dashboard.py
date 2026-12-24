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

import asyncio
import hashlib
import html
import importlib.util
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
from urllib.parse import urlencode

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

MAX_STDOUT_BYTES = 256 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_ENVELOPE_BYTES = 256 * 1024
MAX_TITLE_CHARS = 80
MAX_METRIC_ITEMS = 24
MAX_TABLE_COLUMNS = 8
MAX_TABLE_ROWS = 200
MAX_LIST_ITEMS = 50
MAX_TEXT_BYTES = 16 * 1024
MAX_MARKDOWN_BYTES = 32 * 1024
MAX_RUNS = 50
MAX_HISTORY = 10
MAX_SOURCE_FILE_BYTES = 512 * 1024
ENVELOPE_KINDS = ("metrics", "table", "list", "text", "markdown")
ENVELOPE_TONES = ("ok", "warn", "bad", "neutral")
ENVELOPE_CHILD_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TMP", "TEMP",
                      "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")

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
        "path": None, "mtime": None, "mtime_ns": None, "sha": None, "data": None, "warnings": [],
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
        result["mtime_ns"] = stat.st_mtime_ns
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


def _history_list(value: Any) -> list[dict[str, Any]]:
    """At most ``MAX_HISTORY`` stored history rows, oldest first."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)][-MAX_HISTORY:]


def _history_entry(at: str, status: str, result: Any) -> dict[str, Any]:
    return {"at": at, "status": status, "result": result}


def _history_append(existing: Any, record: dict[str, Any]) -> list[dict[str, Any]]:
    """Append one attempt to a block's history; the oldest rows fall off past 10."""
    return (_history_list(existing) + [record])[-MAX_HISTORY:]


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
        if isinstance(cached.get("source_url"), str):
            entry["source_url"] = cached["source_url"]
        elif (isinstance(cached.get("result"), dict)
              and isinstance(cached["result"].get("source_url"), str)):
            entry["source_url"] = cached["result"]["source_url"]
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


# --- Script blocks and envelope ---------------------------------------------

_HANDOFF_MODULE: Any = None


def _handoff() -> Any:
    """``handoff.py`` from the plugin root, loaded lazily so its ``inside`` is the real one."""
    global _HANDOFF_MODULE
    if _HANDOFF_MODULE is None:
        path = Path(__file__).with_name("handoff.py")
        spec = importlib.util.spec_from_file_location("pcc_dashboard_handoff", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _HANDOFF_MODULE = module
    return _HANDOFF_MODULE


def _inside_folder(target: Path, folder: Path) -> bool:
    try:
        return bool(_handoff().inside(target, [folder]))
    except Exception:
        try:
            root = Path(folder).expanduser().resolve()
            resolved = Path(target).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        return _inside_root(resolved, root)


def resolve_command(folder: Any, argv: Any) -> dict[str, Any]:
    """Resolve a manifest ``command`` argv: relative script path inside *folder*, no shell.

    The first element must be a relative path that really resolves inside the project folder
    (``..`` and symlinks are judged by ``handoff.inside``); anything else is ``bad_path`` and the
    process is never started. The remaining elements are passed through as plain arguments.
    """
    if not isinstance(argv, (list, tuple)) or not argv:
        return {"ok": False, "code": "bad_path", "error": "command must be a non-empty argv list"}
    if any(not isinstance(part, str) or "\x00" in part for part in argv):
        return {"ok": False, "code": "bad_path", "error": "command arguments must be plain strings"}
    first = str(argv[0]).strip()
    if not first:
        return {"ok": False, "code": "bad_path", "error": "command path is empty"}
    candidate = Path(first)
    if candidate.is_absolute():
        return {"ok": False, "code": "bad_path",
                "error": f"command path {first!r} must be relative to the project folder"}
    try:
        root = Path(folder).expanduser().resolve(strict=True)
        target = (root / candidate).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return {"ok": False, "code": "bad_path", "error": f"command path {first!r} cannot be resolved: {exc}"}
    if not _inside_folder(target, root):
        return {"ok": False, "code": "bad_path",
                "error": f"command path {first!r} is outside the project folder"}
    return {"ok": True, "argv": [str(target), *[str(part) for part in argv[1:]]]}


def _child_env() -> dict[str, str]:
    """A minimal allowlist env for a project script: no tokens or secrets leak in."""
    return {key: os.environ[key] for key in ENVELOPE_CHILD_ENV if key in os.environ}


def _bad_envelope(message: str) -> dict[str, Any]:
    return {"ok": False, "code": "bad_envelope", "error": message}


def _valid_tone(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value in ENVELOPE_TONES)


def _validate_envelope_data(kind: str, data: dict[str, Any]) -> Optional[str]:
    if kind == "metrics":
        items = data.get("items")
        if not isinstance(items, list):
            return "metrics data.items must be a list"
        if len(items) > MAX_METRIC_ITEMS:
            return f"metrics has more than {MAX_METRIC_ITEMS} items"
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                return f"metrics item {index} must be an object"
            if not isinstance(item.get("label"), str) or not item["label"]:
                return f"metrics item {index} needs a non-empty label"
            if "value" not in item or isinstance(item["value"], (dict, list)) or item["value"] is None:
                return f"metrics item {index} needs a value"
            if not _valid_tone(item.get("tone")):
                return f"metrics item {index} has an invalid tone"
            if item.get("hint") is not None and not isinstance(item["hint"], str):
                return f"metrics item {index} hint must be a string"
        return None
    if kind == "table":
        columns = data.get("columns")
        if (not isinstance(columns, list) or not columns
                or any(not isinstance(column, str) for column in columns)):
            return "table data.columns must be a list of strings"
        if len(columns) > MAX_TABLE_COLUMNS:
            return f"table has more than {MAX_TABLE_COLUMNS} columns"
        rows = data.get("rows")
        if not isinstance(rows, list):
            return "table data.rows must be a list"
        if len(rows) > MAX_TABLE_ROWS:
            return f"table has more than {MAX_TABLE_ROWS} rows"
        for index, row in enumerate(rows):
            if not isinstance(row, list):
                return f"table row {index} must be a list"
            if len(row) > len(columns):
                return f"table row {index} has more cells than columns"
            if any(not isinstance(cell, str) for cell in row):
                return f"table row {index} cells must be strings"
        if data.get("empty") is not None and not isinstance(data["empty"], str):
            return "table data.empty must be a string"
        return None
    if kind == "list":
        items = data.get("items")
        if not isinstance(items, list):
            return "list data.items must be a list"
        if len(items) > MAX_LIST_ITEMS:
            return f"list has more than {MAX_LIST_ITEMS} items"
        for index, item in enumerate(items):
            if isinstance(item, str):
                continue
            if not isinstance(item, dict):
                return f"list item {index} must be a string or an object"
            if not isinstance(item.get("text"), str):
                return f"list item {index} needs text"
            if not _valid_tone(item.get("tone")):
                return f"list item {index} has an invalid tone"
            if item.get("hint") is not None and not isinstance(item["hint"], str):
                return f"list item {index} hint must be a string"
        return None
    if kind == "text":
        text = data.get("text")
        if not isinstance(text, str):
            return "text data.text must be a string"
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            return "text is larger than 16 KiB"
        return None
    if kind == "markdown":
        markdown = data.get("markdown")
        if not isinstance(markdown, str):
            return "markdown data.markdown must be a string"
        if len(markdown.encode("utf-8")) > MAX_MARKDOWN_BYTES:
            return "markdown is larger than 32 KiB"
        return None
    return f"unknown envelope kind {kind!r}"


def _valid_source_url(value: str) -> bool:
    text = value.strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    if text.startswith("https://"):
        return bool(text[len("https://"):].strip("/"))
    if "://" in text or text.startswith("/") or text.startswith("\\"):
        return False
    parts = [part for part in text.replace("\\", "/").split("/") if part]
    return ".." not in parts


def parse_envelope(text: str) -> dict[str, Any]:
    """Parse a block stdout into the §3 envelope, or a ``bad_envelope`` error.

    The envelope is the whole stdout or its last non-empty JSON-object line; log lines before it
    are ignored. ``v`` must be 1, ``kind`` one of the five, and ``data`` must match its kind's
    shape and caps (items ≤ 24/50, columns ≤ 8, rows ≤ 200, text ≤ 16 KiB, markdown ≤ 32 KiB).
    """
    if not isinstance(text, str):
        return _bad_envelope("stdout is not text")
    raw = text.strip()
    if not raw:
        return _bad_envelope("stdout is empty")
    if len(text.encode("utf-8")) > MAX_ENVELOPE_BYTES:
        return _bad_envelope("envelope is larger than 256 KiB")
    parsed: Optional[dict[str, Any]] = None
    try:
        whole = json.loads(raw)
    except ValueError:
        whole = None
    if isinstance(whole, dict):
        parsed = whole
    else:
        for line in reversed([item.strip() for item in raw.splitlines() if item.strip()]):
            try:
                candidate = json.loads(line)
            except ValueError:
                continue
            if isinstance(candidate, dict):
                parsed = candidate
                break
    if parsed is None:
        return _bad_envelope("stdout is not a JSON envelope")
    version = parsed.get("v")
    if isinstance(version, bool) or version != 1:
        return _bad_envelope("envelope v must be 1")
    kind = parsed.get("kind")
    if not isinstance(kind, str) or kind not in ENVELOPE_KINDS:
        return _bad_envelope(f"unknown envelope kind {kind!r}")
    title = parsed.get("title")
    if title is not None:
        if not isinstance(title, str):
            return _bad_envelope("title must be a string")
        if len(title) > MAX_TITLE_CHARS:
            return _bad_envelope(f"title is longer than {MAX_TITLE_CHARS} characters")
    data = parsed.get("data")
    if not isinstance(data, dict):
        return _bad_envelope("data must be an object")
    error = _validate_envelope_data(kind, data)
    if error:
        return _bad_envelope(error)
    updated_at = parsed.get("updated_at")
    if updated_at is not None and not isinstance(updated_at, str):
        return _bad_envelope("updated_at must be a string")
    source_url = parsed.get("source_url")
    if source_url is not None:
        if not isinstance(source_url, str) or not _valid_source_url(source_url):
            return _bad_envelope("source_url must be a relative path or an https URL")
    envelope: dict[str, Any] = {"v": 1, "kind": kind, "data": data}
    if isinstance(title, str):
        envelope["title"] = title
    if isinstance(updated_at, str):
        envelope["updated_at"] = updated_at
    if isinstance(source_url, str):
        envelope["source_url"] = source_url
    return {"ok": True, "envelope": envelope}


def _bounded_timeout(value: Any, default: int = DEFAULT_TIMEOUT) -> int:
    if isinstance(value, bool):
        value = None
    try:
        timeout = int(value) if value is not None else default
    except (TypeError, ValueError):
        timeout = default
    if timeout <= 0:
        timeout = default
    return min(timeout, MAX_TIMEOUT)


async def run_block(block: dict[str, Any], folder: Any, timeout: Any = None) -> dict[str, Any]:
    """Run one declared ``script`` block without a shell (argv only), cwd = project folder.

    The child is killed on timeout, stdout is capped at 256 KiB (over that is an envelope error)
    and stderr keeps its last 500 characters for a ``script_failed`` message. Returns
    ``{status, code, error, result, exit_code, duration_ms}``; failures never raise.
    """
    started = time.monotonic()

    def outcome(status: str, code: Optional[str], error: Optional[str], result: Any = None,
                exit_code: Optional[int] = None) -> dict[str, Any]:
        return {"status": status, "code": code, "error": error, "result": result,
                "exit_code": exit_code,
                "duration_ms": int((time.monotonic() - started) * 1000)}

    command = block.get("command") if isinstance(block, dict) else None
    resolved = resolve_command(folder, command)
    if not resolved.get("ok"):
        return outcome("error", "bad_path", str(resolved.get("error") or "bad path"))
    budget = _bounded_timeout(timeout if timeout is not None else block.get("timeout"))
    argv = resolved["argv"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(folder), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=_child_env())
    except (OSError, ValueError) as exc:
        return outcome("error", "script_failed",
                       f"cannot start {Path(argv[0]).name}: {exc}")

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    state = {"stdout": 0, "stderr": 0, "truncated": False}

    async def pump_stdout() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                return
            room = MAX_STDOUT_BYTES - state["stdout"]
            if room > 0:
                kept = chunk[:room]
                stdout_chunks.append(kept)
                state["stdout"] += len(kept)
            if len(chunk) > max(room, 0):
                state["truncated"] = True

    async def pump_stderr() -> None:
        assert proc.stderr is not None
        while True:
            chunk = await proc.stderr.read(65536)
            if not chunk:
                return
            stderr_chunks.append(chunk)
            state["stderr"] += len(chunk)
            while state["stderr"] > MAX_STDERR_BYTES and stderr_chunks:
                dropped = stderr_chunks.pop(0)
                state["stderr"] -= len(dropped)

    async def communicate() -> None:
        await asyncio.gather(pump_stdout(), pump_stderr())
        await proc.wait()

    try:
        await asyncio.wait_for(communicate(), budget)
    except (asyncio.TimeoutError, TimeoutError):
        try:
            if proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass
        try:
            await proc.wait()
        except (ProcessLookupError, OSError):
            pass
        return outcome("error", "timeout", f"script timed out after {budget}s")

    exit_code = proc.returncode
    stderr_text = b"".join(stderr_chunks).decode("utf-8", "replace").strip()
    if exit_code != 0:
        tail = stderr_text[-500:]
        message = f"script exited with code {exit_code}"
        if tail:
            message = f"{message}: {tail}"
        return outcome("error", "script_failed", message, exit_code=exit_code)
    if state["truncated"]:
        return outcome("error", "bad_envelope",
                       "stdout exceeded 256 KiB and was truncated", exit_code=exit_code)
    text = b"".join(stdout_chunks).decode("utf-8", "replace")
    parsed = parse_envelope(text)
    if not parsed.get("ok"):
        return outcome("error", str(parsed.get("code") or "bad_envelope"),
                       str(parsed.get("error") or "invalid envelope"), exit_code=exit_code)
    return outcome("ok", None, None, result=parsed["envelope"], exit_code=exit_code)


def _git_head(folder: Any) -> str:
    """The HEAD sha of the project folder read directly from ``.git`` (no subprocess)."""
    root = Path(folder)
    gitdir = root / ".git"
    try:
        if gitdir.is_file():
            pointer = gitdir.read_text(encoding="utf-8").strip()
            if pointer.startswith("gitdir:"):
                gitdir = (root / pointer[len("gitdir:"):].strip()).resolve()
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head
        ref = head[len("ref:"):].strip()
        ref_file = gitdir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8").strip()
        packed = gitdir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line and not line.startswith("#") and line.endswith(" " + ref):
                    return line.split()[0]
    except (OSError, UnicodeDecodeError):
        pass
    return ""


# --- Freshness ---------------------------------------------------------------

def _mtime_part(value: Any) -> str:
    """One stable text key for a file mtime: nanoseconds, or empty when it is absent."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value) if value > 0 else ""
    if isinstance(value, float):
        return str(int(round(value * 1_000_000_000))) if value > 0 else ""
    return str(value).strip()


def input_hash(folder: Any, manifest_mtime: Any = None,
               script_mtime: Any = None) -> str:
    """sha1 over the project folder HEAD, the manifest mtime and the script mtime.

    One digest per set of inputs (spec §6): a new commit, a touched manifest or an edited
    script changes it, so a block stored under the old digest reads as ``stale``.
    """
    parts = [_git_head(folder), _mtime_part(manifest_mtime), _mtime_part(script_mtime)]
    return hashlib.sha1(":".join(parts).encode("utf-8")).hexdigest()


def _manifest_mtime_ns(manifest: dict[str, Any]) -> Optional[int]:
    value = manifest.get("mtime_ns")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    mtime = manifest.get("mtime")
    if isinstance(mtime, (int, float)) and not isinstance(mtime, bool):
        return int(round(float(mtime) * 1_000_000_000))
    return None


def _script_mtime_ns(folder: Any, command: Any) -> Optional[int]:
    if not isinstance(command, list) or not command or not isinstance(command[0], str):
        return None
    try:
        script = (Path(folder) / command[0]).resolve(strict=True)
        return script.stat().st_mtime_ns
    except (OSError, RuntimeError, ValueError):
        return None


def _block_input_hash(block: dict[str, Any], folder: Any, manifest: dict[str, Any]) -> str:
    return input_hash(folder, _manifest_mtime_ns(manifest),
                      _script_mtime_ns(folder, block.get("command")))


def _to_ms(value: Any) -> Optional[float]:
    """Epoch milliseconds from a datetime, ISO string, or epoch seconds/milliseconds."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.astimezone()
        return moment.timestamp() * 1000.0
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number >= 1e12 else number * 1000.0
    text = str(value).strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return None
        return number if number >= 1e12 else number * 1000.0
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.timestamp() * 1000.0


def _ttl_seconds(block: dict[str, Any]) -> int:
    ttl = block.get("ttl")
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
        return DEFAULT_TTL
    return ttl


def stale_reason(block: dict[str, Any], now: Any = None,
                 current_hash: Optional[str] = None) -> Optional[str]:
    """``ttl`` or ``input`` for an ``ok``/``error`` block whose data went stale, else ``None``."""
    if not isinstance(block, dict) or block.get("status") not in ("ok", "error"):
        return None
    now_ms = _to_ms(now if now is not None else datetime.now().astimezone())
    if now_ms is not None:
        updated_ms = _to_ms(block.get("updated_at"))
        if updated_ms is not None and now_ms - updated_ms > _ttl_seconds(block) * 1000:
            return "ttl"
    stored = block.get("input_hash")
    expected = current_hash if current_hash is not None else block.get("input_hash_now")
    if stored and expected and str(stored) != str(expected):
        return "input"
    return None


def decorate_status(block: dict[str, Any], now: Any = None,
                    current_hash: Optional[str] = None) -> dict[str, Any]:
    """Return the block with ``status: "stale"`` when its ttl or input hash moved.

    Only ``ok`` and ``error`` blocks can go stale; ``missing`` already means "no data". A copy
    is returned, so the raw block that goes into the cache never carries ``stale``.
    """
    reason = stale_reason(block, now, current_hash)
    if reason is None:
        return block
    return {**block, "status": "stale"}


def read_source_file(folder: Any, folders: Any, rel_path: Any) -> dict[str, Any]:
    """Serve one artifact file named by a block's relative ``source_url``.

    The path is resolved inside the project's folders and judged by its real target
    (``handoff.inside``): an absolute path, a ``..`` segment or a symlink that leaves the
    folders is ``bad_path``; only a regular file of at most 512 KiB is read. Answer
    ``{ok: True, path, name, size, data}`` or ``{ok: False, code, error}`` with ``code`` in
    ``bad_path | file_missing | not_a_file | file_too_large``.
    """
    raw = rel_path.strip() if isinstance(rel_path, str) else ""
    if not raw or "\x00" in raw:
        return {"ok": False, "code": "bad_path", "error": "path is empty or malformed"}
    if raw.startswith(("/", "\\")) or Path(raw).is_absolute():
        return {"ok": False, "code": "bad_path",
                "error": "path must be relative to the project folder"}
    if any(part == ".." for part in raw.replace("\\", "/").split("/")):
        return {"ok": False, "code": "bad_path",
                "error": "path must stay inside the project folder"}
    roots: list[Path] = []
    for item in folders or [folder]:
        try:
            root = Path(item).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if root.is_dir():
            roots.append(root)
    for root in roots:
        try:
            resolved = (root / raw).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if not _inside_folder(resolved, root):
            return {"ok": False, "code": "bad_path",
                    "error": f"path {raw!r} resolves outside the project folder"}
        if resolved.is_dir():
            return {"ok": False, "code": "not_a_file",
                    "error": f"{raw!r} is a directory, not a file"}
        if not resolved.is_file():
            continue
        try:
            size = resolved.stat().st_size
        except OSError:
            continue
        if size > MAX_SOURCE_FILE_BYTES:
            return {"ok": False, "code": "file_too_large",
                    "error": f"{raw!r} is larger than 512 KiB"}
        try:
            data = resolved.read_bytes()
        except OSError as exc:
            return {"ok": False, "code": "file_missing",
                    "error": f"{raw!r} could not be read: {exc.strerror or exc}"}
        return {"ok": True, "path": str(resolved), "name": resolved.name,
                "size": size, "data": data}
    return {"ok": False, "code": "file_missing", "error": f"File not found: {raw}"}


def _block_with_visible_source(block: dict[str, Any], folder: Any,
                               folders: Any) -> dict[str, Any]:
    """A response copy of *block* whose ``source_url`` is kept only when it is usable.

    An ``http(s)`` URL is kept as is; a relative artifact path is kept only when it names
    a file inside the project folders that the ``/dashboard/file`` route would serve (a
    missing or escaping path is dropped, so the UI draws no dead link). The cache keeps
    the raw URL; only the answer is filtered.
    """
    raw = block.get("source_url")
    if not isinstance(raw, str) or not raw.strip():
        return block
    text = raw.strip()
    if text.startswith(("https://", "http://")):
        return block
    found = read_source_file(folder, folders, text)
    if found.get("ok"):
        return block
    return {key: value for key, value in block.items() if key != "source_url"}


def dashboard_history(project_id: str, block_id: Any) -> dict[str, Any]:
    """The stored ``history[]`` of one cached block (at most 10 rows, oldest first)."""
    bid = block_id.strip() if isinstance(block_id, str) else ""
    if not _BLOCK_ID_RE.fullmatch(bid):
        return {"ok": False, "code": "unknown_block",
                "error": f"Block {block_id!r} is not a valid block id.",
                "block_id": bid, "history": []}
    cache: dict[str, Any] = load_cache(project_id) or {}
    raw_blocks = cache.get("blocks")
    blocks: dict[str, Any] = raw_blocks if isinstance(raw_blocks, dict) else {}
    raw_entry = blocks.get(bid)
    entry: dict[str, Any] = raw_entry if isinstance(raw_entry, dict) else {}
    return {"ok": True, "block_id": bid, "history": _history_list(entry.get("history"))}


def _block_entry(block: dict[str, Any], old: Any, attempt: dict[str, Any], at: str,
                 input_hash: str) -> dict[str, Any]:
    """The cached block row after one run; an error keeps the previous result beside it.

    Each attempt appends an ``{at, status, result}`` row to ``history[]`` (at most 10,
    oldest dropped); a failed attempt records ``result: null`` and keeps the previous
    value in the block's ``result`` field.
    """
    entry = declared_block(block)
    entry["input_hash"] = input_hash
    entry["duration_ms"] = attempt.get("duration_ms", 0)
    previous = old if isinstance(old, dict) else {}
    if attempt.get("status") == "ok":
        entry["status"] = "ok"
        entry["result"] = attempt.get("result")
        entry["error"] = None
        entry["updated_at"] = at
        source_url = (attempt.get("result") or {}).get("source_url") if isinstance(
            attempt.get("result"), dict) else None
        if isinstance(source_url, str):
            entry["source_url"] = source_url
        entry["history"] = _history_append(
            previous.get("history"), _history_entry(at, "ok", attempt.get("result")))
    else:
        entry["status"] = "error"
        entry["error"] = attempt.get("error")
        old_result = previous.get("result")
        if old_result is not None:
            entry["result"] = old_result
            entry["updated_at"] = previous.get("updated_at") or at
            if isinstance(previous.get("source_url"), str):
                entry["source_url"] = previous["source_url"]
        else:
            entry["updated_at"] = at
        entry["history"] = _history_append(
            previous.get("history"), _history_entry(at, "error", None))
    return entry


async def refresh_dashboard(project_id: str, folder: Any, repo: Any, folders: Any = None,
                            block_id: Optional[str] = None) -> dict[str, Any]:
    """Run declared script blocks for a project and return ``{ok, blocks, ran, errors}``.

    Only commands from the manifest run; the HTTP body chooses at most *block_id*. Without it
    every declared script block runs sequentially. A failure of one block is recorded on that
    block and does not stop the others; a previous ok ``result`` survives an error beside it.
    ``runs[]`` in the cache keeps the newest 50 attempts.
    """
    now = _now_iso()
    path = str(Path(folder))
    roots = list(folders) if folders else [folder]
    manifest = read_manifest(roots)
    if manifest.get("exists") and not manifest.get("ok"):
        summary = _manifest_summary(manifest)
        return {"ok": False, "code": "bad_manifest", "error": manifest.get("error"),
                "project_id": project_id, "path": path, "manifest": summary,
                "blocks": [], "ran": [], "errors": {}, "fetched_at": now}
    data = manifest.get("data") if manifest.get("ok") else None
    declared = data.get("blocks") if isinstance(data, dict) else []
    declared = declared if isinstance(declared, list) else []
    targets: list[dict[str, Any]]
    if block_id is not None:
        match = next((block for block in declared
                      if isinstance(block, dict) and block.get("id") == block_id), None)
        if match is None:
            return {"ok": False, "code": "unknown_block",
                    "error": f"Block {block_id!r} is not declared in the manifest.",
                    "project_id": project_id, "path": path, "blocks": [], "ran": [],
                    "errors": {}, "fetched_at": now}
        if match.get("source") != "script":
            return {"ok": False, "code": "unknown_block",
                    "error": f"Block {block_id!r} is not a script block.",
                    "project_id": project_id, "path": path, "blocks": [], "ran": [],
                    "errors": {}, "fetched_at": now}
        targets = [match]
    else:
        targets = [block for block in declared
                   if isinstance(block, dict) and block.get("source") == "script"]

    cache = load_cache(project_id) or {}
    raw_blocks = cache.get("blocks")
    cache_blocks: dict[str, Any] = dict(raw_blocks) if isinstance(raw_blocks, dict) else {}
    raw_runs = cache.get("runs")
    runs: list[dict[str, Any]] = list(raw_runs) if isinstance(raw_runs, list) else []
    ran: list[str] = []
    errors: dict[str, str] = {}
    for block in targets:
        bid = block["id"]
        old = cache_blocks.get(bid) if isinstance(cache_blocks.get(bid), dict) else {}
        started = time.monotonic()
        attempt = await run_block(block, str(folder), block.get("timeout"))
        if not attempt.get("duration_ms"):
            attempt["duration_ms"] = int((time.monotonic() - started) * 1000)
        at = _now_iso()
        entry = _block_entry(block, old, attempt, at, _block_input_hash(block, folder, manifest))
        cache_blocks[bid] = entry
        runs.append({"id": bid, "at": at, "duration_ms": attempt.get("duration_ms", 0),
                     "exit_code": attempt.get("exit_code")})
        runs = runs[-MAX_RUNS:]
        ran.append(bid)
        if attempt.get("status") != "ok":
            errors[bid] = str(attempt.get("error") or attempt.get("code") or "failed")
        manifest_cache: dict[str, Any] = {}
        if manifest.get("exists"):
            manifest_cache = {"path": manifest.get("path"), "mtime": manifest.get("mtime"),
                              "sha": manifest.get("sha")}
        snapshot = {
            "version": CACHE_VERSION, "project_id": project_id, "path": path,
            "manifest": manifest_cache, "blocks": cache_blocks, "runs": runs,
            "fetched_at": at,
        }
        try:
            save_cache(project_id, snapshot)
        except (OSError, ValueError) as exc:
            log.warning("project-command-center: dashboard cache write failed for %s: %s",
                        project_id, exc)
    result = read_dashboard(project_id, folder, repo, folders=roots)
    if not result.get("ok"):
        return result
    return {"ok": True, "project_id": project_id, "path": path,
            "blocks": result.get("blocks", []), "ran": ran, "errors": errors,
            "manifest": result.get("manifest"), "fetched_at": result.get("fetched_at")}


# --- Skill blocks (agent push) ----------------------------------------------


def _block_refusal(project_id: str, folder: Any, block_id: Any, code: str, error: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": error, "project_id": project_id,
            "path": str(Path(folder)), "block_id": block_id if isinstance(block_id, str) else ""}


def accept_block(project_id: str, folder: Any, folders: Any, block_id: Any,
                 payload: Any) -> dict[str, Any]:
    """Accept an agent's payload for one declared ``source="skill"`` block and cache it.

    Only a block declared in the project's manifest can be written, and only when its
    source is ``"skill"``: script and builtin blocks are produced by the plugin itself.
    The payload is a §3 envelope object validated by ``parse_envelope``; anything else is
    ``bad_payload``. Success stores the envelope as the block ``result`` with
    ``status: "ok"``, ``updated_at`` now and the current ``input_hash`` (so a moved HEAD
    or manifest mtime marks it stale on the next read), and answers
    ``{ok, block_id, updated_at}``. The project folder is never written.
    """
    now = _now_iso()
    path = str(Path(folder))
    roots = list(folders) if folders else [folder]
    manifest = read_manifest(roots)
    if manifest.get("exists") and not manifest.get("ok"):
        return {**_block_refusal(project_id, folder, block_id, "bad_manifest",
                                 str(manifest.get("error") or "bad manifest")),
                "manifest": _manifest_summary(manifest), "fetched_at": now}
    data = manifest.get("data") if manifest.get("ok") else None
    declared = data.get("blocks") if isinstance(data, dict) else []
    declared = declared if isinstance(declared, list) else []
    bid = block_id.strip() if isinstance(block_id, str) else ""
    if not _BLOCK_ID_RE.fullmatch(bid):
        return {**_block_refusal(project_id, folder, bid, "unknown_block",
                                 f"Block {block_id!r} is not a valid block id."),
                "fetched_at": now}
    match = next((block for block in declared
                  if isinstance(block, dict) and block.get("id") == bid), None)
    if match is None:
        return {**_block_refusal(project_id, folder, bid, "unknown_block",
                                 f"Block {bid!r} is not declared in the manifest."),
                "fetched_at": now}
    if match.get("source") != "skill":
        return {**_block_refusal(project_id, folder, bid, "not_a_skill_block",
                                 f"Block {bid!r} is not a skill block."),
                "fetched_at": now}
    if not isinstance(payload, dict):
        return {**_block_refusal(project_id, folder, bid, "bad_payload",
                                 "payload must be a JSON envelope object."),
                "fetched_at": now}
    try:
        text = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        return {**_block_refusal(project_id, folder, bid, "bad_payload",
                                 f"payload is not serialisable: {exc}"),
                "fetched_at": now}
    parsed = parse_envelope(text)
    if not parsed.get("ok"):
        return {**_block_refusal(project_id, folder, bid, "bad_payload",
                                 str(parsed.get("error") or "invalid envelope")),
                "fetched_at": now}
    envelope = parsed["envelope"]

    cache = load_cache(project_id) or {}
    raw_blocks = cache.get("blocks")
    cache_blocks: dict[str, Any] = dict(raw_blocks) if isinstance(raw_blocks, dict) else {}
    entry = declared_block(match)
    entry["status"] = "ok"
    entry["result"] = envelope
    entry["updated_at"] = now
    entry["duration_ms"] = 0
    entry["error"] = None
    entry["input_hash"] = _block_input_hash(match, folder, manifest)
    if isinstance(envelope.get("source_url"), str):
        entry["source_url"] = envelope["source_url"]
    prior_raw = cache_blocks.get(bid)
    prior_entry: dict[str, Any] = prior_raw if isinstance(prior_raw, dict) else {}
    entry["history"] = _history_append(
        prior_entry.get("history"), _history_entry(now, "ok", envelope))
    cache_blocks[bid] = entry
    raw_runs = cache.get("runs")
    runs: list[dict[str, Any]] = list(raw_runs) if isinstance(raw_runs, list) else []
    manifest_cache: dict[str, Any] = {}
    if manifest.get("exists"):
        manifest_cache = {"path": manifest.get("path"), "mtime": manifest.get("mtime"),
                          "sha": manifest.get("sha")}
    snapshot = {
        "version": CACHE_VERSION, "project_id": project_id, "path": path,
        "manifest": manifest_cache, "blocks": cache_blocks, "runs": runs,
        "fetched_at": now,
    }
    save_cache(project_id, snapshot)
    return {"ok": True, "block_id": bid, "updated_at": now}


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


def _dashboard_view(project_id: str, folder: Any, repo: Any, folders: Any = None,
                    now: Optional[str] = None,
                    save: bool = True) -> tuple[dict[str, Any], dict[str, str]]:
    """Build the dashboard answer plus the per-block stale reasons.

    The cache always receives the raw blocks; a stale status is computed on the returned copy
    only, from the block ttl, its stored ``input_hash`` and the current HEAD / manifest mtime /
    script mtime. ``save=False`` answers the same view for a read-only caller (``due``).
    """
    now_iso = now if isinstance(now, str) and now else _now_iso()
    path = str(Path(folder))
    roots = list(folders) if folders else [folder]
    manifest = read_manifest(roots)
    if manifest.get("exists") and not manifest.get("ok"):
        summary = _manifest_summary(manifest)
        return ({"ok": False, "code": "bad_manifest", "error": manifest.get("error"),
                 "project_id": project_id, "path": path, "manifest": summary,
                 "blocks": [], "fetched_at": now_iso}, {})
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
    if save:
        cache_blocks: dict[str, Any] = {}
        for block in blocks:
            stored = dict(block)
            prior_raw = cached_blocks.get(block["id"])
            prior = prior_raw if isinstance(prior_raw, dict) else {}
            prior_history = _history_list(prior.get("history"))
            if block.get("source") == "builtin" and block.get("status") == "ok":
                unchanged = (prior.get("source") == "builtin" and prior.get("status") == "ok"
                             and prior.get("input_hash") == block.get("input_hash"))
                if unchanged and prior_history:
                    stored["history"] = prior_history
                else:
                    stored["history"] = _history_append(prior_history, _history_entry(
                        str(block.get("updated_at") or now_iso), "ok", block.get("result")))
            elif prior_history:
                stored["history"] = prior_history
            cache_blocks[block["id"]] = stored
        cache = {
            "version": CACHE_VERSION,
            "project_id": project_id,
            "path": path,
            "manifest": manifest_cache,
            "blocks": cache_blocks,
            "runs": runs,
            "fetched_at": now_iso,
        }
        try:
            save_cache(project_id, cache)
        except (OSError, ValueError) as exc:
            log.warning("project-command-center: dashboard cache write failed for %s: %s",
                        project_id, exc)
    reasons: dict[str, str] = {}
    shown: list[dict[str, Any]] = []
    manifest_mtime = _manifest_mtime_ns(manifest)
    for block in blocks:
        current: Optional[str] = None
        if block.get("source") != "builtin":
            current = input_hash(folder, manifest_mtime,
                                 _script_mtime_ns(folder, block.get("command")))
        reason = stale_reason(block, now_iso, current)
        if reason:
            reasons[block["id"]] = reason
            block = decorate_status(block, now_iso, current)
        shown.append(_block_with_visible_source(block, folder, roots))
    return ({"ok": True, "project_id": project_id, "path": path,
             "manifest": _manifest_summary(manifest), "blocks": shown,
             "fetched_at": now_iso}, reasons)


def read_dashboard(project_id: str, folder: Any, repo: Any,
                   folders: Any = None) -> dict[str, Any]:
    """Build the ``GET /dashboard`` answer, merging the manifest blocks and refreshing the cache.

    Builtin blocks (``git``, ``gates``) and blocks declared in ``.hermes/dashboard.toml`` are
    merged by ``merge_blocks``. A declared block with no cached result yet is ``missing`` and
    carries no ``result``; nothing is executed here (a script runs only on ``refresh``). A
    broken manifest answers ``ok: false, code: "bad_manifest"`` and draws no blocks at all.
    A cached ``ok``/``error`` block whose ttl expired or whose ``input_hash`` no longer matches
    the project HEAD, manifest mtime or script mtime is answered as ``status: "stale"``; that
    status is computed on read and is never written to the cache.
    A cache write failure is logged and never costs the caller its page.
    """
    result, _ = _dashboard_view(project_id, folder, repo, folders)
    return result


def due_blocks(project_id: str, folder: Any, repo: Any, folders: Any = None,
               now: Optional[str] = None) -> dict[str, Any]:
    """Declared script blocks a refresh would recalculate, ordered by ``priority``.

    Answer ``{ok, due: [{id, reason}]}`` with ``reason`` in ``ttl | input | never``:
    ``never`` is a script block with no stored result, ``ttl`` one whose ``updated_at`` is
    older than its ``ttl``, and ``input`` one whose stored ``input_hash`` differs from the
    current HEAD / manifest mtime / script mtime. A missing or stale block is read from the
    same view as ``GET /dashboard``, so nothing is written here and a refresh clears the list.
    """
    result, reasons = _dashboard_view(project_id, folder, repo, folders, now=now, save=False)
    if not result.get("ok"):
        return {"ok": False, "code": result.get("code"), "error": result.get("error"),
                "project_id": project_id, "path": result.get("path"),
                "manifest": result.get("manifest"), "due": [],
                "fetched_at": result.get("fetched_at")}
    due: list[dict[str, str]] = []
    candidates = [block for block in result.get("blocks", [])
                  if isinstance(block, dict) and block.get("source") == "script"]
    for block in sorted(candidates, key=_priority):
        block_id = block.get("id")
        if not isinstance(block_id, str):
            continue
        if block.get("status") == "missing":
            due.append({"id": block_id, "reason": "never"})
        elif reasons.get(block_id):
            due.append({"id": block_id, "reason": reasons[block_id]})
    return {"ok": True, "project_id": project_id, "path": result.get("path"),
            "due": due, "fetched_at": result.get("fetched_at")}


# --- Standalone HTML export ---------------------------------------------------
#
# One file with inline CSS and no external fonts or scripts, built from the same
# blocks ``GET /dashboard`` serves: every kind, in ``priority`` order.

_EXPORT_CSS = """
:root {
  color-scheme: dark;
  --bg: #0e1116;
  --panel: #151a21;
  --panel-2: #1b222c;
  --line: #2a333f;
  --text: #d8e0ea;
  --muted: #8b98a8;
  --faint: #64707f;
  --ok: #5bd18a;
  --warn: #e3a75b;
  --bad: #ef6b6b;
  --accent: #7aa2f7;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); }
body {
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  font-size: 14px; line-height: 1.5;
}
main { max-width: 1080px; margin: 0 auto; padding: 28px 20px 40px; }
header.page { max-width: 1080px; margin: 0 auto; padding: 32px 20px 8px; }
.kicker { font-size: 11px; letter-spacing: 0.12em; text-transform: uppercase; color: var(--faint); }
h1 { font-size: 22px; margin: 6px 0 4px; font-weight: 650; }
.meta { font-size: 12px; color: var(--muted); word-break: break-all; }
section.block {
  background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
  padding: 14px 16px; margin: 14px 0; }
.block-head { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
.block-head h2 { font-size: 15px; margin: 0; font-weight: 600; }
.badge {
  font-size: 10px; letter-spacing: 0.04em; text-transform: uppercase; color: var(--muted);
  border: 1px solid var(--line); border-radius: 999px; padding: 1px 7px; }
.metrics { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 8px; }
.metric { background: var(--panel-2); border-radius: 7px; padding: 8px 10px; display: flex; flex-direction: column; gap: 2px; }
.metric .label { font-size: 11px; color: var(--faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.metric .value { font-size: 15px; font-weight: 650; overflow: hidden; text-overflow: ellipsis; }
.metric .hint { font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ok { color: var(--ok); }
.warn { color: var(--warn); }
.bad { color: var(--bad); }
.neutral { color: var(--text); }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-weight: 500; font-size: 11px; color: var(--faint); padding: 5px 12px 5px 0; border-bottom: 1px solid var(--line); white-space: nowrap; }
td { padding: 5px 12px 5px 0; border-bottom: 1px solid var(--panel-2); vertical-align: top; }
ul.list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 5px; }
ul.list li { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
ul.list .hint { font-size: 11px; color: var(--faint); }
.text { white-space: pre-wrap; word-break: break-word; }
.markdown { word-break: break-word; }
.markdown h3, .markdown h4, .markdown h5 { margin: 12px 0 6px; font-size: 14px; }
.markdown p { margin: 6px 0; }
.markdown ul, .markdown ol { margin: 6px 0; padding-left: 20px; }
.markdown code { background: var(--panel-2); border-radius: 4px; padding: 1px 4px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
.markdown pre.code { background: var(--panel-2); border-radius: 7px; padding: 10px; overflow-x: auto; }
.markdown pre.code code { background: none; padding: 0; }
.empty { color: var(--faint); margin: 4px 0; }
.block-foot { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; margin-top: 10px; font-size: 11px; color: var(--faint); }
.block-foot a { color: var(--accent); text-decoration: none; }
.block-foot a:hover { text-decoration: underline; }
.block-error { color: var(--bad); font-size: 12px; margin-top: 8px; }
footer.page { max-width: 1080px; margin: 0 auto; padding: 0 20px 28px; font-size: 11px; color: var(--faint); }
""".strip()


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _tone_class(value: Any) -> str:
    return value if isinstance(value, str) and value in ENVELOPE_TONES else "neutral"


def _inline_code(escaped: str) -> str:
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)


def _markdown_html(markdown: str) -> str:
    """A small markdown subset rendered safely: everything is escaped before tags are added."""
    out: list[str] = []
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            text = "<br>".join(_inline_code(_esc(line)) for line in paragraph)
            out.append(f"<p>{text}</p>")
            paragraph.clear()

    list_tag: Optional[str] = None

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    in_code = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            flush_paragraph()
            close_list()
            if in_code:
                out.append("</code></pre>")
                in_code = False
            else:
                out.append('<pre class="code"><code>')
                in_code = True
            continue
        if in_code:
            out.append(_esc(line) + "\n")
            continue
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            close_list()
            continue
        heading = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if heading:
            flush_paragraph()
            close_list()
            level = len(heading.group(1)) + 2
            out.append(f"<h{level}>{_inline_code(_esc(heading.group(2)))}</h{level}>")
            continue
        unordered = re.match(r"^[-*]\s+(.*)$", stripped)
        ordered = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if unordered or ordered:
            flush_paragraph()
            tag = "ul" if unordered else "ol"
            if list_tag != tag:
                close_list()
                out.append(f"<{tag}>")
                list_tag = tag
            item = (unordered or ordered).group(1)
            out.append(f"<li>{_inline_code(_esc(item))}</li>")
            continue
        paragraph.append(stripped)
    flush_paragraph()
    close_list()
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out)


def _export_block_body(block: dict[str, Any]) -> str:
    result = block.get("result") if isinstance(block.get("result"), dict) else {}
    kind = str(result.get("kind") or block.get("kind") or "metrics")
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if kind == "metrics":
        items = [item for item in data.get("items") or [] if isinstance(item, dict)][:MAX_METRIC_ITEMS]
        if not items:
            return '<p class="empty">No metrics</p>'
        cards: list[str] = []
        for item in items:
            hint = ""
            if item.get("hint") is not None:
                hint = f'<span class="hint">{_esc(item.get("hint"))}</span>'
            cards.append(
                '<div class="metric">'
                f'<span class="label">{_esc(item.get("label"))}</span>'
                f'<span class="value {_tone_class(item.get("tone"))}">{_esc(item.get("value"))}</span>'
                f"{hint}</div>")
        return f'<div class="metrics">{"".join(cards)}</div>'
    if kind == "table":
        columns = [str(column) for column in (data.get("columns") or [])][:MAX_TABLE_COLUMNS]
        rows = [row for row in (data.get("rows") or []) if isinstance(row, list)][:MAX_TABLE_ROWS]
        if not rows:
            return f'<p class="empty">{_esc(data.get("empty") or "No rows")}</p>'
        head = "".join(f"<th>{_esc(column)}</th>" for column in columns)
        body_rows: list[str] = []
        width = len(columns) or MAX_TABLE_COLUMNS
        for row in rows:
            cells = "".join(f"<td>{_esc(cell)}</td>" for cell in row[:width])
            body_rows.append(f"<tr>{cells}</tr>")
        return (f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead>'
                f'<tbody>{"".join(body_rows)}</tbody></table></div>')
    if kind == "list":
        items = list(data.get("items") or [])[:MAX_LIST_ITEMS]
        if not items:
            return f'<p class="empty">{_esc(data.get("empty") or "No items")}</p>'
        rows_out: list[str] = []
        for item in items:
            entry = item if isinstance(item, dict) else {"text": item}
            hint = ""
            if entry.get("hint") is not None:
                hint = f'<span class="hint">{_esc(entry.get("hint"))}</span>'
            rows_out.append(
                f'<li><span class="{_tone_class(entry.get("tone"))}">'
                f'{_esc(entry.get("text"))}</span>{hint}</li>')
        return f'<ul class="list">{"".join(rows_out)}</ul>'
    if kind == "text":
        text = data.get("text") if isinstance(data.get("text"), str) else ""
        if not text:
            return f'<p class="empty">{_esc(data.get("empty") or "No text")}</p>'
        return f'<div class="text">{_esc(text)}</div>'
    if kind == "markdown":
        markdown = data.get("markdown") if isinstance(data.get("markdown"), str) else ""
        if not markdown:
            return f'<p class="empty">{_esc(data.get("empty") or "No content")}</p>'
        return f'<div class="markdown">{_markdown_html(markdown)}</div>'
    return f'<p class="empty">Unknown block kind: {_esc(kind)}</p>'


def _export_source_href(block: dict[str, Any], project_id: str) -> str:
    raw = block.get("source_url")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = raw.strip()
    if text.startswith(("https://", "http://")):
        return text
    query = urlencode({"project_id": project_id, "path": text})
    return f"/api/plugins/project-command-center/dashboard/file?{query}"


def _block_has_data(block: dict[str, Any]) -> bool:
    result = block.get("result")
    if not isinstance(result, dict):
        return False
    if result.get("kind") not in ENVELOPE_KINDS:
        return False
    data = result.get("data")
    return isinstance(data, dict) and bool(data)


def render_dashboard_html(project_id: str, dashboard: dict[str, Any],
                          blocks: Optional[list[dict[str, Any]]] = None) -> str:
    """Render the whole dashboard as one standalone HTML document (inline CSS, no scripts)."""
    candidates = [block for block in (blocks if blocks is not None
                                      else dashboard.get("blocks") or []) if isinstance(block, dict)]
    shown = sorted(candidates, key=_priority)
    generated = str(dashboard.get("fetched_at") or _now_iso())
    path = str(dashboard.get("path") or "")
    title = f"Dashboard — {project_id}"
    sections: list[str] = []
    for block in shown:
        block_id = str(block.get("id") or "")
        title_text = str(block.get("title") or block_id or "Block")
        source = str(block.get("source") or "builtin")
        result = block.get("result") if isinstance(block.get("result"), dict) else {}
        kind = str(result.get("kind") or block.get("kind") or "metrics")
        href = _export_source_href(block, project_id)
        foot_parts: list[str] = []
        if block.get("updated_at"):
            foot_parts.append(f'<span>updated {_esc(block.get("updated_at"))}</span>')
        if block.get("status") == "stale":
            foot_parts.append('<span class="badge">stale</span>')
        if href:
            foot_parts.append(f'<a href="{_esc(href)}" target="_blank" rel="noreferrer">Source</a>')
        error_html = ""
        if block.get("error"):
            error_html = f'<div class="block-error">{_esc(block.get("error"))}</div>'
        foot_html = (f'<div class="block-foot">{"".join(foot_parts)}</div>'
                     if foot_parts else "")
        sections.append(
            '<section class="block">'
            '<div class="block-head">'
            f'<h2>{_esc(title_text)}</h2>'
            f'<span class="badge">{_esc(source)}</span>'
            f'<span class="badge">{_esc(kind)}</span>'
            "</div>"
            f"{_export_block_body(block)}"
            f"{error_html}"
            f"{foot_html}"
            "</section>")
    meta = f"project {project_id}"
    if path:
        meta += f" · {path}"
    meta += f" · generated {generated}"
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_esc(title)}</title>\n"
        f"<style>\n{_EXPORT_CSS}\n</style>\n"
        "</head>\n"
        "<body>\n"
        '<header class="page">\n'
        '<div class="kicker">Project dashboard</div>\n'
        f"<h1>{_esc(project_id)}</h1>\n"
        f'<div class="meta">{_esc(meta)}</div>\n'
        "</header>\n"
        "<main>\n"
        + "\n".join(sections) + "\n"
        "</main>\n"
        '<footer class="page">Generated by Project Command Center — standalone file, inline styles, no scripts.</footer>\n'
        "</body>\n"
        "</html>\n"
    )


def export_html(project_id: str, dashboard: dict[str, Any]) -> dict[str, Any]:
    """The export answer: ``{ok: True, html}`` or ``empty_dashboard`` when no block has data."""
    blocks = [block for block in dashboard.get("blocks") or [] if isinstance(block, dict)]
    with_data = [block for block in blocks if _block_has_data(block)]
    if not with_data:
        return {"ok": False, "code": "empty_dashboard",
                "error": "The dashboard has no blocks with data to export.",
                "project_id": project_id, "blocks": []}
    return {"ok": True, "html": render_dashboard_html(project_id, dashboard, with_data),
            "blocks": [str(block.get("id") or "") for block in sorted(with_data, key=_priority)]}
