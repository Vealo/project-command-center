"""Hosting providers: which service a repository's remote names, and which credential answers for it.

``plugin_api.py`` used to be GitHub only: one hardcoded ``API``, one GitHub credential ladder, one
GitHub-shaped row. This module is the provider layer that decision needs, and it is deliberately
narrow — it resolves, it never calls:

  * :func:`parse_remote` turns one git remote URL into ``{host, owner, repo, slug}``. It knows the
    four shapes a remote is written in (``https`` with or without a port, scp style
    ``git@host:group/sub/repo.git``, ``ssh://git@host:22022/group/repo.git``) and GitLab's nested
    groups, where the namespace is more than one path segment: ``slug`` and ``owner`` are then
    ``group/sub``. Anything else — a local path, a bare name, an empty remote — is ``None``.
  * :func:`kind_for` / :func:`api_base` say which service a host is and where its REST API lives.
    github.com is GitHub; a host whose first label is ``gitlab`` is a GitLab instance; anything else
    needs an entry in ``providers.json``. An instance on a host that names neither (``code.acme.io``)
    is configured, not guessed.
  * :func:`credential` says whether one host has a token, a CLI login, or nothing — and only ever
    returns the *name* of the variable, never its value. The ladder is per host, because three
    GitLab instances each carry their own token: ``token_env`` from ``providers.json``, then
    ``GITLAB_TOKEN_<HOST>``, then the single-instance default ``GITLAB_TOKEN`` (or ``GITHUB_TOKEN``
    for github.com, which also accepts an authenticated ``gh`` CLI).
  * :func:`provider_for_path` is the whole answer for one folder: the primary remote through one
    fixed git argv (no shell, no credential in the child environment), then the parse, the kind, the
    API base and the credential state.
  * :func:`normalize_issue` / :func:`normalize_pull` map a GitLab issue or merge request onto the
    ``IssueRow`` / ``PullRow`` shapes ``plugin_api.py`` already answers with, so the Desktop half
    keeps one renderer. ``iid`` is the number, ``state: merged`` is a closed pull with ``merged``
    true, labels and assignees are flattened to names.

Nothing here opens a socket or a token. S3a is the skeleton: the routes report what a provider
*would* need, and a host with no token answers ``no_api_token`` instead of silently reading
unauthenticated. The transport (httpx against ``api_base`` with the host's token) is S3b.

Config lives in ``<hermes home>/plugin-data/project-command-center/providers.json``, written 0600 by
:func:`save_config` and read by :func:`load_config`, which answers an empty config for a missing,
unreadable or malformed file: a bad config is never a 500 in the UI.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

PLUGIN_NAME = "project-command-center"
CONFIG_FILENAME = "providers.json"
# The credential name is composed from the host, and only these two services are known.
KINDS = ("github", "gitlab")
GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
# git reads are a fixed argv inside the folder; five seconds is the budget the rest of the plugin
# gives a status read.
GIT_TIMEOUT = 5.0
# A child gets locale, PATH and HOME (so git finds its own config), never a token variable.
_CHILD_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CONFIG_HOME",
                   "SSH_AUTH_SOCK", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")

_SCHEME_RE = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*)://(?P<rest>\S+)$")
_SCP_RE = re.compile(r"^(?P<user>[^@/\s]+)@(?P<host>[^:/\s]+):(?P<path>\S+)$")
# A host needs at least one dot: it keeps `C:\repo`, `host:repo` and a bare word out. Lowercase only,
# because the input is lowered before it is matched.
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
_ENV_SAFE = re.compile(r"[^A-Z0-9]+")


# --- Remotes ----------------------------------------------------------------

def _segments(path: str) -> Optional[list[str]]:
    """The path segments of a remote, ``.git`` removed; ``None`` for anything that is not a repo."""
    cleaned = path.split("#")[0].split("?")[0].strip().strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[: -len(".git")]
    if not cleaned or cleaned.startswith("../") or "/../" in cleaned or cleaned == "..":
        return None
    parts = [part for part in cleaned.split("/") if part]
    if len(parts) < 2 or any(part in (".", "..") for part in parts):
        return None
    return parts


def parse_remote(url: Optional[str]) -> Optional[dict[str, str]]:
    """One git remote URL as ``{host, owner, repo, slug}``, or ``None``.

    The host is lowercase and carries no port. ``slug`` is the whole namespace path, so a GitLab
    subgroup repository is ``group/sub/repo`` while ``owner`` is ``group/sub`` and ``repo`` is
    ``repo``; for github.com the two are the same thing. A local path, a fragment, a drive letter or
    an empty remote is ``None`` — a folder whose remote is not addressable is a state the caller
    renders, not an exception to raise.
    """
    text = (url or "").strip()
    if not text:
        return None

    host = path = ""
    match = _SCHEME_RE.match(text)
    if match:
        scheme = match.group("scheme").lower()
        if scheme not in ("http", "https", "ssh", "git", "git+ssh", "git+https", "git+http"):
            return None
        rest = match.group("rest").split("#")[0].split("?")[0]
        authority, separator, path = rest.partition("/")
        if not separator:
            return None
        if "@" in authority:  # userinfo is dropped, never parsed as a host
            authority = authority.rsplit("@", 1)[1]
        host = authority.rsplit(":", 1)[0] if ":" in authority else authority
    else:
        scp = _SCP_RE.match(text)
        if scp:
            host, path = scp.group("host"), scp.group("path")
        else:
            return None

    host = host.strip().lower()
    if not _HOST_RE.match(host):
        return None
    segments = _segments(path)
    if segments is None:
        return None
    owner = "/".join(segments[:-1])
    repo = segments[-1]
    return {"host": host, "owner": owner, "repo": repo, "slug": "/".join(segments)}


# --- Config -----------------------------------------------------------------

def _data_dir() -> Path:
    """``<hermes home>/plugin-data/project-command-center``, through the published storage helper.

    The import is lazy and optional: this module is also loaded by path from a test or a tool where
    the Hermes tree is not on ``sys.path``, and a config read must not depend on it.
    """
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:  # no Hermes tree on this interpreter: the same layout from the environment
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        return home / "plugin-data" / PLUGIN_NAME
    try:
        return plugin_data_dir(PLUGIN_NAME)
    except Exception:  # a deleted profile: report, never raise from a config read
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        return home / "plugin-data" / PLUGIN_NAME


def config_path() -> Path:
    """The one providers.json this profile reads."""
    override = os.environ.get("PCC_PROVIDERS_CONFIG")
    return Path(override).expanduser() if override else _data_dir() / CONFIG_FILENAME


def load_config(path: Optional[Path] = None) -> dict[str, Any]:
    """``{"hosts": {host: {kind, api_base, token_env}}}``; empty and never raised on any failure.

    The documented shape is ``{"hosts": {...}}``. A flat file (``{"gitlab.lca.ooo": {...}}``, the
    shape the architecture doc sketches) is accepted too, because a hand written config is exactly
    the kind of file that drifts. Only scalar values survive: a config entry is a name, a URL and a
    variable name, and nothing nested has any business in it.
    """
    target = Path(path) if path is not None else config_path()
    try:
        raw = json.loads(target.read_text("utf-8"))
    except FileNotFoundError:
        return {"hosts": {}}
    except (OSError, ValueError) as exc:
        log.warning("project-command-center: unreadable provider config %s: %s", target, exc)
        return {"hosts": {}}
    if not isinstance(raw, dict):
        log.warning("project-command-center: provider config %s is not an object", target)
        return {"hosts": {}}

    block = raw.get("hosts")
    entries = block if isinstance(block, dict) else {key: value for key, value in raw.items()
                                                     if key != "hosts" and isinstance(value, dict)}
    hosts: dict[str, dict[str, Any]] = {}
    for host, entry in entries.items():
        if not isinstance(host, str) or not host.strip() or not isinstance(entry, dict):
            continue
        hosts[host.strip().lower()] = {key: value for key, value in entry.items()
                                       if isinstance(value, (str, bool, int))}
    return {"hosts": hosts}


def save_config(cfg: dict[str, Any], path: Optional[Path] = None) -> Path:
    """Write the config 0600, atomically, and answer its path.

    A token *name* is not a secret, but the file also maps which instances this machine talks to,
    so it is private on create and chmoded on rewrite: a pre-existing file keeps its old mode
    otherwise, and a loose mode is exactly what a chmod on create alone would miss.
    """
    target = Path(path) if path is not None else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"hosts": {host: dict(entry) for host, entry in (cfg.get("hosts") or {}).items()
                         if isinstance(entry, dict)}}
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    temporary = target.with_name(target.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
    finally:
        try:
            temporary.chmod(0o600)
            temporary.replace(target)
        except OSError:  # a read-only data dir: the write already happened or it did not
            log.warning("project-command-center: could not finalise %s", target, exc_info=True)
    return target


def host_config(cfg: Optional[dict[str, Any]], host: str) -> dict[str, Any]:
    """One host's entry from a config, or an empty dict."""
    hosts = (cfg or {}).get("hosts")
    entry = hosts.get(host) if isinstance(hosts, dict) else None
    return entry if isinstance(entry, dict) else {}


# --- Kind and address -------------------------------------------------------

def kind_for(host: str, cfg: Optional[dict[str, Any]] = None) -> str:
    """``github``, ``gitlab`` or ``""`` (unknown) for one host.

    A configured kind wins, because that is the override the architecture doc promises for an
    instance on a host that names neither service. Otherwise github.com is GitHub and a host whose
    first label is ``gitlab`` is GitLab — the two instances this fork was built for
    (``gitlab.lca.ooo``, ``gitlab.legalca.ru``) need no config file to answer.
    """
    configured = host_config(cfg, host).get("kind")
    if isinstance(configured, str) and configured.lower() in KINDS:
        return configured.lower()
    if host in GITHUB_HOSTS:
        return "github"
    if "gitlab" in host.split("."):
        return "gitlab"
    return ""


def api_base(kind: str, host: str, cfg: Optional[dict[str, Any]] = None) -> str:
    """Where one host's REST API lives; ``""`` for an unknown kind.

    ``api_base`` from the config wins (a GitLab behind a path prefix, a GitHub Enterprise install),
    but only over https: the transport sends a token there in S3b, so http is not an option a
    config file gets to choose.
    """
    override = host_config(cfg, host).get("api_base")
    if isinstance(override, str) and override.strip().lower().startswith("https://"):
        return override.strip().rstrip("/")
    if kind == "github":
        return "https://api.github.com"
    if kind == "gitlab":
        return f"https://{host}/api/v4"
    return ""


# --- Credentials ------------------------------------------------------------

def token_env_name(host: str, kind: str) -> str:
    """The per-host variable a token would live in: ``GITLAB_TOKEN_GITLAB_LCA_OOO``.

    The suffix is the host upper cased with every run of non-alphanumerics collapsed to one
    underscore, so the name is stable across the dot/dash spellings of one instance and is a legal
    shell identifier.
    """
    if kind == "github":
        return "GITHUB_TOKEN"
    prefix = {"gitlab": "GITLAB_TOKEN"}.get(kind, "PROVIDER_TOKEN")
    suffix = _ENV_SAFE.sub("_", host.upper()).strip("_")
    return f"{prefix}_{suffix}" if suffix else prefix


def _present(name: Optional[str]) -> bool:
    return bool(name) and bool((os.environ.get(name) or "").strip())


def credential(host: str, kind: str, cfg: Optional[dict[str, Any]] = None) -> dict[str, Optional[str]]:
    """``{"state": "token"|"cli"|"none", "env": <variable name>}`` for one host.

    The ladder is ``token_env`` from the config, then the per-host variable, then the single
    instance default (``GITLAB_TOKEN`` / ``GITHUB_TOKEN``), then — for github.com only — an
    authenticated ``gh`` CLI. The value is read to answer yes or no and then dropped: only the name
    travels, which is what lets a route and the health payload explain themselves without a secret.
    """
    entry = host_config(cfg, host)
    declared = entry.get("token_env")
    declared = declared.strip() if isinstance(declared, str) and declared.strip() else None
    per_host = token_env_name(host, kind) if kind else ""
    default = {"github": "GITHUB_TOKEN", "gitlab": "GITLAB_TOKEN"}.get(kind, "")

    for name in (declared, per_host or None, default or None):
        if _present(name):
            return {"state": "token", "env": name}
    if kind == "github" and shutil.which("gh"):
        return {"state": "cli", "env": per_host or "GITHUB_TOKEN"}
    return {"state": "none", "env": declared or per_host or None}


# --- One folder -------------------------------------------------------------

def _child_env() -> dict[str, str]:
    return {key: os.environ[key] for key in _CHILD_ENV_KEYS if key in os.environ}


def _git(path: Path, *args: str) -> tuple[int, str, str]:
    """One fixed argv git call inside *path*: no shell, no token in the child environment."""
    result = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                            timeout=GIT_TIMEOUT, env=_child_env())
    return result.returncode, result.stdout, result.stderr


def primary_remote(path: Path) -> tuple[Optional[str], Optional[str]]:
    """``(remote url, None)`` or ``(None, error)`` for one folder.

    ``origin`` is preferred and any other remote is the fallback, exactly like ``/repo`` answers
    today, so the provider line and the repo strip never disagree about which remote is "the" one.
    """
    try:
        code, out, err = _git(path, "remote")
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc) or type(exc).__name__
    if code != 0:
        return None, err.strip() or f"git remote exited {code}"
    names = out.split()
    if not names:
        return "", None
    name = "origin" if "origin" in names else names[0]
    try:
        code, out, err = _git(path, "remote", "get-url", name)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc) or type(exc).__name__
    if code != 0:
        return None, err.strip() or f"git remote get-url {name} exited {code}"
    return out.strip(), None


def _failure(code: str, error: str, remote: Optional[str] = None) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": error, "remote": remote, "provider": None}


def provider_for_path(path: str, cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The provider of the repository containing *path*, without any network call.

    ``ok`` is true when a hosting provider was resolved. A GitLab host with no credential is
    ``supported: false`` with ``reason: "no_api_token"`` rather than an error: a repository on a host
    without a token is a normal state of this machine, and the UI words it. A github.com host with no
    credential is ``supported: true`` with ``reason: "anonymous"`` — the /github path already reads
    public repositories unauthenticated, and only its GraphQL extras need a credential — while
    ``authenticated`` says whether one answered. A folder outside git is ``not_a_repo``, a repository
    with no remote (or a remote that names no host, a local path) is ``no_remote``, matching what
    ``/repo`` and ``/github`` already answer.
    """
    folder = Path(path)
    if not folder.is_dir():
        return _failure("folder_missing", f"Folder not found: {folder}")
    remote, error = primary_remote(folder)
    if error is not None:
        code = "upstream_error" if "timed out" in error.lower() else "not_a_repo"
        return _failure(code, f"git could not read the remote of {folder}: {error}")
    if not remote:
        return _failure("no_remote", f"{folder} has no git remote.")
    parsed = parse_remote(remote)
    if parsed is None:
        return _failure("no_remote", f"The remote of {folder} is not an addressable repository URL.",
                        remote)

    host = parsed["host"]
    kind = kind_for(host, cfg)
    cred = credential(host, kind, cfg) if kind else {"state": "none", "env": None}
    # GitHub answers public REST reads with no credential at all — the /github path already sends
    # them anonymously and only its GraphQL extras (refs, some counts) need one — so a github host is
    # readable without a token; the token lifts the rate limit and opens private repositories. A
    # GitLab instance is NOT read anonymously here: its adapter is not wired yet and self-hosted
    # instances usually require a token, so it stays "no_api_token" until it can actually answer.
    anonymous = bool(kind) and kind == "github" and cred["state"] == "none"
    supported = bool(kind) and (cred["state"] != "none" or anonymous)
    provider = {
        "kind": kind or "none",
        "host": host,
        "slug": parsed["slug"],
        "owner": parsed["owner"],
        "api_base": api_base(kind, host, cfg) if kind else "",
        "credential": cred,
        "authenticated": cred["state"] != "none",
        "supported": supported,
        "reason": (
            "" if supported and not anonymous
            else "anonymous" if anonymous
            else "no_api_token" if kind
            else "unsupported_provider"
        ),
    }
    return {"ok": True, "code": "ok", "error": None, "remote": remote, "provider": provider}


def configured(cfg: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Every host this machine knows about, with its kind and credential state.

    The config's hosts plus github.com, which always exists because the GitHub half does. Sorted by
    host so a health payload is stable between calls, and credential values are never included.
    """
    config = cfg if cfg is not None else load_config()
    hosts = dict(config.get("hosts") or {})
    hosts.setdefault("github.com", {"kind": "github"})
    rows: list[dict[str, Any]] = []
    for host in sorted(hosts):
        kind = kind_for(host, config)
        rows.append({"host": host, "kind": kind or "none",
                     "credential": credential(host, kind, config)})
    return rows


# --- Normalisation ----------------------------------------------------------
# GitLab's rows, mapped onto the IssueRow / PullRow shapes plugin_api.py already answers with, so
# the Desktop keeps one renderer for both services. Pure functions: no client, no token, no cache.

_STATE_MAP = {"opened": "open", "open": "open", "closed": "closed", "locked": "open"}
# GitHub names two of these; a GitLab duplicate is a closed-not-planned issue in the same sense.
_REASON_MAP = {"completed": "completed", "not_planned": "not_planned", "duplicate": "not_planned",
               "reopened": "reopened"}
_PIPELINE_PENDING = frozenset({"created", "waiting_for_resource", "preparing", "pending", "running",
                               "manual", "scheduled"})
_PIPELINE_FAILED = frozenset({"failed", "failure", "canceled", "cancelled"})
_REVIEW_MAP = {"approved": "approved", "approve": "approved",
               "changes_requested": "changes_requested", "requested_changes": "changes_requested",
               "review_required": "review_ready", "pending": "review_ready"}
_MERGE_CLEAN = frozenset({"mergeable", "can_be_merged", "ci_still_running"})
_MERGE_DIRTY = frozenset({"conflict", "cannot_be_merged", "not_mergeable", "broken_status"})
_CLOSING_RE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)


def _text(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _author(raw: Any) -> tuple[Optional[str], Optional[str]]:
    author = raw.get("author") if isinstance(raw, dict) else None
    if not isinstance(author, dict):
        return None, None
    login = _text(author.get("username")) or _text(author.get("name"))
    return login, _text(author.get("avatar_url"))


def _author_bot(login: Optional[str], raw: Any) -> bool:
    author = raw.get("author") if isinstance(raw, dict) else None
    if isinstance(author, dict) and author.get("bot") is True:
        return True
    return bool(login) and str(login).endswith("_bot")


def _avatar(value: Optional[str], host: Optional[str]) -> Optional[str]:
    """An avatar URL only when it is https on the remote's own host, or none.

    The renderer loads this as an image, so an arbitrary URL from an API row is someone else's
    request; the plugin's GitHub half keeps the same allow-list rule for avatars.
    """
    if not value or not host:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname:
        return None
    name = parts.hostname.lower()
    return value if name == host or name.endswith("." + host) else None


def _names(value: Any, key: str) -> list[str]:
    """Label or assignee names, from either a list of names or a list of GitLab objects."""
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            name = _text(item)
        elif isinstance(item, dict):
            name = _text(item.get(key)) or _text(item.get("name"))
        else:
            name = None
        if name and name not in out:
            out.append(name)
    return out


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        digits = re.match(r"\s*(\d+)", value)
        return int(digits.group(1)) if digits else 0
    return 0


def _checks(raw: dict[str, Any]) -> dict[str, Any]:
    pipeline = raw.get("head_pipeline")
    status = ""
    if isinstance(pipeline, dict):
        status = str(pipeline.get("status") or "").lower()
    if not status:
        status = str(raw.get("pipeline_status") or "").lower()
    if status == "success":
        state = "success"
    elif status in _PIPELINE_FAILED:
        state = "failure"
    elif status in _PIPELINE_PENDING:
        state = "pending"
    else:
        state = "none"
    return {"state": state, "total": 1 if status else 0, "failing": 1 if state == "failure" else 0}


def _review_decision(raw: dict[str, Any]) -> Optional[str]:
    claimed = raw.get("review_decision") or raw.get("review_state")
    return _REVIEW_MAP.get(str(claimed or "").strip().lower())


def _mergeable(raw: dict[str, Any]) -> str:
    status = str(raw.get("detailed_merge_status") or raw.get("merge_status") or "").lower()
    if status in _MERGE_CLEAN:
        return "clean"
    if status in _MERGE_DIRTY:
        return "dirty"
    return "unknown"


def _linked_issues(raw: dict[str, Any]) -> list[int]:
    """``#12`` in a closing sentence of the description, the same fallback GitHub gets."""
    numbers = {int(match.group(1)) for match in _CLOSING_RE.finditer(str(raw.get("description") or ""))}
    numbers.discard(0)
    return sorted(numbers)


def _timestamp(raw: dict[str, Any], key: str) -> Optional[str]:
    return _text(raw.get(key))


def normalize_issue(raw: Any, host: Optional[str] = None) -> dict[str, Any]:
    """One GitLab issue as an ``IssueRow`` (``iid`` is the number).

    ``opened`` is open, ``closed`` is closed and ``locked`` is an open issue a policy froze; the
    reason is GitLab's own ``state_reason`` mapped onto GitHub's two values. Avatars survive only
    when they point at the instance's own origin (see :func:`_avatar`).
    """
    row = raw if isinstance(raw, dict) else {}
    login, avatar = _author(row)
    out: dict[str, Any] = {
        "number": _int(row.get("iid") if row.get("iid") is not None else row.get("id")),
        "title": str(row.get("title") or ""),
        "state": _STATE_MAP.get(str(row.get("state") or "").lower(), "open"),
        "state_reason": _REASON_MAP.get(str(row.get("state_reason") or "").lower()),
        "url": _text(row.get("web_url")),
        "author": login,
        "author_bot": _author_bot(login, row),
        "labels": _names(row.get("labels"), "name"),
        "assignees": _names(row.get("assignees"), "username"),
        "comments": _int(row.get("user_notes_count")),
        "updated_at": _timestamp(row, "updated_at"),
        "created_at": _timestamp(row, "created_at"),
    }
    safe_avatar = _avatar(avatar, host)
    if safe_avatar:
        out["author_avatar"] = safe_avatar
    return out


def normalize_pull(raw: Any, host: Optional[str] = None) -> dict[str, Any]:
    """One GitLab merge request as a ``PullRow``.

    ``state: merged`` becomes a closed pull with ``merged: true``, ``draft`` and
    ``work_in_progress`` are the same thing, and the pipeline becomes ``checks``. ``iid`` is the
    number because that is what a user and a URL name. Fields GitLab's list endpoint does not carry
    (additions, deletions) are zero until the detail read fills them; ``enriched`` says the row is
    complete rather than guessed.
    """
    row = raw if isinstance(raw, dict) else {}
    login, avatar = _author(row)
    raw_state = str(row.get("state") or "").lower()
    merged = raw_state == "merged" or bool(row.get("merged_at"))
    title = str(row.get("title") or "")
    draft = bool(row.get("draft") or row.get("work_in_progress")
                 or title.lower().startswith(("draft:", "wip:")))
    changes = row.get("changes_count")
    out: dict[str, Any] = {
        "number": _int(row.get("iid") if row.get("iid") is not None else row.get("id")),
        "title": title,
        "state": "closed" if merged else _STATE_MAP.get(raw_state, "open"),
        "draft": draft,
        "merged": merged,
        "url": _text(row.get("web_url")),
        "author": login,
        "author_bot": _author_bot(login, row),
        "head_ref": str(row.get("source_branch") or ""),
        "base_ref": str(row.get("target_branch") or ""),
        "updated_at": _timestamp(row, "updated_at"),
        "created_at": _timestamp(row, "created_at"),
        "additions": _int(row.get("additions")),
        "deletions": _int(row.get("deletions")),
        "changed_files": _int(changes) if changes is not None else 0,
        "review_decision": _review_decision(row),
        "checks": _checks(row),
        "linked_issues": _linked_issues(row),
        "mergeable_state": _mergeable(row),
        "enriched": True,
    }
    safe_avatar = _avatar(avatar, host)
    if safe_avatar:
        out["author_avatar"] = safe_avatar
    return out
