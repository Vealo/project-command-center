"""Handoff notes: the durable Markdown file that outlives the session it was written in.

Compression keeps knowledge *inside* a session's lineage; it survives a context shrink and nothing
else. A handoff that lets an agent keep accumulating work needs a file on disk, inside the project it
belongs to, readable by the next chat that opens there. This module is that file and nothing but
that file — it renders, it writes, it reads back, and it never talks to the network:

  * :func:`note_path` — ``<project folder>/.hermes/handoffs/<YYYY-MM-DD>-<slug>.md``. The slug comes
    from the title (or the project's label), lowercased with every run of non-alphanumerics turned
    into ``-`` and cut at 40 characters; a title that yields nothing is ``handoff``.
  * :func:`render_note` — the note body: ``# <title>``, one metadata line
    (``session: … · project: … · branch: … · when: <ISO>``), then exactly six sections in this order
    — Goal, Decisions, Changes, Open questions, Next steps, Links. An empty section says
    ``_not recorded_`` instead of disappearing, so the next reader can tell "nothing was decided"
    from "the note forgot to mention it". A section is cut at :data:`MAX_SECTION_CHARS`.
  * :func:`write_note` — creates the folders, writes a temp file and links it into place, and
    **never overwrites**: an existing note keeps its bytes and the new one lands as ``-2``, ``-3``,
    … A body over :data:`MAX_NOTE_BYTES` or a target that is not ``.md`` is a :class:`HandoffError`.
  * :func:`inside` — the containment check (``realpath``, so ``..`` and a symlink resolve to where
    they really point) that keeps a caller from writing a note outside the project it names.
  * :func:`read_note` — a preview, only for an existing file no larger than the limit.
  * :func:`summary_text` — one line for the board index: the goal plus the first next steps.
  * :func:`write_for_session` — the one code path a route and the ``pcc_handoff`` tool share: render,
    write, remember the path in the board index.

Writing is the only side effect, and it is confined to the folder the caller proved it owns. The
board index is written through the handle passed in (``board_store.py``), so this module stays pure
stdlib and a test can drive it with a fake store.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

log = logging.getLogger(__name__)

PLUGIN_NAME = "project-command-center"

# The layout inside a project folder, and the one place this module writes.
NOTE_DIR = (".hermes", "handoffs")
NOTE_SUFFIX = ".md"
# The configured folder for a chat that has no project: <hermes home>/handoffs.
HOME_NOTE_DIR = "handoffs"
# A note is a document a human reads, not a transcript dump: 64 KiB and 8 KiB per section.
MAX_NOTE_BYTES = 64 * 1024
MAX_SECTION_CHARS = 8000
MAX_SUMMARY_CHARS = 400
SLUG_CHARS = 40
NOTHING = "_not recorded_"
DEFAULT_TITLE = "Handoff"
# The sections, in the order the architecture doc fixes them.
SECTIONS = (
    ("goal", "Goal"),
    ("decisions", "Decisions"),
    ("changes", "Changes"),
    ("open_questions", "Open questions"),
    ("next_steps", "Next steps"),
    ("links", "Links"),
)
_SECTION_TITLES = tuple(title for _, title in SECTIONS)
_GIT_TIMEOUT = 3.0
# A child gets locale, PATH and HOME so git finds its own config; never a credential variable.
_CHILD_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CONFIG_HOME",
                   "SSH_AUTH_SOCK", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")


class HandoffError(Exception):
    """A note that cannot be written: too large, not Markdown, or the file system refused."""


# --- Naming ------------------------------------------------------------------


def slugify(text: Any, limit: int = SLUG_CHARS) -> str:
    """A file name fragment: lowercase, every non-alphanumeric run to ``-``, at most *limit*.

    Unicode alphanumerics are kept, so a Russian title gives ``передать-контекст`` rather than an
    empty slug; ``str.isalnum()`` is the test, so ``Привет`` counts and ``—``, ``/`` and a space
    do not. A slug that would be empty (a title of punctuation, or no title at all) is ``handoff``.
    """
    chars = [char if char.isalnum() else "-" for char in str(text or "").lower()]
    slug = re.sub(r"-+", "-", "".join(chars)).strip("-")
    slug = slug[:limit].strip("-")
    return slug or "handoff"


def note_day(when: Any = None) -> str:
    """``YYYY-MM-DD`` for a date, a datetime, an ISO string, or today."""
    value = when if when is not None else date.today()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", str(value).strip())
    return match.group(1) if match else date.today().isoformat()


def note_name(when: Any = None, slug: Any = "") -> str:
    """``<YYYY-MM-DD>-<slug>.md`` — the file name, without the folder."""
    return f"{note_day(when)}-{slugify(slug)}{NOTE_SUFFIX}"


def notes_dir(folder: Any) -> Path:
    """The handoff folder inside one project folder: ``<folder>/.hermes/handoffs``."""
    return Path(folder).expanduser() / NOTE_DIR[0] / NOTE_DIR[1]


def note_path(folder: Any, when: Any, slug: Any) -> Path:
    """``<folder>/.hermes/handoffs/<YYYY-MM-DD>-<slug>.md``."""
    return notes_dir(folder) / note_name(when, slug)


def _hermes_home() -> Optional[Path]:
    """This profile's Hermes home, or ``None`` when nothing can name it."""
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()).expanduser()
    except Exception:  # a test or a bare interpreter without the Hermes tree
        env = os.environ.get("HERMES_HOME")
        return Path(env).expanduser() if env and env.strip() else None


def home_notes_dir() -> Optional[Path]:
    """``<hermes home>/handoffs`` — where a chat with no project writes its note."""
    home = _hermes_home()
    return home / HOME_NOTE_DIR if home is not None else None


# --- Rendering ---------------------------------------------------------------


def _when_iso(when: Any = None) -> str:
    value = when if when is not None else datetime.now()
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or datetime.now().isoformat(timespec="seconds")


def _items(value: Any) -> list[str]:
    """One section's items: a list of strings, or one string split into its lines.

    A leading bullet or dash the caller typed is stripped, so ``"- done"`` and ``"done"`` render the
    same way and a note never grows ``- - done``.
    """
    raw: list[str] = []
    if isinstance(value, str):
        raw = value.splitlines()
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            raw.extend(str(item if item is not None else "").splitlines())
    elif value is not None:
        raw = [str(value)]
    out: list[str] = []
    for line in raw:
        text = line.strip().lstrip("-*•").strip()
        if text:
            out.append(text)
    return out


def _section(value: Any, *, bullets: bool = True) -> str:
    """A section body, ``_not recorded_`` when empty, cut at the section cap.

    ``bullets`` is what the architecture doc calls the shape of each section: the goal is one
    paragraph, the other five are lists of what was decided, changed, asked, planned and linked.
    """
    items = _items(value)
    if not items:
        return NOTHING
    body = "\n".join(f"- {item}" for item in items) if bullets else " ".join(items)
    if len(body) <= MAX_SECTION_CHARS:
        return body
    return body[: MAX_SECTION_CHARS - 1].rstrip() + "…"


def _metadata(fields: dict[str, Any]) -> str:
    session = str(fields.get("session_id") or "").strip() or "-"
    project = str(fields.get("project") or fields.get("project_id") or "").strip() or "-"
    branch = str(fields.get("branch") or "").strip() or "-"
    return (f"session: {session} · project: {project} · branch: {branch} · "
            f"when: {_when_iso(fields.get('when'))}")


def render_note(fields: dict[str, Any]) -> str:
    """The note body: title, metadata line, and the six sections in order.

    The sections are always all six, even when every list is empty: a note that silently omits
    "Decisions" reads as if there were none to record, while ``_not recorded_`` says exactly that.
    The goal is one paragraph; the other five are bullet lists.
    """
    data = fields if isinstance(fields, dict) else {}
    title = str(data.get("title") or "").strip() or DEFAULT_TITLE
    lines = [f"# {title}", _metadata(data)]
    for key, heading in SECTIONS:
        lines.append(f"## {heading}")
        lines.append(_section(data.get(key), bullets=key != "goal"))
    return "\n".join(lines).rstrip() + "\n"


def summary_text(fields: dict[str, Any], limit: int = MAX_SUMMARY_CHARS) -> str:
    """One line for the index: the goal, then the first next steps. Never a newline, never long."""
    data = fields if isinstance(fields, dict) else {}
    parts: list[str] = []
    goal = " ".join(_items(data.get("goal")))
    if goal:
        parts.append(goal)
    steps = _items(data.get("next_steps"))[:2]
    if steps:
        parts.append("Next: " + "; ".join(steps))
    text = " ".join(" — ".join(parts).split()) or "Handoff note"
    return text if len(text) <= limit else text[: max(limit - 1, 0)].rstrip() + "…"


# --- The file ----------------------------------------------------------------


def inside(path: Any, folders: Iterable[Any]) -> bool:
    """True when *path* really lives inside one of *folders*.

    Both sides are resolved, so ``..`` segments and symlinks are judged by where they point rather
    than by how they are spelled: ``<project>/.hermes/handoffs/../../../etc/x.md`` is outside, and so
    is a ``handoffs`` directory that is a symlink to somewhere else. A folder that cannot be
    resolved is skipped, never trusted.
    """
    try:
        target = Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    for folder in folders or ():
        try:
            root = Path(folder).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if target == root or root in target.parents:
            return True
    return False


def _candidates(target: Path) -> Iterator[Path]:
    """*target*, then ``-2``, ``-3``, … beside it: a note never overwrites a note."""
    yield target
    for number in range(2, 1000):
        yield target.with_name(f"{target.stem}-{number}{target.suffix}")


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:  # already gone, or a directory we never made a note in
        pass


def _write_once(target: Path, body: str) -> bool:
    """Write *body* to *target* unless it exists. ``True`` when this call created the file.

    The body goes to a temp file beside the target and is then hard linked into place: ``link``
    creates the name only if it is free and does it atomically, so two writers racing for one path
    cannot both win and neither can leave a half written note. A file system without hard links
    falls back to a checked ``os.replace``.
    """
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with open(temporary, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        _unlink(temporary)
        raise HandoffError(f"cannot write {target}: {exc}") from exc
    try:
        os.link(temporary, target)
        return True
    except FileExistsError:
        return False
    except OSError:  # no hard links here; a checked replace keeps the no-overwrite rule
        if target.exists():
            return False
        try:
            os.replace(temporary, target)
            return True
        except OSError as exc:
            raise HandoffError(f"cannot write {target}: {exc}") from exc
    finally:
        _unlink(temporary)


def write_note(path: Any, text: str) -> Path:
    """Write one note and answer the path it landed on. Never overwrites, never leaves a temp file.

    A note is ``.md`` or it is not a note, and a body over :data:`MAX_NOTE_BYTES` is refused before
    anything touches the disk: the board will index exactly one path, so a half written file would be
    a document the next chat reads as complete. An occupied path is not an error — the note lands as
    ``-2``, ``-3``, … — because a second handoff of the same session on the same day is a normal
    thing to write and the older one still has to be readable.
    """
    target = Path(path).expanduser()
    if target.suffix.lower() != NOTE_SUFFIX:
        raise HandoffError(f"a handoff note has to be a {NOTE_SUFFIX} file: {target}")
    body = str(text or "")
    size = len(body.encode("utf-8"))
    if size > MAX_NOTE_BYTES:
        raise HandoffError(f"note is {size} bytes; the limit is {MAX_NOTE_BYTES}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HandoffError(f"cannot create {target.parent}: {exc}") from exc
    for candidate in _candidates(target):
        if _write_once(candidate, body):
            return candidate
    raise HandoffError(f"could not find a free name next to {target}")


def read_note(path: Any, limit: int = MAX_SECTION_CHARS) -> Optional[str]:
    """The note's text for a preview, or ``None`` when it is missing or larger than *limit*.

    ``limit`` is bytes on disk: the preview is a read of one small file, and a note that grew past
    the cap is answered as "open it in your editor" rather than by shipping it into a tool result.
    """
    target = Path(path).expanduser()
    try:
        if not target.is_file():
            return None
        if target.stat().st_size > limit:
            return None
        return target.read_text("utf-8")
    except OSError:
        return None


# --- One session -------------------------------------------------------------


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _fail(code: str, error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": error, **extra}


def _project_folder(store: Any,
                    project_id: str) -> tuple[Optional[Path], list[Path], str]:
    """``(folder to write in, every folder the note may be in, the project's label)``.

    The first folder that exists wins, so a project whose primary path was moved still writes into
    the one it can reach. A project the board has never synced, or one with no folders, answers
    ``(None, [], "")`` and the caller falls back to the hermes notes folder.
    """
    if not project_id:
        return None, [], ""
    try:
        project = store.get_project(project_id) or {}
    except Exception:
        log.debug("%s: project %s unreadable", PLUGIN_NAME, project_id, exc_info=True)
        return None, [], ""
    label = _clean(project.get("label"))
    raw = project.get("paths") or []
    if isinstance(raw, str):
        raw = [raw]
    folders: list[Path] = []
    for item in raw:
        text = _clean(item)
        if not text:
            continue
        try:
            folders.append(Path(text).expanduser())
        except (OSError, ValueError):
            continue
    for folder in folders:
        try:
            if folder.is_dir():
                return folder, folders, label
        except OSError:
            continue
    return None, folders, label


def _branch(folder: Optional[Path]) -> str:
    """The branch the project folder has checked out, or ``""``.

    One fixed argv ``git`` read — no shell, no credential in the child — and every failure is an
    empty string: a note is still worth writing outside a repository.
    """
    if folder is None:
        return ""
    try:
        if not folder.is_dir():
            return ""
        done = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT,
            env={key: os.environ[key] for key in _CHILD_ENV_KEYS if key in os.environ})
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode != 0:
        return ""
    return (done.stdout or "").strip()


def write_for_session(store: Any, session_id: str, project_id: str = "",
                      fields: Optional[dict[str, Any]] = None, *, path: Any = None,
                      when: Any = None) -> dict[str, Any]:
    """Render, write and index one session's handoff — the route's and the tool's one code path.

    *store* is ``board_store.py`` (or anything with ``get_project`` and ``set_handoff``), passed in
    so this module keeps no import of the board. The target folder is the project's first existing
    folder; a chat with no project writes into ``<hermes home>/handoffs``. An explicit *path* is
    honoured only when it is ``.md`` **and** resolves inside that folder (or the notes folder), which
    is what keeps ``..`` and a symlink from turning a note into an arbitrary file write.

    Refusals are values, so a route and a tool can both answer without an exception:
    ``bad_session``, ``no_folder`` (no project folder and no hermes home), ``bad_path``,
    ``too_large``, ``write_failed`` and ``index_failed`` (the file exists but the board could not
    record it; ``path`` is still in the answer).
    """
    sid = _clean(session_id)
    if not sid:
        return _fail("bad_session", "session_id is required")
    data = dict(fields or {})
    pid = _clean(project_id)
    folder, folders, label = _project_folder(store, pid)
    if folder is not None:
        base = notes_dir(folder)
        containment: list[Any] = list(folders)
    else:
        base = home_notes_dir()
        if base is None:
            return _fail("no_folder",
                         "no project folder and no hermes home: there is nowhere to write a note")
        containment = [base]
    title = _clean(data.get("title")) or label or pid or DEFAULT_TITLE
    stamp = when if when is not None else datetime.now()
    if path is not None and _clean(path):
        candidate = Path(_clean(path)).expanduser()
        if candidate.suffix.lower() != NOTE_SUFFIX:
            return _fail("bad_path", f"a handoff note has to be a {NOTE_SUFFIX} file: {candidate}")
        if not inside(candidate, containment):
            return _fail("bad_path", f"{candidate} is outside the project it belongs to")
    else:
        candidate = base / note_name(stamp, title)

    data.setdefault("title", title)
    data["session_id"] = sid
    data["project"] = pid
    data["when"] = stamp
    if not _clean(data.get("branch")):
        data["branch"] = _branch(folder)
    text = render_note(data)
    if len(text.encode("utf-8")) > MAX_NOTE_BYTES:
        return _fail("too_large", f"note is over {MAX_NOTE_BYTES} bytes; shorten a section")
    try:
        written = write_note(candidate, text)
    except HandoffError as exc:
        return _fail("write_failed", str(exc))
    summary = summary_text(data)
    try:
        indexed = store.set_handoff(sid, pid, str(written), title, summary)
    except Exception as exc:
        log.debug("%s: handoff index write failed", PLUGIN_NAME, exc_info=True)
        return _fail("index_failed", f"{type(exc).__name__}: {exc}", path=str(written))
    if not indexed.get("ok"):
        return {"ok": False, "code": "index_failed",
                "error": indexed.get("error") or "the board could not record this note",
                "path": str(written)}
    row = indexed.get("handoff") or {}
    return {"ok": True, "code": "ok", "path": str(written), "session_id": sid, "project_id": pid,
            "title": title, "summary": summary, "created_at": row.get("created_at")}
