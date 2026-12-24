"""Hermes cron job control for the project dashboard (IMP-109).

The plugin does not run timers of its own: the schedule lives in Hermes cron and a job named
``pcc-dashboard-<project_id>`` wakes an agent that refreshes the dashboard. This module is the
backend half of the dashboard's "Расписание" form: it finds the ``hermes`` binary, reads the
cron store (``<hermes home>/cron/jobs.json``) **read-only**, validates the schedule, builds the
task prompt from ``docs/dashboard-cron.md`` and drives the CLI:

  * ``hermes cron create <schedule> <prompt> --name … --workdir … --deliver local [--skill …]``
  * ``hermes cron edit <job_id> --schedule … --prompt … --name … --deliver … --workdir …
    [--add-skill/--remove-skill …]``
  * ``hermes cron resume|pause <job_id>``
  * ``hermes cron run <job_id>``
  * ``hermes cron remove <job_id>``

Every child is a fixed argv list (no shell), with a 20 s timeout. Nothing here writes
``jobs.json`` or ``state.db``: the only write is the form settings cache
``<plugin-data>/cron/<project_id>.json`` (atomic temp file + ``os.replace``). The project folder
is never written.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

PLUGIN_NAME = "project-command-center"
CRON_DIR = "cron"
JOB_PREFIX = "pcc-dashboard-"
SKILL_NAME = "project-dashboard"
DELIVER = "local"
DEFAULT_ENABLED = False
DEFAULT_SCHEDULE = "1h"
DEFAULT_AGENT_BLOCKS = True
DEFAULT_TIMEOUT = 20.0
GATEWAY_BASE = "http://127.0.0.1:9119/api/plugins/project-command-center"

PRESETS = [
    {"value": "30m", "label": "каждые 30 минут"},
    {"value": "1h", "label": "каждый час"},
    {"value": "6h", "label": "каждые 6 часов"},
    {"value": "0 9 * * *", "label": "раз в сутки в 09:00"},
]

# A project id names one settings file, so it is kept to the shape the Desktop syncs (``p_...``):
# no separators, no leading dot, no traversal. Same pattern the other dashboard modules use.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_INTERVAL_RE = re.compile(r"^\d+[mhd]$")
_EVERY_RE = re.compile(r"^every \d+[mhd]$")
_CRON_FIELD_RE = re.compile(r"^[0-9*,/-]+$")


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()


def _data_dir() -> Path:
    """``<hermes home>/plugin-data/project-command-center`` (same rule as ``dashboard.py``)."""
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:  # no Hermes tree on this interpreter: the same layout from the environment
        return _hermes_home() / "plugin-data" / PLUGIN_NAME
    try:
        return plugin_data_dir(PLUGIN_NAME)
    except Exception:  # a deleted profile: report, never raise from a read
        return _hermes_home() / "plugin-data" / PLUGIN_NAME


def job_name(project_id: str) -> str:
    return f"{JOB_PREFIX}{project_id}"


# --- Form settings cache -----------------------------------------------------


def settings_path(project_id: str) -> Path:
    """The one settings file for a project: ``<plugin-data>/cron/<project_id>.json``."""
    pid = str(project_id or "").strip()
    if not _PROJECT_ID_RE.fullmatch(pid):
        raise ValueError(f"invalid project id: {project_id!r}")
    return _data_dir() / CRON_DIR / f"{pid}.json"


def load_settings(project_id: str) -> Optional[dict[str, Any]]:
    """The cached form settings for *project_id*, or ``None`` when missing or unreadable."""
    try:
        path = settings_path(project_id)
    except ValueError:
        return None
    try:
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def save_settings(project_id: str, settings: dict[str, Any]) -> Path:
    """Atomically write the form settings: temp file beside the target, fsync, ``os.replace``."""
    if not isinstance(settings, dict):
        raise ValueError("cron settings must be a JSON object")
    path = settings_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(settings, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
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


# --- Hermes CLI and the read-only cron store ---------------------------------


def hermes_bin() -> Optional[str]:
    """Locate the ``hermes`` CLI: ``HERMES_CRON_BIN`` → ``which hermes`` → ``~/.local/bin/hermes``.

    An explicit ``HERMES_CRON_BIN`` is an override: when it names nothing executable the answer
    is ``None`` (a test or a user asking for a missing binary must not silently get another
    one). Without the override the PATH search and then the usual install location are tried.
    """
    override = os.environ.get("HERMES_CRON_BIN")
    if override is not None and override.strip():
        candidate = Path(override.strip()).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        found = shutil.which(override.strip())
        return found if found else None
    found = shutil.which("hermes")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "hermes"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return None


def _tail(text: str, limit: int = 300) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return "…" + value[-limit:]


def _run(argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Run one ``hermes`` argv without a shell and answer ``{ok, code, returncode, …}``."""
    binary = hermes_bin()
    if not binary:
        return {"ok": False, "code": "cli_unavailable", "returncode": None,
                "stdout": "", "stderr": "",
                "error": "hermes CLI not found (set HERMES_CRON_BIN or install hermes)."}
    try:
        completed = subprocess.run([binary, *argv], capture_output=True, text=True,
                                   timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "cron_failed", "returncode": None,
                "stdout": "", "stderr": "",
                "error": f"hermes {' '.join(argv[:2])} timed out after {timeout:g} s."}
    except OSError as exc:
        return {"ok": False, "code": "cron_failed", "returncode": None,
                "stdout": "", "stderr": "",
                "error": f"hermes could not be started: {exc}"}
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    ok = completed.returncode == 0
    error = None
    if not ok:
        error = (_tail(stderr) or _tail(stdout)
                 or f"hermes exited with code {completed.returncode}.")
    return {"ok": ok, "code": "ok" if ok else "cron_failed",
            "returncode": completed.returncode, "stdout": stdout, "stderr": stderr,
            "error": error}


def jobs_path() -> Path:
    return _hermes_home() / "cron" / "jobs.json"


def load_jobs() -> list[dict[str, Any]]:
    """Read ``<hermes home>/cron/jobs.json`` **read-only**; missing or broken means ``[]``."""
    try:
        path = jobs_path()
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    if isinstance(raw, dict):
        jobs = raw.get("jobs")
    elif isinstance(raw, list):
        jobs = raw
    else:
        jobs = []
    return [job for job in jobs if isinstance(job, dict)] if isinstance(jobs, list) else []


def job_for(project_id: str) -> Optional[dict[str, Any]]:
    """The raw cron job named ``pcc-dashboard-<project_id>``, or ``None``."""
    name = job_name(project_id)
    for job in load_jobs():
        if job.get("name") == name:
            return job
    return None


def _job_skills(job: dict[str, Any]) -> list[str]:
    raw = job.get("skills")
    if isinstance(raw, list) and raw:
        return [str(skill) for skill in raw if str(skill).strip()]
    single = job.get("skill")
    return [str(single)] if isinstance(single, str) and single.strip() else []


def _job_summary(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": job.get("id"),
        "name": job.get("name"),
        "schedule_display": job.get("schedule_display"),
        "enabled": bool(job.get("enabled")),
        "state": job.get("state"),
        "next_run_at": job.get("next_run_at"),
        "last_run_at": job.get("last_run_at"),
        "last_status": job.get("last_status"),
        "last_error": job.get("last_error"),
        "prompt": job.get("prompt"),
        "workdir": job.get("workdir"),
        "skills": _job_skills(job),
    }


# --- Schedule validation and prompt ------------------------------------------


def valid_schedule(text: Any) -> bool:
    """True for ``30m``/``1h``/``6h``, ``every 2h`` or a 5-field cron expression."""
    if not isinstance(text, str):
        return False
    value = text.strip()
    if not value or len(value) > 128:
        return False
    if _INTERVAL_RE.fullmatch(value) or _EVERY_RE.fullmatch(value):
        return True
    fields = value.split()
    if len(fields) == 5 and all(_CRON_FIELD_RE.fullmatch(field) for field in fields):
        return True
    return False


def _schedule_from_job(job: dict[str, Any]) -> str:
    schedule = job.get("schedule")
    if isinstance(schedule, dict):
        if schedule.get("kind") == "interval":
            try:
                minutes = int(schedule.get("minutes"))
            except (TypeError, ValueError):
                minutes = 0
            if minutes > 0:
                if minutes % 1440 == 0:
                    return f"{minutes // 1440}d"
                if minutes % 60 == 0:
                    return f"{minutes // 60}h"
                return f"{minutes}m"
        display = schedule.get("display")
        if isinstance(display, str) and valid_schedule(display):
            return display.strip()
    display = job.get("schedule_display")
    if isinstance(display, str):
        text = display.strip()
        if valid_schedule(text):
            return text
        if text.startswith("every ") and valid_schedule(text[6:]):
            return text[6:].strip()
    return DEFAULT_SCHEDULE


def default_prompt(project_id: str, folder: str, agent_blocks: bool) -> str:
    """The task prompt from ``docs/dashboard-cron.md`` for one project."""
    base = GATEWAY_BASE
    token = str(_hermes_home() / "dashboard_session_token")
    head = (
        f"Обнови дашборд проекта {project_id} (папка {folder}). "
        f"Gateway: {base}; заголовок Authorization: Bearer (session token) "
        f"из файла {token}, токен не печатать.\n"
    )
    script = (
        f"Script-блоки: GET {base}/dashboard?project_id={project_id} и "
        f"GET {base}/dashboard/due?project_id={project_id}; для каждого id из due[] сделай "
        f"POST {base}/dashboard/refresh с телом "
        f"{{\"project_id\": \"{project_id}\", \"block_id\": \"<id>\"}} "
        f"(или одним запросом без block_id)."
    )
    if agent_blocks:
        skill = (
            f" Skill-блоки: для блоков source=skill со status missing/stale выполни скилл "
            f"{SKILL_NAME} и отправь конверт через "
            f"POST {base}/dashboard/block с телом "
            f"{{\"project_id\": \"{project_id}\", \"block_id\": \"<id>\", \"payload\": ...}}; "
            f"если данных для блока нет — не пуши."
        )
        return head + script + skill
    return head + script + " Skill-блоки не трогай: агентские skill-блоки выключены."


# --- Describe / apply / run / remove -----------------------------------------


def _settings_snapshot(project_id: str, job: Optional[dict[str, Any]]) -> dict[str, Any]:
    stored = load_settings(project_id)
    if isinstance(stored, dict):
        raw_schedule = stored.get("schedule")
        schedule = (raw_schedule.strip()
                    if isinstance(raw_schedule, str) and valid_schedule(raw_schedule)
                    else DEFAULT_SCHEDULE)
        return {
            "enabled": bool(stored.get("enabled", DEFAULT_ENABLED)),
            "schedule": schedule,
            "agent_blocks": bool(stored.get("agent_blocks", DEFAULT_AGENT_BLOCKS)),
        }
    if job is not None:
        return {
            "enabled": bool(job.get("enabled", DEFAULT_ENABLED)),
            "schedule": _schedule_from_job(job),
            "agent_blocks": SKILL_NAME in _job_skills(job),
        }
    return {"enabled": DEFAULT_ENABLED, "schedule": DEFAULT_SCHEDULE,
            "agent_blocks": DEFAULT_AGENT_BLOCKS}


def describe(project_id: str, folder: Optional[str] = None) -> dict[str, Any]:
    """The ``GET /dashboard/cron`` payload for one project."""
    pid = str(project_id or "").strip()
    job = job_for(pid)
    binary = hermes_bin()
    return {
        "ok": True,
        "project_id": pid,
        "job": _job_summary(job) if job is not None else None,
        "settings": _settings_snapshot(pid, job),
        "defaults": {
            "enabled": DEFAULT_ENABLED,
            "schedule": DEFAULT_SCHEDULE,
            "agent_blocks": DEFAULT_AGENT_BLOCKS,
            "deliver": DELIVER,
            "job_name": job_name(pid),
        },
        "available": {"cli": bool(binary), "bin": binary},
        "presets": [dict(preset) for preset in PRESETS],
    }


def _created_job_id(stdout: str) -> Optional[str]:
    match = re.search(r"Created job:\s*([A-Za-z0-9_.-]+)", stdout or "")
    return match.group(1) if match else None


def apply(project_id: str, folder: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Create or update the project's cron job to match *settings*.

    Settings keys: ``enabled`` (bool), ``schedule`` (validated), ``agent_blocks`` (bool).
    A new job is created with ``hermes cron create``; an existing one is edited with
    ``hermes cron edit`` (``--add-skill``/``--remove-skill project-dashboard`` when the agent
    blocks toggle changes) and then resumed or paused. Refusals carry a ``code``:
    ``bad_schedule``, ``cli_unavailable``, ``cron_failed``.
    """
    pid = str(project_id or "").strip()
    if not _PROJECT_ID_RE.fullmatch(pid):
        return {"ok": False, "code": "bad_project_id",
                "error": f"Invalid project id: {project_id!r}"}
    data = settings if isinstance(settings, dict) else {}
    raw_schedule = data.get("schedule")
    schedule = (str(raw_schedule).strip() if raw_schedule is not None else DEFAULT_SCHEDULE)
    if not valid_schedule(schedule):
        return {"ok": False, "code": "bad_schedule",
                "error": (f"Unsupported schedule {raw_schedule!r}: use 30m, 1h, 6h, "
                          f"every 2h or a 5-field cron expression.")}
    enabled = bool(data.get("enabled", DEFAULT_ENABLED))
    agent_blocks = bool(data.get("agent_blocks", DEFAULT_AGENT_BLOCKS))
    workdir = str(Path(str(folder)).expanduser())
    name = job_name(pid)
    prompt = default_prompt(pid, workdir, agent_blocks)
    if not hermes_bin():
        return {"ok": False, "code": "cli_unavailable",
                "error": "hermes CLI not found (set HERMES_CRON_BIN or install hermes)."}
    existing = job_for(pid)
    created_stdout = ""
    if existing is not None and existing.get("id"):
        job_id = str(existing["id"])
        has_skill = SKILL_NAME in _job_skills(existing)
        argv = ["cron", "edit", job_id, "--schedule", schedule, "--prompt", prompt,
                "--name", name, "--deliver", DELIVER, "--workdir", workdir]
        if agent_blocks and not has_skill:
            argv += ["--add-skill", SKILL_NAME]
        elif not agent_blocks and has_skill:
            argv += ["--remove-skill", SKILL_NAME]
        actions = [argv, ["cron", "resume" if enabled else "pause", job_id]]
    else:
        argv = ["cron", "create", schedule, prompt, "--name", name,
                "--workdir", workdir, "--deliver", DELIVER]
        if agent_blocks:
            argv += ["--skill", SKILL_NAME]
        actions = [argv]
    for action in actions:
        ran = _run(action)
        if not ran.get("ok"):
            return {"ok": False, "code": ran.get("code") or "cron_failed",
                    "error": ran.get("error") or "hermes cron failed."}
        if action is argv:
            created_stdout = str(ran.get("stdout") or "")
    if existing is None or not existing.get("id"):
        if not enabled:
            new_job = job_for(pid)
            new_id = (str(new_job["id"]) if new_job and new_job.get("id")
                      else _created_job_id(created_stdout))
            if new_id:
                paused = _run(["cron", "pause", new_id])
                if not paused.get("ok"):
                    return {"ok": False, "code": paused.get("code") or "cron_failed",
                            "error": paused.get("error") or "hermes cron pause failed."}
    try:
        save_settings(pid, {"enabled": enabled, "schedule": schedule,
                            "agent_blocks": agent_blocks})
    except (OSError, ValueError):
        log.warning("project-command-center: cron settings could not be cached for %s", pid,
                    exc_info=True)
    return describe(pid, workdir)


def run_now(project_id: str) -> dict[str, Any]:
    """Trigger ``hermes cron run <job_id>`` for the project's job."""
    pid = str(project_id or "").strip()
    job = job_for(pid)
    if job is None or not job.get("id"):
        return {"ok": False, "code": "no_job",
                "error": f"No cron job named {job_name(pid)} exists for this project."}
    if not hermes_bin():
        return {"ok": False, "code": "cli_unavailable",
                "error": "hermes CLI not found (set HERMES_CRON_BIN or install hermes)."}
    job_id = str(job["id"])
    result = _run(["cron", "run", job_id])
    if not result.get("ok"):
        return {"ok": False, "code": result.get("code") or "cron_failed",
                "error": result.get("error") or "hermes cron run failed.", "job_id": job_id}
    return {"ok": True, "job_id": job_id, "ran": True}


def remove(project_id: str) -> dict[str, Any]:
    """Delete the project's job with ``hermes cron remove`` and drop its settings cache."""
    pid = str(project_id or "").strip()
    job = job_for(pid)
    if job is None or not job.get("id"):
        return {"ok": False, "code": "no_job",
                "error": f"No cron job named {job_name(pid)} exists for this project."}
    if not hermes_bin():
        return {"ok": False, "code": "cli_unavailable",
                "error": "hermes CLI not found (set HERMES_CRON_BIN or install hermes)."}
    job_id = str(job["id"])
    result = _run(["cron", "remove", job_id])
    if not result.get("ok"):
        return {"ok": False, "code": result.get("code") or "cron_failed",
                "error": result.get("error") or "hermes cron remove failed.", "job_id": job_id}
    try:
        path = settings_path(pid)
        if path.is_file():
            path.unlink()
    except (OSError, ValueError):
        log.warning("project-command-center: cron settings could not be removed for %s", pid,
                    exc_info=True)
    return {"ok": True, "removed": True}
