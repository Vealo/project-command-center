#!/usr/bin/env python3
"""Dashboard harness: cache, gates file, builtin git/gates blocks and both routes.

Plain Python like the other suites: no pytest, no network. ``dashboard.py`` and ``plugin_api.py``
are loaded by path from the plugin root, and every path lives under ``PCC_DASHBOARD_SCRATCH`` so
nothing here touches a real project or plugin data.

What this suite proves, in order:

  * ``cache_path`` is ``<plugin-data>/dashboard/<project_id>.json`` and refuses ids that could
    escape that directory;
  * ``save_cache``/``load_cache`` round trip, a corrupt cache reads as ``None``, a failed replace
    leaves the old cache and no temp file behind;
  * ``gates_from_file`` reads the documented shape, drops an invalid gate, refuses a broken,
    oversized or symlinked-outside file and returns ``None`` when absent;
  * ``builtin_blocks`` builds ``git`` only for a git work tree, ``gates`` only with a gates file,
    with the fixed ids, ``kind: metrics``, ``source: builtin`` and ``priority: 100``; no data
    means an empty block list;
  * the routes: ``GET /dashboard?project_id=`` and ``POST /dashboard/refresh``, refusals
    ``folder_missing`` / ``not_a_project`` (HTTP 200, ``ok: false``), empty/relative ``project_id``
    as 400, the cache written under plugin-data and nothing written into the project folder, and
    a refresh that recomputes after the gates file changes without accepting a command from the
    body.

    python3 tests/test_dashboard.py
"""

from __future__ import annotations

import sys as _sys

_sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

import _bootstrap  # noqa: E402,F401  finds the Hermes tree and a sandbox home

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN = Path(__file__).resolve().parent.parent
SCRATCH = Path(os.environ.get("PCC_DASHBOARD_SCRATCH",
                              Path.home() / ".hermes" / "cache" / "scratch" / "pcc-dashboard"))
FAILURES: list[str] = []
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


def write_gates(folder: Path, data: Any) -> Path:
    target = folder / ".hermes" / "gates.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    target.write_text(text, encoding="utf-8")
    return target


def tree(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def main() -> int:
    started = time.monotonic()
    home = (SCRATCH / "home").resolve()
    if home == (Path.home() / ".hermes").resolve():
        sys.exit("refusing to run against the real ~/.hermes; point PCC_DASHBOARD_SCRATCH elsewhere")
    shutil.rmtree(SCRATCH, ignore_errors=True)
    home.mkdir(parents=True)
    (home / "plugin-data" / "project-command-center").mkdir(parents=True)
    os.environ["HERMES_HOME"] = str(home)
    print(f"HERMES_HOME={home}")

    repo = SCRATCH / "repo"
    plain = SCRATCH / "plain"
    gatesdir = SCRATCH / "gatesdir"
    outside = SCRATCH / "outside"
    for folder in (repo, plain, gatesdir, outside):
        folder.mkdir(parents=True)

    git(repo, "init", "-q")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "initial")
    head_short = git(repo, "rev-parse", "--short", "HEAD").strip()
    branch = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").strip()

    dashboard = load("pcc_dashboard_test", PLUGIN / "dashboard.py")
    store = load("pcc_dashboard_store", PLUGIN / "board_store.py")
    api = load("pcc_dashboard_api", PLUGIN / "dashboard" / "plugin_api.py")
    print(f"dashboard.py: {dashboard.__file__}")

    # --- cache --------------------------------------------------------------
    section("cache path, round trip, corrupt file, atomic replace")
    expected = home / "plugin-data" / "project-command-center" / "dashboard" / "p_cache.json"
    got = dashboard.cache_path("p_cache")
    check("cache_path is plugin-data/dashboard/<project_id>.json",
          got.resolve() == expected.resolve(), got)
    bad_ids = ("", "   ", "../escape", "a/b", "/abs", ".hidden", "p\n1")
    refused = []
    for bad in bad_ids:
        try:
            dashboard.cache_path(bad)
            refused.append(False)
        except ValueError:
            refused.append(True)
    check("cache_path refuses ids that could escape the directory", all(refused),
          list(zip(bad_ids, refused)))

    first = {"version": 1, "project_id": "p_cache", "blocks": {"git": {"id": "git"}}}
    written = dashboard.save_cache("p_cache", first)
    check("save_cache writes the cache file", written.is_file(), written)
    check("load_cache round trips the written data", dashboard.load_cache("p_cache") == first)
    left = [path.name for path in written.parent.iterdir() if path.name.endswith(".tmp")]
    check("no temp file survives a successful save", left == [], left)
    check("a missing project cache reads as None", dashboard.load_cache("p_absent") is None)
    written.write_text("{not json", encoding="utf-8")
    check("a corrupt cache reads as None", dashboard.load_cache("p_cache") is None)

    dashboard.save_cache("p_cache", first)
    original_replace = dashboard.os.replace

    def boom(src: Any, dst: Any) -> None:
        raise OSError("disk full")

    dashboard.os.replace = boom  # type: ignore[assignment]
    failed = False
    try:
        dashboard.save_cache("p_cache", {"version": 1, "project_id": "p_cache", "blocks": {}})
    except OSError:
        failed = True
    finally:
        dashboard.os.replace = original_replace  # type: ignore[assignment]
    check("a failing replace raises", failed)
    check("the old cache survives a failed replace", dashboard.load_cache("p_cache") == first)
    left = [path.name for path in written.parent.iterdir() if path.name.endswith(".tmp")]
    check("a failed replace leaves no temp file", left == [], left)

    # --- gates_from_file ----------------------------------------------------
    section("gates_from_file: valid, broken, oversized, symlink, absent")
    check("no gates file means None", dashboard.gates_from_file(gatesdir) is None)
    valid_gates = {
        "verify": {"status": "ok", "exit_code": 0, "summary": "507 passed",
                   "at": "2026-12-24T13:54:00+03:00"},
        "migrations": {"status": "ok", "exit_code": 0, "summary": "3 applied"},
    }
    gates_file = write_gates(gatesdir, valid_gates)
    parsed = dashboard.gates_from_file(gatesdir)
    check("a valid file is read with verify and migrations",
          parsed is not None and set(parsed) == {"verify", "migrations"}, parsed)
    check("verify keeps status, exit_code, summary and at",
          parsed is not None and parsed["verify"] == {
              "status": "ok", "exit_code": 0, "summary": "507 passed",
              "at": "2026-12-24T13:54:00+03:00"}, parsed and parsed.get("verify"))

    write_gates(gatesdir, {"verify": {"status": "maybe", "exit_code": 0}})
    check("a gate with an unknown status is dropped, leaving None",
          dashboard.gates_from_file(gatesdir) is None)
    write_gates(gatesdir, {"verify": {"status": "fail", "exit_code": 1}, "migrations": "nope"})
    partial = dashboard.gates_from_file(gatesdir)
    check("one valid gate survives an invalid neighbour",
          partial == {"verify": {"status": "fail", "exit_code": 1}}, partial)

    write_gates(gatesdir, "{broken json")
    check("broken JSON is None", dashboard.gates_from_file(gatesdir) is None)
    write_gates(gatesdir, "[]")
    check("a non-object JSON is None", dashboard.gates_from_file(gatesdir) is None)
    write_gates(gatesdir, {"verify": {"status": "ok", "summary": "x" * (33 * 1024)}})
    check("a file over 32 KiB is None", dashboard.gates_from_file(gatesdir) is None)
    if gates_file.exists():
        gates_file.unlink()
    outside_gates = outside / "gates.json"
    outside_gates.write_text(json.dumps(valid_gates), encoding="utf-8")
    (gatesdir / ".hermes").mkdir(exist_ok=True)
    link = gatesdir / ".hermes" / "gates.json"
    link.symlink_to(outside_gates)
    check("a gates file that resolves outside the project is None",
          dashboard.gates_from_file(gatesdir) is None)
    link.unlink()

    # --- builtin_blocks -----------------------------------------------------
    section("builtin_blocks: git from /repo, gates from file, nothing without data")
    fake_repo = {
        "ok": True, "root": str(repo), "branch": branch, "head": head_short, "detached": False,
        "dirty": {"count": 2, "staged": 1, "unstaged": 1, "untracked": 0},
        "ahead": 2, "behind": 1,
    }
    only_git = dashboard.builtin_blocks("p_repo", str(repo), fake_repo)
    check("a git repo yields only the git block when there is no gates file",
          [block["id"] for block in only_git] == ["git"], [block["id"] for block in only_git])
    git_block = only_git[0]
    check("the git block is a builtin metrics block at priority 100",
          git_block["kind"] == "metrics" and git_block["source"] == "builtin"
          and git_block["priority"] == 100 and git_block["title"] == "Git",
          (git_block.get("kind"), git_block.get("source"), git_block.get("priority")))
    labels = [item["label"] for item in git_block["result"]["data"]["items"]]
    check("git metrics carry branch, HEAD, dirty and ahead/behind",
          labels == ["Branch", "HEAD", "Dirty", "Ahead / behind"], labels)
    values = {item["label"]: item["value"] for item in git_block["result"]["data"]["items"]}
    check("the branch and short HEAD come from the repo payload",
          values.get("Branch") == branch and values.get("HEAD") == head_short, values)
    check("dirty counts and ahead/behind are rendered",
          values.get("Dirty") == "2 changed"
          and values.get("Ahead / behind") == "2 ahead, 1 behind", values)

    no_git = dashboard.builtin_blocks("p_plain", str(plain), {"ok": False, "code": "not_a_repo",
                                                             "root": None})
    check("a folder outside git has no git block", no_git == [], no_git)

    write_gates(gatesdir, valid_gates)
    gates_only = dashboard.builtin_blocks("p_gates", str(gatesdir),
                                          {"ok": False, "root": None})
    check("a gates file yields the gates block without git",
          [block["id"] for block in gates_only] == ["gates"],
          [block["id"] for block in gates_only])
    gates_block = gates_only[0]
    gate_items = {item["label"]: item for item in gates_block["result"]["data"]["items"]}
    check("verify renders as EXIT=0, tone ok, summary hint",
          gate_items.get("verify") == {"label": "verify", "value": "EXIT=0", "tone": "ok",
                                       "hint": "507 passed"}, gate_items.get("verify"))
    check("migrations render as a second chip with its summary",
          gate_items.get("migrations", {}).get("value") == "EXIT=0"
          and gate_items.get("migrations", {}).get("hint") == "3 applied",
          gate_items.get("migrations"))

    check("neither git nor gates means no blocks",
          dashboard.builtin_blocks("p_none", str(plain), {"ok": False, "root": None}) == [])

    # --- routes -------------------------------------------------------------
    section("routes: GET /dashboard, POST /dashboard/refresh, refusals")
    write_gates(repo, valid_gates)
    store.set_projects([
        {"id": "p_repo", "label": "Repo", "paths": [str(repo)]},
        {"id": "p_plain", "label": "Plain", "paths": [str(plain)]},
        {"id": "p_missing", "label": "Missing", "paths": [str(SCRATCH / "gone")]},
        {"id": "p_none", "label": "NoFolder", "paths": []},
    ])
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    before = tree(repo)
    response = client.get("/dashboard", params={"project_id": "p_repo"})
    check("GET /dashboard answers 200", response.status_code == 200, response.status_code)
    body = response.json()
    print(f"  dashboard: {json.dumps(body, ensure_ascii=False)}")
    check("the answer carries ok, project_id, path, manifest, blocks, fetched_at",
          body.get("ok") is True and body.get("project_id") == "p_repo"
          and body.get("path") == str(repo.resolve())
          and body.get("manifest") == {"exists": False}
          and isinstance(body.get("blocks"), list) and isinstance(body.get("fetched_at"), str),
          list(body))
    check("the blocks are git then gates", [b["id"] for b in body.get("blocks", [])] == ["git", "gates"],
          [b.get("id") for b in body.get("blocks", [])])
    check("the git block carries the real branch and short HEAD",
          any(item.get("label") == "Branch" and item.get("value") == branch
              for item in body["blocks"][0]["result"]["data"]["items"])
          and any(item.get("label") == "HEAD" and item.get("value") == head_short
                  for item in body["blocks"][0]["result"]["data"]["items"]),
          body["blocks"][0]["result"]["data"]["items"])
    dirty_value = next(item["value"] for item in body["blocks"][0]["result"]["data"]["items"]
                       if item["label"] == "Dirty")
    check("the untracked gates file shows up as a changed file", dirty_value != "clean", dirty_value)
    check("the project folder is untouched by the dashboard read", tree(repo) == before,
          set(tree(repo)) ^ set(before))
    cached = dashboard.cache_path("p_repo")
    check("the read writes the cache under plugin-data", cached.is_file(), cached)
    cached_data = json.loads(cached.read_text(encoding="utf-8"))
    check("the cache carries version, project_id, path and blocks keyed by id",
          cached_data.get("version") == 1 and cached_data.get("project_id") == "p_repo"
          and cached_data.get("path") == str(repo.resolve())
          and set(cached_data.get("blocks", {})) == {"git", "gates"}, cached_data.get("blocks"))
    check("state.db is never created", not (home / "state.db").exists())

    response = client.get("/dashboard", params={"project_id": "p_plain"})
    plain_body = response.json()
    check("a project with no git and no gates answers blocks: []",
          response.status_code == 200 and plain_body.get("ok") is True
          and plain_body.get("blocks") == [], plain_body)

    response = client.get("/dashboard", params={"project_id": "p_missing"})
    missing_body = response.json()
    check("a gone folder is folder_missing with HTTP 200 and ok false",
          response.status_code == 200 and missing_body.get("ok") is False
          and missing_body.get("code") == "folder_missing"
          and missing_body.get("blocks") == [], missing_body.get("code"))
    response = client.get("/dashboard", params={"project_id": "p_none"})
    check("a project with no folder is not_a_project with HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "not_a_project", response.json().get("code"))
    response = client.get("/dashboard", params={"project_id": "p_unknown"})
    check("an unknown project is not_a_project",
          response.status_code == 200 and response.json().get("code") == "not_a_project",
          response.json().get("code"))

    for bad in ("", "relative/path", "../etc", "a/b", "..\\etc"):
        response = client.get("/dashboard", params={"project_id": bad})
        check(f"GET /dashboard project_id={bad!r} is 400",
              response.status_code == 400, response.status_code)
    response = client.get("/dashboard")
    check("GET /dashboard without project_id is 400", response.status_code == 400,
          response.status_code)

    # refresh recomputes after the gates file changes and refuses a command in the body.
    marker = SCRATCH / "pwned"
    write_gates(repo, {"verify": {"status": "fail", "exit_code": 1, "summary": "3 failed"}})
    response = client.post("/dashboard/refresh", json={
        "project_id": "p_repo", "command": ["touch", str(marker)],
    })
    refresh_body = response.json()
    print(f"  refresh: {json.dumps(refresh_body, ensure_ascii=False)}")
    check("POST /dashboard/refresh answers ok and blocks",
          response.status_code == 200 and refresh_body.get("ok") is True
          and isinstance(refresh_body.get("blocks"), list), refresh_body.get("ok"))
    gates_refreshed = next(block for block in refresh_body.get("blocks", [])
                           if block.get("id") == "gates")
    verify_item = gates_refreshed["result"]["data"]["items"][0]
    check("refresh recomputes the changed gates file",
          verify_item.get("value") == "EXIT=1" and verify_item.get("tone") == "bad"
          and verify_item.get("hint") == "3 failed", verify_item)
    check("a command in the HTTP body is never run", not marker.exists())
    again = client.post("/dashboard/refresh", json={"project_id": "p_repo"}).json()
    check("refresh is idempotent",
          again.get("ok") is True
          and [b["id"] for b in again.get("blocks", [])] == [b["id"] for b in refresh_body["blocks"]],
          [b.get("id") for b in again.get("blocks", [])])

    response = client.post("/dashboard/refresh", json={"project_id": "p_missing"})
    check("refresh of a gone folder is folder_missing with HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "folder_missing", response.json().get("code"))
    for bad in ("", "relative/path", "../etc", "..\\etc"):
        response = client.post("/dashboard/refresh", json={"project_id": bad})
        check(f"POST /dashboard/refresh project_id={bad!r} is 400",
              response.status_code == 400, response.status_code)

    print(f"\n{len(FAILURES)} failure(s) in {time.monotonic() - started:.1f}s")
    if FAILURES:
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
