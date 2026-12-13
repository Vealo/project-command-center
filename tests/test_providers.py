#!/usr/bin/env python3
"""Provider resolution harness: remotes, kinds, credential state and GitLab normalisation.

Plain Python like the other suites: no pytest, no network, no token. ``providers.py`` is loaded by
path from the plugin root, and the route half is driven with ``TestClient`` against a throwaway git
repository under ``PCC_PROVIDERS_SCRATCH`` so nothing here touches a real checkout.

What this suite proves, in order:

  * ``parse_remote`` on the sixteen remote spellings a machine actually holds — https with and
    without a port, scp style, ``ssh://`` with a port, userinfo, GitLab subgroups, ``.git``, and the
    six things that are not a remote at all (a local path, a relative path, ``file://``, a bare
    ``host:repo`` with no namespace, an empty string, a URL with no repository);
  * ``api_base`` per kind and the config override, which must be https or ignored;
  * the config file: missing, malformed, the documented ``{"hosts": ...}`` shape and the flat shape
    the architecture doc sketches, and ``save_config`` leaving the file 0600;
  * the credential ladder per host — config ``token_env`` first, then ``GITLAB_TOKEN_<HOST>``, then
    the single-instance ``GITLAB_TOKEN`` / ``GITHUB_TOKEN``, then an authenticated ``gh`` for
    github.com only. Only a state and a variable NAME come back, never a value;
  * ``normalize_issue`` / ``normalize_pull`` against the real ``IssueRow`` / ``PullRow`` annotations
    loaded from ``plugin_api.py``: every required key present, no key that is not a field of the
    row, ``iid`` as the number, ``merged`` as closed-plus-true, labels and assignees flattened;
  * ``provider_for_path`` on a repository with a GitHub remote, a repository with no remote and a
    plain directory, and ``GET /provider`` plus the ``/health`` providers block over the same repo.

    python3 tests/test_providers.py
"""

from __future__ import annotations

import sys as _sys

_sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

import _bootstrap  # noqa: E402,F401  finds the Hermes tree and a sandbox home

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN = Path(__file__).resolve().parent.parent
SCRATCH = Path(os.environ.get("PCC_PROVIDERS_SCRATCH",
                              Path.home() / ".hermes" / "cache" / "scratch" / "pcc-providers"))
FAILURES: list[str] = []
# Every variable the ladder may read. A test run must not inherit the developer's own token, or a
# "no credential" assertion would pass or fail depending on whose shell started it.
_PROVIDER_ENV = ("GITHUB_TOKEN", "GH_TOKEN", "GITLAB_TOKEN", "GITLAB_TOKEN_LCA",
                 "GITLAB_TOKEN_GITLAB_LCA_OOO", "GITLAB_TOKEN_CODE_ACME_IO")
_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "fixture@example.com",
    "GIT_COMMITTER_NAME": "Fixture Author",
    "GIT_COMMITTER_EMAIL": "fixture@example.com",
}


def check(name: str, condition: bool, detail: Any = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {name}{f' ({detail})' if detail else ''}")
    if not condition:
        FAILURES.append(name)


def section(title: str) -> None:
    print(f"\n== {title} ".ljust(78, "="))


def load(name: str, path: Path) -> Any:
    """Import a plugin module by path, the way the plugin loader does."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        sys.exit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                            env={**os.environ, **_GIT_ENV})
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


@contextmanager
def provider_env(**values: str):
    """Exactly *values* in the provider variables, and every other one cleared."""
    saved = {name: os.environ.get(name) for name in _PROVIDER_ENV}
    try:
        for name in _PROVIDER_ENV:
            os.environ.pop(name, None)
        for name, value in values.items():
            os.environ[name] = value
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@contextmanager
def gh_cli(present: bool):
    """Answer ``which gh`` as *present* or not; the branch this machine happens to have is not a fact.

    ``shutil`` is a module, so this patches it for the process and restores it immediately: a suite
    that left it patched would decide the plugin's own GitHub behaviour for the next test.
    """
    original = shutil.which

    def fake(name: str, *args: Any, **kwargs: Any) -> Optional[str]:
        if name == "gh":
            return "/usr/local/bin/gh" if present else None
        return original(name, *args, **kwargs)

    shutil.which = fake
    try:
        yield
    finally:
        shutil.which = original


def scratch_repo(name: str, remote: Optional[str] = None) -> Path:
    path = SCRATCH / name
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    if remote:
        git(path, "remote", "add", "origin", remote)
    return path


def row_fields(cls: Any) -> tuple[set[str], set[str]]:
    """(all fields, optional ones) of a TypedDict, read from its annotations.

    ``plugin_api.py`` carries ``from __future__ import annotations``, so a field is a ``ForwardRef``
    holding its source text and CPython's ``__required_keys__`` cannot tell ``NotRequired[...]``
    apart — the text can.
    """
    annotations = dict(getattr(cls, "__annotations__", {}))
    optional = {name for name, note in annotations.items()
                if str(getattr(note, "__forward_arg__", note)).startswith("NotRequired")}
    return set(annotations), optional


# --- parse_remote -----------------------------------------------------------
# (remote as git stores it, expected {host, owner, repo, slug} or None)
REMOTES: tuple[tuple[str, Optional[dict[str, str]]], ...] = (
    ("https://github.com/octo/hello.git",
     {"host": "github.com", "owner": "octo", "repo": "hello", "slug": "octo/hello"}),
    ("https://github.com/octo/hello",
     {"host": "github.com", "owner": "octo", "repo": "hello", "slug": "octo/hello"}),
    ("https://gitlab.lca.ooo:8443/group/repo.git",
     {"host": "gitlab.lca.ooo", "owner": "group", "repo": "repo", "slug": "group/repo"}),
    ("https://gitlab.lca.ooo/group/sub/repo.git",
     {"host": "gitlab.lca.ooo", "owner": "group/sub", "repo": "repo", "slug": "group/sub/repo"}),
    ("https://gitlab.legalca.ru/legal/backend.git",
     {"host": "gitlab.legalca.ru", "owner": "legal", "repo": "backend", "slug": "legal/backend"}),
    ("https://user:token@gitlab.lca.ooo/group/repo",
     {"host": "gitlab.lca.ooo", "owner": "group", "repo": "repo", "slug": "group/repo"}),
    ("git@gitlab.lca.ooo:group/sub/repo.git",
     {"host": "gitlab.lca.ooo", "owner": "group/sub", "repo": "repo", "slug": "group/sub/repo"}),
    ("git@github.com:octo/hello.git",
     {"host": "github.com", "owner": "octo", "repo": "hello", "slug": "octo/hello"}),
    ("git@github.com:octo/hello",
     {"host": "github.com", "owner": "octo", "repo": "hello", "slug": "octo/hello"}),
    ("ssh://git@gitlab.lca.ooo:22022/group/repo.git",
     {"host": "gitlab.lca.ooo", "owner": "group", "repo": "repo", "slug": "group/repo"}),
    ("ssh://git@github.com/octo/hello.git",
     {"host": "github.com", "owner": "octo", "repo": "hello", "slug": "octo/hello"}),
    ("git@gitlab.lca.ooo:group/sub/repo.git/",
     {"host": "gitlab.lca.ooo", "owner": "group/sub", "repo": "repo", "slug": "group/sub/repo"}),
    ("/home/denis/repos/local", None),
    ("./relative/repo", None),
    ("file:///tmp/repo.git", None),
    ("git@host:repo.git", None),
    ("https://github.com/octo", None),
    ("C:\\Users\\denis\\repo", None),
    ("", None),
)


def main() -> int:
    started = time.monotonic()
    SCRATCH.mkdir(parents=True, exist_ok=True)
    providers = load("pcc_providers_test", PLUGIN / "providers.py")
    print(f"providers.py: {providers.__file__}")

    # --- remotes ------------------------------------------------------------
    section("parse_remote")
    for remote, expected in REMOTES:
        got = providers.parse_remote(remote)
        check(f"{remote or '<empty>'} -> {expected or 'None'}", got == expected, got)
    check("at least twelve remote cases", len(REMOTES) >= 12, len(REMOTES))

    # --- kind and api base --------------------------------------------------
    section("api_base")
    check("github.com is api.github.com",
          providers.api_base("github", "github.com") == "https://api.github.com")
    check("a gitlab instance is its own /api/v4",
          providers.api_base("gitlab", "gitlab.lca.ooo") == "https://gitlab.lca.ooo/api/v4")
    check("an unknown kind has no address", providers.api_base("", "example.com") == "")
    check("kind: github.com", providers.kind_for("github.com") == "github")
    check("kind: a gitlab host needs no config file",
          providers.kind_for("gitlab.lca.ooo") == "gitlab"
          and providers.kind_for("gitlab.legalca.ru") == "gitlab")
    check("kind: a host naming neither is unknown", providers.kind_for("bitbucket.org") == "")
    override = {"hosts": {"code.acme.io": {"kind": "gitlab",
                                           "api_base": "https://code.acme.io/gitlab/api/v4"}}}
    check("a configured host is a gitlab with its own base",
          providers.kind_for("code.acme.io", override) == "gitlab"
          and providers.api_base("gitlab", "code.acme.io", override) == "https://code.acme.io/gitlab/api/v4")
    check("an http override is not an address a token may travel to",
          providers.api_base("gitlab", "plain.acme.io",
                             {"hosts": {"plain.acme.io": {"api_base": "http://plain.acme.io/api/v4"}}})
          == "https://plain.acme.io/api/v4")

    # --- config -------------------------------------------------------------
    section("config: missing, malformed, both shapes, 0600")
    missing = SCRATCH / "config" / "absent.json"
    check("a missing file is an empty config, not an exception",
          providers.load_config(missing) == {"hosts": {}})
    malformed = SCRATCH / "config" / "malformed.json"
    malformed.parent.mkdir(parents=True, exist_ok=True)
    malformed.write_text("{not json", encoding="utf-8")
    check("malformed json is an empty config too", providers.load_config(malformed) == {"hosts": {}})
    malformed.write_text("[]", encoding="utf-8")
    check("a non object config is an empty config", providers.load_config(malformed) == {"hosts": {}})

    nested = SCRATCH / "config" / "nested.json"
    nested.write_text(json.dumps({"hosts": {
        "GitLab.LCA.OOO": {"kind": "gitlab", "api_base": "https://gitlab.lca.ooo/api/v4",
                           "token_env": "GITLAB_TOKEN_LCA", "nested": {"nope": 1}},
        "github.com": {"kind": "github"},
        "no-kind.example": "not an object",
    }}), encoding="utf-8")
    loaded = providers.load_config(nested)
    check("the documented shape is read, hosts lowercased",
          set(loaded["hosts"]) == {"gitlab.lca.ooo", "github.com"}, sorted(loaded["hosts"]))
    check("an entry keeps the scalars and drops anything nested",
          loaded["hosts"]["gitlab.lca.ooo"] == {"kind": "gitlab",
                                               "api_base": "https://gitlab.lca.ooo/api/v4",
                                               "token_env": "GITLAB_TOKEN_LCA"},
          loaded["hosts"].get("gitlab.lca.ooo"))

    flat = SCRATCH / "config" / "flat.json"
    flat.write_text(json.dumps({"gitlab.lca.ooo": {"kind": "gitlab", "token_env": "GITLAB_TOKEN_LCA"}}),
                    encoding="utf-8")
    check("the flat shape the doc sketches is read too",
          providers.load_config(flat)["hosts"].get("gitlab.lca.ooo", {}).get("token_env")
          == "GITLAB_TOKEN_LCA")

    written = providers.save_config(loaded, SCRATCH / "config" / "written.json")
    mode = stat.S_IMODE(written.stat().st_mode)
    check("save_config writes 0600", mode == 0o600, oct(mode))
    check("save_config round trips", providers.load_config(written) == loaded)
    check("config_path lives in this profile's plugin data",
          "plugin-data" in str(providers.config_path())
          and str(providers.config_path()).endswith("providers.json"), providers.config_path())

    # --- credentials --------------------------------------------------------
    section("credential ladder")
    gitlab_cfg = {"hosts": {"gitlab.lca.ooo": {"kind": "gitlab"}}}
    with provider_env(), gh_cli(False):
        check("no variable, no gh: none",
              providers.credential("gitlab.lca.ooo", "gitlab", gitlab_cfg)
              == {"state": "none", "env": "GITLAB_TOKEN_GITLAB_LCA_OOO"},
              providers.credential("gitlab.lca.ooo", "gitlab", gitlab_cfg))
        check("github.com without a token and without gh: none",
              providers.credential("github.com", "github") == {"state": "none", "env": "GITHUB_TOKEN"})
    with provider_env(GITLAB_TOKEN_GITLAB_LCA_OOO="s3cr3t-host"), gh_cli(False):
        check("the per-host variable answers for its own host",
              providers.credential("gitlab.lca.ooo", "gitlab", gitlab_cfg)
              == {"state": "token", "env": "GITLAB_TOKEN_GITLAB_LCA_OOO"})
        check("and it does not answer for another instance",
              providers.credential("gitlab.legalca.ru", "gitlab")
              == {"state": "none", "env": "GITLAB_TOKEN_GITLAB_LEGALCA_RU"})
    with provider_env(GITLAB_TOKEN="s3cr3t-default"), gh_cli(False):
        check("the single instance GITLAB_TOKEN still works",
              providers.credential("gitlab.legalca.ru", "gitlab")
              == {"state": "token", "env": "GITLAB_TOKEN"},
              providers.credential("gitlab.legalca.ru", "gitlab"))
    with provider_env(GITLAB_TOKEN_LCA="s3cr3t-declared", GITLAB_TOKEN_GITLAB_LCA_OOO="s3cr3t-host"), gh_cli(False):
        declared = providers.credential("gitlab.lca.ooo", "gitlab",
                                        {"hosts": {"gitlab.lca.ooo": {"token_env": "GITLAB_TOKEN_LCA"}}})
        check("a config token_env wins over the composed name",
              declared == {"state": "token", "env": "GITLAB_TOKEN_LCA"}, declared)
    with provider_env(GITHUB_TOKEN="s3cr3t-gh"), gh_cli(False):
        check("GITHUB_TOKEN answers for github.com",
              providers.credential("github.com", "github") == {"state": "token", "env": "GITHUB_TOKEN"})
    with provider_env(), gh_cli(True):
        check("no token but an authenticated gh CLI is cli",
              providers.credential("github.com", "github") == {"state": "cli", "env": "GITHUB_TOKEN"})
        check("and a gh CLI is not a gitlab credential",
              providers.credential("gitlab.lca.ooo", "gitlab")["state"] == "none")
    with provider_env(GITHUB_TOKEN="s3cr3t-never-returned"):
        returned = providers.credential("github.com", "github")
        check("the value never travels, only the name",
              "s3cr3t-never-returned" not in json.dumps(returned), returned)

    # --- normalisation ------------------------------------------------------
    section("normalize_issue / normalize_pull against IssueRow / PullRow")
    api = load("pcc_providers_api", PLUGIN / "dashboard" / "plugin_api.py")
    issue_fields, issue_optional = row_fields(api.IssueRow)
    pull_fields, pull_optional = row_fields(api.PullRow)
    issue_raw = {
        "iid": 42, "id": 9999, "title": "Crash on save", "state": "opened",
        "state_reason": "duplicate", "web_url": "https://gitlab.lca.ooo/group/sub/repo/-/issues/42",
        "author": {"username": "denis", "avatar_url": "https://gitlab.lca.ooo/uploads/denis.png"},
        "labels": [{"name": "bug"}, "ui"], "assignees": [{"username": "denis"}],
        "user_notes_count": 3, "updated_at": "2026-12-01T10:00:00Z",
        "created_at": "2026-11-30T09:00:00Z",
    }
    issue = providers.normalize_issue(issue_raw, "gitlab.lca.ooo")
    check("every required IssueRow key is there",
          issue_fields - issue_optional <= set(issue), sorted(issue_fields - issue_optional - set(issue)))
    check("no key outside IssueRow", set(issue) <= issue_fields, sorted(set(issue) - issue_fields))
    check("the number is the iid, not the id", issue["number"] == 42, issue["number"])
    check("opened is open", issue["state"] == "open", issue["state"])
    check("a duplicate is closed not planned", issue["state_reason"] == "not_planned", issue["state_reason"])
    check("labels and assignees are flattened to names",
          issue["labels"] == ["bug", "ui"] and issue["assignees"] == ["denis"],
          (issue["labels"], issue["assignees"]))
    check("the note count is the comment count", issue["comments"] == 3, issue["comments"])
    check("an instance avatar on the remote's own host survives",
          issue.get("author_avatar") == "https://gitlab.lca.ooo/uploads/denis.png",
          issue.get("author_avatar"))
    foreign = providers.normalize_issue(
        {**issue_raw, "author": {**issue_raw["author"], "avatar_url": "https://evil.example/a.png"}},
        "gitlab.lca.ooo")
    check("an avatar from another host is dropped", "author_avatar" not in foreign,
          foreign.get("author_avatar"))
    locked = providers.normalize_issue({"iid": 5, "state": "closed", "state_reason": "completed"})
    check("closed is closed with a reason", (locked["state"], locked["state_reason"]) == ("closed", "completed"),
          (locked["state"], locked["state_reason"]))
    check("a missing body still yields a row",
          providers.normalize_issue(None)["number"] == 0 and providers.normalize_issue({})["state"] == "open")

    pull_raw = {
        "iid": 7, "title": "Draft: add the provider layer", "state": "merged",
        "web_url": "https://gitlab.lca.ooo/group/sub/repo/-/merge_requests/7",
        "author": {"username": "denis", "avatar_url": "https://gitlab.lca.ooo/uploads/denis.png"},
        "source_branch": "feat/providers", "target_branch": "main",
        "merged_at": "2026-12-02T10:00:00Z", "description": "Closes #42 and fixes #9",
        "changes_count": "12+", "additions": 10, "deletions": 2,
        "detailed_merge_status": "mergeable", "review_state": "approved",
        "head_pipeline": {"status": "failed"},
        "updated_at": "2026-12-02T10:00:00Z", "created_at": "2026-12-01T10:00:00Z",
    }
    pull = providers.normalize_pull(pull_raw, "gitlab.lca.ooo")
    check("every required PullRow key is there",
          pull_fields - pull_optional <= set(pull), sorted(pull_fields - pull_optional - set(pull)))
    check("no key outside PullRow", set(pull) <= pull_fields, sorted(set(pull) - pull_fields))
    check("the number is the iid", pull["number"] == 7, pull["number"])
    check("a merged MR is a closed pull with merged true",
          (pull["state"], pull["merged"]) == ("closed", True), (pull["state"], pull["merged"]))
    check("a Draft: title is a draft", pull["draft"] is True, pull["draft"])
    check("branches come from source and target",
          (pull["head_ref"], pull["base_ref"]) == ("feat/providers", "main"),
          (pull["head_ref"], pull["base_ref"]))
    check("a failed pipeline is failing checks",
          pull["checks"] == {"state": "failure", "total": 1, "failing": 1}, pull["checks"])
    check("a closing sentence names the linked issues", pull["linked_issues"] == [9, 42],
          pull["linked_issues"])
    check("changes_count with a plus still counts", pull["changed_files"] == 12, pull["changed_files"])
    check("a mergeable MR is clean", pull["mergeable_state"] == "clean", pull["mergeable_state"])
    check("an approval is the review decision", pull["review_decision"] == "approved",
          pull["review_decision"])
    opened = providers.normalize_pull({"iid": 8, "state": "opened", "source_branch": "x",
                                       "target_branch": "main", "title": "WIP: thing"})
    check("an open WIP MR is open, draft and merged false",
          (opened["state"], opened["draft"], opened["merged"]) == ("open", True, False),
          (opened["state"], opened["draft"], opened["merged"]))
    check("no pipeline is checks none, not a failed check",
          opened["checks"] == {"state": "none", "total": 0, "failing": 0}, opened["checks"])

    # --- one folder ---------------------------------------------------------
    section("provider_for_path")
    with provider_env(GITLAB_TOKEN_GITLAB_LCA_OOO="s3cr3t-gitlab"):
        gitlab_repo = scratch_repo("gitlab", "git@gitlab.lca.ooo:group/sub/repo.git")
        resolved = providers.provider_for_path(str(gitlab_repo))
        print(f"  {json.dumps(resolved, sort_keys=True)}")
        check("ok, gitlab, with the composed credential",
              resolved["ok"] is True and resolved["provider"]["kind"] == "gitlab"
              and resolved["provider"]["credential"] == {"state": "token",
                                                         "env": "GITLAB_TOKEN_GITLAB_LCA_OOO"},
              resolved.get("code"))
        check("supported, with no reason", resolved["provider"]["supported"] is True
              and resolved["provider"]["reason"] == "", resolved["provider"].get("reason"))
        check("api_base is the instance's /api/v4",
              resolved["provider"]["api_base"] == "https://gitlab.lca.ooo/api/v4")
        check("slug and owner carry the subgroup",
              (resolved["provider"]["slug"], resolved["provider"]["owner"])
              == ("group/sub/repo", "group/sub"), resolved["provider"]["slug"])

        bare = scratch_repo("gitlab-no-token", "ssh://git@gitlab.legalca.ru:22022/legal/backend.git")
        untokened = providers.provider_for_path(str(bare))
        check("no token is supported false, reason no_api_token",
              untokened["ok"] is True and untokened["provider"]["supported"] is False
              and untokened["provider"]["reason"] == "no_api_token", untokened.get("provider"))
        check("and it still names the host", untokened["provider"]["host"] == "gitlab.legalca.ru")

    github_repo = scratch_repo("github", "git@github.com:octo/hello.git")
    unknown_repo = scratch_repo("unknown", "https://bitbucket.org/octo/hello.git")
    no_remote = scratch_repo("no-remote")
    plain = SCRATCH / "plain"
    plain.mkdir(parents=True, exist_ok=True)

    with provider_env(), gh_cli(False):
        gh_provider = providers.provider_for_path(str(github_repo))
        check("a github remote without a token still reads (anonymous), not unsupported",
              gh_provider["provider"]["kind"] == "github"
              and gh_provider["provider"]["supported"] is True
              and gh_provider["provider"]["reason"] == "anonymous"
              and gh_provider["provider"]["authenticated"] is False,
              gh_provider["provider"])
        unknown = providers.provider_for_path(str(unknown_repo))
        check("an unknown host is unsupported_provider, not an error",
              unknown["ok"] is True and unknown["provider"]["supported"] is False
              and unknown["provider"]["reason"] == "unsupported_provider", unknown["provider"])
        check("and it has no api base", unknown["provider"]["api_base"] == "")
        empty = providers.provider_for_path(str(no_remote))
        check("a repository with no remote is no_remote",
              empty["ok"] is False and empty["code"] == "no_remote", empty.get("code"))
        outside = providers.provider_for_path(str(plain))
        check("a plain directory is not_a_repo",
              outside["ok"] is False and outside["code"] == "not_a_repo", outside.get("code"))
        missing = providers.provider_for_path(str(SCRATCH / "gone"))
        check("a missing folder is folder_missing",
              missing["ok"] is False and missing["code"] == "folder_missing", missing.get("code"))

    # --- the route ----------------------------------------------------------
    section("GET /provider and /health")
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    with provider_env():
        response = client.get("/provider", params={"path": str(gitlab_repo)})
        check("200 for a repository with a gitlab remote", response.status_code == 200,
              response.status_code)
        body = response.json()
        print(f"  provider: {json.dumps(body, sort_keys=True)}")
        check("the provider travels under `provider`",
              body.get("ok") is True and body["provider"]["host"] == "gitlab.lca.ooo", body.get("code"))
        check("no token: supported false and the reason is a code, not a 500 sentence",
              body["provider"]["supported"] is False
              and body["provider"]["reason"] == "no_api_token", body["provider"])
        check("every provider key the UI reads is present",
              {"kind", "host", "slug", "owner", "api_base", "credential", "supported", "reason",
               "authenticated"}
              <= set(body["provider"]), sorted(body["provider"]))

        response = client.get("/provider", params={"path": str(no_remote)})
        check("no remote is ok false, code no_remote, HTTP 200",
              response.status_code == 200 and response.json().get("code") == "no_remote"
              and response.json().get("provider") is None, response.json().get("code"))
        response = client.get("/provider", params={"path": str(plain)})
        check("not a repo is ok false, code not_a_repo",
              response.json().get("code") == "not_a_repo", response.json().get("code"))
        response = client.get("/provider", params={"path": "relative/path"})
        check("a relative path is still a 400", response.status_code == 400, response.status_code)

        with provider_env(GITLAB_TOKEN_GITLAB_LCA_OOO="s3cr3t-route"):
            body = client.get("/provider", params={"path": str(gitlab_repo)}).json()
            check("a token in the environment flips supported to true",
                  body["provider"]["supported"] is True and body["provider"]["reason"] == "",
                  body["provider"])
            check("and the route never returns the value",
                  "s3cr3t-route" not in json.dumps(body), "token leaked")

        health = client.get("/health").json()
        print(f"  health.providers: {json.dumps(health.get('providers'))}")
        hosts = {row["host"] for row in health.get("providers") or []}
        check("health lists github.com", "github.com" in hosts, sorted(hosts))
        check("every health row carries host, kind and credential state",
              all({"host", "kind", "credential"} <= set(row)
                  and row["credential"].get("state") in ("token", "cli", "none")
                  for row in health.get("providers") or []), health.get("providers"))
        check("health carries no token value",
              all("s3cr3t" not in json.dumps(row) for row in health.get("providers") or []),
              health.get("providers"))

    print(f"\n{len(FAILURES)} failure(s) in {time.monotonic() - started:.1f}s")
    if FAILURES:
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
