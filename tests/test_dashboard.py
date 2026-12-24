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

import asyncio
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

    # --- manifest (IMP-102) -------------------------------------------------
    section("read_manifest: valid, defaults, warnings, bad shapes, absent")
    mdir = SCRATCH / "manifest"
    (mdir / ".hermes").mkdir(parents=True, exist_ok=True)
    mfile = mdir / ".hermes" / "dashboard.toml"

    def write_manifest(text: str) -> Path:
        mfile.write_text(text, encoding="utf-8")
        return mfile

    absent = dashboard.read_manifest(str(mdir))
    check("no manifest is ok with exists false and no error",
          absent.get("ok") is True and absent.get("exists") is False
          and absent.get("error") is None and absent.get("warnings") == []
          and absent.get("data") is None, absent)

    valid_manifest = (
        'version = 1\n'
        'extra_top = "ignored"\n\n'
        '[refresh]\n'
        'ttl = 900\n'
        'timeout = 20\n\n'
        '[[blocks]]\n'
        'id = "verify"\n'
        'title = "Gates"\n'
        'kind = "metrics"\n'
        'source = "script"\n'
        'command = ["scripts/verify.sh", "--status"]\n'
        'priority = 10\n'
        'ttl = 300\n'
        'timeout = 15\n'
        'mystery = "x"\n\n'
        '[[blocks]]\n'
        'id = "next"\n'
        'title = "What next"\n'
        'kind = "markdown"\n'
        'source = "skill"\n'
        'skill = "project-dashboard"\n'
        'priority = 50\n\n'
        '[[blocks]]\n'
        'id = "plain"\n'
        'source = "builtin"\n'
    )
    write_manifest(valid_manifest)
    parsed_manifest = dashboard.read_manifest(str(mdir))
    mdata = parsed_manifest.get("data") or {}
    mblocks = {block["id"]: block for block in mdata.get("blocks") or []}
    check("a valid manifest is ok, exists, with a path and mtime",
          parsed_manifest.get("ok") is True and parsed_manifest.get("exists") is True
          and str(parsed_manifest.get("path")) == str(mfile.resolve())
          and isinstance(parsed_manifest.get("mtime"), float), parsed_manifest.get("path"))
    check("valid manifest blocks carry id/title/kind/source/priority/ttl",
          set(mblocks) == {"verify", "next", "plain"}
          and mblocks["verify"]["title"] == "Gates"
          and mblocks["verify"]["source"] == "script"
          and mblocks["verify"]["priority"] == 10 and mblocks["verify"]["ttl"] == 300
          and mblocks["verify"]["command"] == ["scripts/verify.sh", "--status"],
          mblocks.get("verify"))
    check("ttl/timeout defaults come from [refresh], kind defaults to metrics",
          mblocks["next"]["ttl"] == 900 and mblocks["next"]["timeout"] == 20
          and mblocks["next"]["kind"] == "markdown" and mblocks["next"]["skill"] == "project-dashboard"
          and mblocks["plain"]["kind"] == "metrics" and mblocks["plain"]["title"] == "plain"
          and mblocks["plain"]["priority"] == 100, mblocks.get("plain"))
    check("unknown top-level and block fields become warnings",
          any("extra_top" in w for w in parsed_manifest.get("warnings", []))
          and any("mystery" in w for w in parsed_manifest.get("warnings", [])),
          parsed_manifest.get("warnings"))

    def expect_bad(name: str, text: str, needle: str = "") -> None:
        write_manifest(text)
        result = dashboard.read_manifest(str(mdir))
        text_error = str(result.get("error") or "")
        check(name, result.get("ok") is False and result.get("code") == "bad_manifest"
              and result.get("exists") is True and (not needle or needle in text_error)
              and result.get("data") is None, text_error)

    expect_bad("broken TOML is bad_manifest", "version = 1\n[[blocks]]\n", "")
    expect_bad("missing version is bad_manifest", "[[blocks]]\nid = \"a\"\nsource = \"builtin\"\n",
               "version")
    expect_bad("version other than 1 is bad_manifest", "version = 2\n", "version")
    expect_bad("unknown source is bad_manifest with the id",
               'version = 1\n[[blocks]]\nid = "x"\nsource = "shell"\n', "x")
    expect_bad("unknown kind is bad_manifest",
               'version = 1\n[[blocks]]\nid = "k"\nsource = "skill"\nskill = "s"\nkind = "chart"\n',
               "kind")
    expect_bad("duplicate block id is bad_manifest",
               'version = 1\n[[blocks]]\nid = "dup"\nsource = "builtin"\n'
               '[[blocks]]\nid = "dup"\nsource = "builtin"\n', "dup")
    expect_bad("script without command is bad_manifest with the id",
               'version = 1\n[[blocks]]\nid = "s"\nsource = "script"\n', "s")
    expect_bad("command on a non-script block is bad_manifest",
               'version = 1\n[[blocks]]\nid = "k"\nsource = "skill"\nskill = "foo"\n'
               'command = ["x.sh"]\n', "k")
    expect_bad("a command path escaping the project is bad_manifest",
               'version = 1\n[[blocks]]\nid = "esc"\nsource = "script"\n'
               'command = ["../outside.sh"]\n', "outside")
    expect_bad("an absolute command path is bad_manifest",
               'version = 1\n[[blocks]]\nid = "abs"\nsource = "script"\n'
               'command = ["/bin/echo"]\n', "relative")
    expect_bad("missing block id is bad_manifest",
               'version = 1\n[[blocks]]\nsource = "builtin"\n', "id")
    expect_bad("timeout over 120 is bad_manifest",
               'version = 1\n[[blocks]]\nid = "t"\nsource = "builtin"\ntimeout = 121\n', "timeout")
    expect_bad("ttl of zero is bad_manifest",
               'version = 1\n[[blocks]]\nid = "t"\nsource = "builtin"\nttl = 0\n', "ttl")
    write_manifest("version = 1\n" + ("# " + "x" * 100 + "\n") * 400)
    big = dashboard.read_manifest(str(mdir))
    check("a manifest over 32 KiB is bad_manifest",
          big.get("ok") is False and big.get("code") == "bad_manifest"
          and "32 KiB" in str(big.get("error")), big.get("error"))

    mfile.unlink()
    outside_file = outside / "dashboard.toml"
    outside_file.write_text("version = 1\n", encoding="utf-8")
    mfile.symlink_to(outside_file)
    linked = dashboard.read_manifest(str(mdir))
    check("a manifest symlinked outside the project is bad_manifest",
          linked.get("ok") is False and linked.get("code") == "bad_manifest", linked.get("error"))
    mfile.unlink()

    write_manifest(valid_manifest)
    second = SCRATCH / "manifest_second"
    (second / ".hermes").mkdir(parents=True, exist_ok=True)
    found_second = dashboard.read_manifest([str(second), str(mdir)])
    check("the manifest is searched in later project folders too",
          found_second.get("ok") is True and found_second.get("exists") is True
          and str(found_second.get("path")) == str(mfile.resolve()), found_second.get("path"))
    first_manifest = second / ".hermes" / "dashboard.toml"
    first_manifest.write_text('version = 1\n[[blocks]]\nid = "first"\nsource = "builtin"\n',
                              encoding="utf-8")
    preferred = dashboard.read_manifest([str(second), str(mdir)])
    check("the first folder with a manifest wins",
          str(preferred.get("path")) == str(first_manifest.resolve()), preferred.get("path"))

    # --- merge_blocks -------------------------------------------------------
    section("merge_blocks: priority, conflict rank, sort order")
    builtin_git = {"id": "git", "source": "builtin", "priority": 100, "status": "ok",
                   "result": {"v": 1}}
    declared_git = {"id": "git", "source": "script", "priority": 50, "status": "missing"}
    winner = dashboard.merge_blocks([builtin_git], [declared_git])
    check("a smaller priority wins the id conflict",
          len(winner) == 1 and winner[0]["source"] == "script", winner)
    equal_script = {"id": "git", "source": "script", "priority": 100, "status": "missing"}
    winner = dashboard.merge_blocks([builtin_git], [equal_script])
    check("at equal priority script beats builtin",
          winner[0]["source"] == "script", winner[0].get("source"))
    equal_skill = {"id": "git", "source": "skill", "priority": 100, "status": "missing"}
    winner = dashboard.merge_blocks([builtin_git], [equal_skill])
    check("at equal priority builtin beats skill",
          winner[0]["source"] == "builtin", winner[0].get("source"))
    winner = dashboard.merge_blocks([equal_skill], [equal_script])
    check("at equal priority script beats skill",
          winner[0]["source"] == "script", winner[0].get("source"))
    ordered = dashboard.merge_blocks(
        [builtin_git],
        [{"id": "zeta", "source": "builtin", "priority": 5},
         {"id": "alpha", "source": "builtin", "priority": 5}])
    check("blocks sort by priority, keeping declaration order on ties",
          [block["id"] for block in ordered] == ["zeta", "alpha", "git"],
          [block["id"] for block in ordered])

    # --- routes -------------------------------------------------------------
    section("routes: GET /dashboard, POST /dashboard/refresh, refusals")
    write_gates(repo, valid_gates)
    mproj = SCRATCH / "mproj"
    (mproj / "scripts").mkdir(parents=True)
    mproj_script = mproj / "scripts" / "hello.sh"
    mproj_script.write_text(
        "#!/bin/sh\n"
        f"touch {SCRATCH / 'mproj-ran'}\n"
        "printf '%s\\n' '{\"v\":1,\"kind\":\"text\",\"data\":{\"text\":\"hi\"}}'\n",
        encoding="utf-8")
    mproj_script.chmod(0o755)
    (mproj / ".hermes").mkdir(parents=True)
    (mproj / ".hermes" / "dashboard.toml").write_text(
        'version = 1\nnote = "ignored"\n\n'
        '[[blocks]]\n'
        'id = "hello"\n'
        'title = "Hello"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/hello.sh"]\n'
        'priority = 5\n',
        encoding="utf-8")
    mbadproj = SCRATCH / "mbadproj"
    (mbadproj / ".hermes").mkdir(parents=True)
    (mbadproj / ".hermes" / "dashboard.toml").write_text("version = [", encoding="utf-8")
    store.set_projects([
        {"id": "p_repo", "label": "Repo", "paths": [str(repo)]},
        {"id": "p_plain", "label": "Plain", "paths": [str(plain)]},
        {"id": "p_missing", "label": "Missing", "paths": [str(SCRATCH / "gone")]},
        {"id": "p_none", "label": "NoFolder", "paths": []},
        {"id": "p_manifest", "label": "Manifest", "paths": [str(mproj)]},
        {"id": "p_badmanifest", "label": "BadManifest", "paths": [str(mbadproj)]},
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

    # --- manifest routes (IMP-102) ------------------------------------------
    section("routes: GET /dashboard/manifest, manifest in GET /dashboard")
    response = client.get("/dashboard/manifest", params={"path": str(mproj)})
    manifest_body = response.json()
    check("GET /dashboard/manifest answers the parsed manifest",
          response.status_code == 200 and manifest_body.get("ok") is True
          and manifest_body.get("exists") is True
          and isinstance(manifest_body.get("manifest"), dict)
          and [block["id"] for block in manifest_body["manifest"].get("blocks", [])] == ["hello"]
          and isinstance(manifest_body.get("warnings"), list)
          and any("note" in w for w in manifest_body.get("warnings", [])),
          manifest_body.get("warnings"))
    response = client.get("/dashboard/manifest", params={"path": "relative/project"})
    check("a relative manifest path is bad_path with HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "bad_path", response.json().get("code"))
    response = client.get("/dashboard/manifest", params={"path": str(SCRATCH / "gone")})
    check("a missing manifest folder is folder_missing",
          response.status_code == 200 and response.json().get("code") == "folder_missing",
          response.json().get("code"))
    response = client.get("/dashboard/manifest", params={"path": str(mbadproj)})
    check("a broken manifest is bad_manifest with exists true",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "bad_manifest"
          and response.json().get("exists") is True, response.json().get("error"))
    response = client.get("/dashboard/manifest", params={"path": str(plain)})
    check("a folder without a manifest is ok with exists false",
          response.status_code == 200 and response.json().get("ok") is True
          and response.json().get("exists") is False
          and response.json().get("manifest") is None, response.json())

    marker_mproj = SCRATCH / "mproj-ran"
    response = client.get("/dashboard", params={"project_id": "p_manifest"})
    manifest_dash = response.json()
    print(f"  manifest dashboard: {json.dumps(manifest_dash, ensure_ascii=False)}")
    dash_blocks = {block["id"]: block for block in manifest_dash.get("blocks", [])}
    check("GET /dashboard embeds manifest exists/path/mtime/warnings",
          response.status_code == 200 and manifest_dash.get("ok") is True
          and manifest_dash.get("manifest", {}).get("exists") is True
          and manifest_dash["manifest"].get("path") == str(
              (mproj / ".hermes" / "dashboard.toml").resolve())
          and isinstance(manifest_dash["manifest"].get("mtime"), (int, float))
          and isinstance(manifest_dash["manifest"].get("warnings"), list),
          manifest_dash.get("manifest"))
    check("a declared script block is merged as missing without a result",
          dash_blocks.get("hello", {}).get("status") == "missing"
          and dash_blocks.get("hello", {}).get("source") == "script"
          and dash_blocks.get("hello", {}).get("kind") == "text"
          and "result" not in dash_blocks.get("hello", {}), dash_blocks.get("hello"))
    check("GET /dashboard does not run a declared script",
          not marker_mproj.exists())

    response = client.get("/dashboard", params={"project_id": "p_badmanifest"})
    bad_dash = response.json()
    check("a broken manifest makes GET /dashboard bad_manifest with no blocks",
          response.status_code == 200 and bad_dash.get("ok") is False
          and bad_dash.get("code") == "bad_manifest"
          and bad_dash.get("blocks") == []
          and bad_dash.get("manifest", {}).get("error"), bad_dash.get("error"))

    cache_manifest = json.loads(dashboard.cache_path("p_manifest").read_text(encoding="utf-8"))
    check("the cache records the manifest path and mtime",
          cache_manifest.get("manifest", {}).get("path", "").endswith("dashboard.toml")
          and isinstance(cache_manifest.get("manifest", {}).get("mtime"), (int, float))
          and cache_manifest.get("blocks", {}).get("hello", {}).get("status") == "missing",
          cache_manifest.get("manifest"))

    # --- IMP-103: envelope, runner, refresh --------------------------------
    section("parse_envelope: forms, log lines, limits, failures")
    metrics_env = {
        "v": 1, "title": "Gates", "kind": "metrics",
        "data": {"items": [{"label": "verify", "value": "EXIT=0", "tone": "ok",
                            "hint": "507 passed"}]},
        "updated_at": "2026-12-24T13:54:00+03:00",
        "source_url": "artifacts/audit/report.html",
    }
    parsed_env = dashboard.parse_envelope(json.dumps(metrics_env))
    check("a valid metrics envelope parses with result ok",
          parsed_env.get("ok") is True and parsed_env["envelope"]["kind"] == "metrics"
          and parsed_env["envelope"]["data"]["items"][0]["label"] == "verify"
          and parsed_env["envelope"]["source_url"] == "artifacts/audit/report.html",
          parsed_env)
    logged = "starting verify\nsecond log line\n" + json.dumps(metrics_env) + "\n"
    parsed_logged = dashboard.parse_envelope(logged)
    check("log lines before the envelope are ignored",
          parsed_logged.get("ok") is True
          and parsed_logged["envelope"]["kind"] == "metrics", parsed_logged.get("error"))
    for kind_data in (
        {"v": 1, "kind": "table",
         "data": {"columns": ["a", "b"], "rows": [["1", "2"]], "empty": "none"}},
        {"v": 1, "kind": "list", "data": {"items": ["one", {"text": "two", "tone": "warn"}]}},
        {"v": 1, "kind": "text", "data": {"text": "hello"}},
        {"v": 1, "kind": "markdown", "data": {"markdown": "# hello"}},
    ):
        parsed_kind = dashboard.parse_envelope(json.dumps(kind_data))
        check(f"a valid {kind_data['kind']} envelope parses",
              parsed_kind.get("ok") is True, parsed_kind.get("error"))

    bad_cases = [
        ("garbage stdout", "not json at all"),
        ("empty stdout", "   "),
        ("v not 1", json.dumps({**metrics_env, "v": 2})),
        ("unknown kind", json.dumps({"v": 1, "kind": "chart", "data": {}})),
        ("missing data", json.dumps({"v": 1, "kind": "text"})),
        ("title over 80", json.dumps({**metrics_env, "title": "x" * 81})),
        ("metrics over 24 items", json.dumps({"v": 1, "kind": "metrics", "data": {
            "items": [{"label": str(i), "value": "1"} for i in range(25)]}})),
        ("bad tone", json.dumps({"v": 1, "kind": "metrics", "data": {
            "items": [{"label": "a", "value": "1", "tone": "great"}]}})),
        ("table over 8 columns", json.dumps({"v": 1, "kind": "table", "data": {
            "columns": [str(i) for i in range(9)], "rows": []}})),
        ("table over 200 rows", json.dumps({"v": 1, "kind": "table", "data": {
            "columns": ["a"], "rows": [["x"]] * 201}})),
        ("list over 50 items", json.dumps({"v": 1, "kind": "list", "data": {
            "items": ["x"] * 51}})),
        ("text over 16 KiB", json.dumps({"v": 1, "kind": "text", "data": {
            "text": "x" * (16 * 1024 + 1)}})),
        ("markdown over 32 KiB", json.dumps({"v": 1, "kind": "markdown", "data": {
            "markdown": "x" * (32 * 1024 + 1)}})),
        ("source_url escaping", json.dumps({**metrics_env, "source_url": "../secret"})),
        ("source_url absolute", json.dumps({**metrics_env, "source_url": "/etc/passwd"})),
    ]
    for name, text in bad_cases:
        parsed_bad = dashboard.parse_envelope(text)
        check(f"envelope rejects {name}",
              parsed_bad.get("ok") is False and parsed_bad.get("code") == "bad_envelope"
              and isinstance(parsed_bad.get("error"), str), parsed_bad.get("error"))

    section("resolve_command and run_block with scratch scripts")
    sproj = SCRATCH / "sproj"
    (sproj / "scripts").mkdir(parents=True)
    (sproj / ".hermes").mkdir(parents=True)
    scripts = sproj / "scripts"
    ok_count = SCRATCH / "ok.count"
    fail_count = SCRATCH / "fail.count"
    ok_fail_flag = SCRATCH / "ok.fail"

    def write_script(name: str, body: str) -> Path:
        path = scripts / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    ok_payload = json.dumps(metrics_env)
    write_script("ok.sh", (
        "#!/bin/sh\n"
        f"echo x >> {ok_count}\n"
        f"if [ -f {ok_fail_flag} ]; then echo 'deliberate failure' >&2; exit 1; fi\n"
        f"printf '%s\\n' '{ok_payload}'\n"))
    write_script("fail.sh", (
        "#!/bin/sh\n"
        f"echo x >> {fail_count}\n"
        "i=0\n"
        "while [ $i -lt 20 ]; do echo 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' >&2; "
        "i=$((i+1)); done\n"
        "echo 'TAILMARK boom' >&2\n"
        "exit 3\n"))
    write_script("slow.sh", "#!/bin/sh\nsleep 5\necho '{\"v\":1,\"kind\":\"text\",\"data\":{\"text\":\"late\"}}'\n")
    write_script("garbage.sh", "#!/bin/sh\necho 'this is not json'\n")
    write_script("log.sh", (
        "#!/bin/sh\n"
        "echo 'log one'\n"
        "echo 'log two'\n"
        f"printf '%s\\n' '{ok_payload}'\n"))
    write_script("big.sh", (
        "#!/bin/sh\n"
        "dd if=/dev/zero bs=1024 count=300 2>/dev/null | tr '\\000' 'x'\n"))
    (sproj / "scripts" / "outside-link.sh").symlink_to(outside_file)
    outside_script = outside / "outside.sh"
    outside_script.write_text(f"#!/bin/sh\ntouch {SCRATCH / 'outside-ran'}\n", encoding="utf-8")
    outside_script.chmod(0o755)
    (sproj / "scripts" / "escape-link.sh").symlink_to(outside_script)

    resolved_ok = dashboard.resolve_command(str(sproj), ["scripts/ok.sh", "--flag"])
    check("resolve_command resolves a relative script inside the project",
          resolved_ok.get("ok") is True
          and resolved_ok["argv"][0] == str((scripts / "ok.sh").resolve())
          and resolved_ok["argv"][1:] == ["--flag"], resolved_ok)
    for name, argv in (
        ("absolute path", [str(scripts / "ok.sh")]),
        ("parent escape", ["../outside.sh"]),
        ("empty argv", []),
        ("non-string arg", ["scripts/ok.sh", 5]),
        ("symlink escaping", ["scripts/escape-link.sh"]),
    ):
        refused = dashboard.resolve_command(str(sproj), argv)
        check(f"resolve_command refuses {name}",
              refused.get("ok") is False and refused.get("code") == "bad_path", refused)

    ok_run = asyncio.run(dashboard.run_block({"command": ["scripts/ok.sh"]}, str(sproj), 5))
    check("run_block runs a script and returns an ok envelope",
          ok_run.get("status") == "ok" and ok_run.get("exit_code") == 0
          and ok_run["result"]["kind"] == "metrics"
          and isinstance(ok_run.get("duration_ms"), int), ok_run)
    fail_run = asyncio.run(dashboard.run_block({"command": ["scripts/fail.sh"]}, str(sproj), 5))
    fail_tail = str(fail_run.get("error") or "").split(": ", 1)[-1]
    check("a non-zero exit is script_failed with a stderr tail of at most 500 chars",
          fail_run.get("status") == "error" and fail_run.get("code") == "script_failed"
          and fail_run.get("exit_code") == 3 and "TAILMARK" in str(fail_run.get("error"))
          and len(fail_tail) <= 500, (fail_run.get("code"), len(fail_tail)))
    timeout_started = time.monotonic()
    slow_run = asyncio.run(dashboard.run_block({"command": ["scripts/slow.sh"]}, str(sproj), 1))
    timeout_took = time.monotonic() - timeout_started
    check("a timeout is killed and reported as timeout",
          slow_run.get("status") == "error" and slow_run.get("code") == "timeout"
          and timeout_took < 4.0, (slow_run.get("code"), round(timeout_took, 2)))
    garbage_run = asyncio.run(dashboard.run_block({"command": ["scripts/garbage.sh"]}, str(sproj), 5))
    check("garbage stdout is a bad_envelope error",
          garbage_run.get("status") == "error" and garbage_run.get("code") == "bad_envelope"
          and garbage_run.get("result") is None, garbage_run.get("error"))
    log_run = asyncio.run(dashboard.run_block({"command": ["scripts/log.sh"]}, str(sproj), 5))
    check("log lines before the envelope still yield an ok block",
          log_run.get("status") == "ok" and log_run["result"]["kind"] == "metrics", log_run)
    big_run = asyncio.run(dashboard.run_block({"command": ["scripts/big.sh"]}, str(sproj), 5))
    check("stdout over 256 KiB is truncated and an envelope error",
          big_run.get("status") == "error" and big_run.get("code") == "bad_envelope"
          and "256" in str(big_run.get("error")), big_run.get("error"))
    escape_run = asyncio.run(dashboard.run_block(
        {"command": ["scripts/escape-link.sh"]}, str(sproj), 5))
    check("a symlinked script path outside the project is bad_path and never runs",
          escape_run.get("status") == "error" and escape_run.get("code") == "bad_path"
          and not (SCRATCH / "outside-ran").exists(), escape_run.get("error"))
    check("the timeout cap is 120 and the default is 30",
          dashboard._bounded_timeout(500) == 120 and dashboard._bounded_timeout(None) == 30)

    # --- refresh route with block_id ---------------------------------------
    section("POST /dashboard/refresh: block_id, all blocks, errors, runs[]")
    (sproj / ".hermes" / "dashboard.toml").write_text(
        'version = 1\n'
        '[refresh]\n'
        'timeout = 20\n\n'
        '[[blocks]]\n'
        'id = "ok"\n'
        'title = "OK"\n'
        'kind = "metrics"\n'
        'source = "script"\n'
        'command = ["scripts/ok.sh", "--status"]\n'
        'priority = 10\n\n'
        '[[blocks]]\n'
        'id = "fail"\n'
        'title = "Fail"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/fail.sh"]\n'
        'priority = 20\n\n'
        '[[blocks]]\n'
        'id = "junk"\n'
        'title = "Junk"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/garbage.sh"]\n'
        'priority = 30\n\n'
        '[[blocks]]\n'
        'id = "big"\n'
        'title = "Big"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/big.sh"]\n'
        'priority = 40\n\n'
        '[[blocks]]\n'
        'id = "slow"\n'
        'title = "Slow"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/slow.sh"]\n'
        'priority = 45\n'
        'timeout = 1\n\n'
        '[[blocks]]\n'
        'id = "note"\n'
        'kind = "markdown"\n'
        'source = "skill"\n'
        'skill = "project-dashboard"\n'
        'priority = 50\n',
        encoding="utf-8")
    store.set_projects([{"id": "p_scripts", "label": "Scripts", "paths": [str(sproj)]}])
    for counter in (ok_count, fail_count):
        if counter.exists():
            counter.unlink()

    response = client.post("/dashboard/refresh", json={"project_id": "p_scripts", "block_id": "ok"})
    one_body = response.json()
    print(f"  refresh ok: {json.dumps(one_body, ensure_ascii=False)}")
    one_blocks = {block["id"]: block for block in one_body.get("blocks", [])}
    check("refresh with block_id runs only that block",
          response.status_code == 200 and one_body.get("ok") is True
          and one_body.get("ran") == ["ok"] and one_body.get("errors") == {}
          and one_blocks.get("ok", {}).get("status") == "ok"
          and one_blocks.get("ok", {}).get("result", {}).get("kind") == "metrics"
          and one_blocks.get("fail", {}).get("status") == "missing",
          one_body.get("ran"))
    check("only the selected script executed",
          ok_count.exists() and ok_count.read_text().count("x") == 1
          and not fail_count.exists())

    marker_body = SCRATCH / "body-command-ran"
    response = client.post("/dashboard/refresh", json={
        "project_id": "p_scripts", "block_id": "ok",
        "command": ["touch", str(marker_body)]})
    check("a command in the refresh body is ignored",
          response.json().get("ok") is True and not marker_body.exists()
          and ok_count.read_text().count("x") == 2, response.json().get("ran"))

    all_started = time.monotonic()
    response = client.post("/dashboard/refresh", json={"project_id": "p_scripts"})
    all_body = response.json()
    all_took = time.monotonic() - all_started
    all_blocks = {block["id"]: block for block in all_body.get("blocks", [])}
    check("refresh without block_id runs every declared script block in order",
          response.status_code == 200 and all_body.get("ok") is True
          and all_body.get("ran") == ["ok", "fail", "junk", "big", "slow"]
          and sorted(all_body.get("errors", {})) == ["big", "fail", "junk", "slow"]
          and all_took < 8.0, (all_body.get("ran"), round(all_took, 2)))
    check("a failed block is status error with its stderr and does not stop neighbours",
          all_blocks.get("fail", {}).get("status") == "error"
          and "TAILMARK" in str(all_blocks.get("fail", {}).get("error"))
          and all_blocks.get("ok", {}).get("status") == "ok"
          and all_blocks.get("junk", {}).get("status") == "error"
          and all_blocks.get("big", {}).get("status") == "error"
          and all_blocks.get("slow", {}).get("status") == "error"
          and "timed out" in str(all_blocks.get("slow", {}).get("error")),
          all_blocks.get("fail", {}).get("error"))
    check("skill blocks are not run and stay missing",
          all_blocks.get("note", {}).get("status") == "missing"
          and "note" not in all_body.get("ran", []), all_blocks.get("note"))

    ok_fail_flag.write_text("fail next\n", encoding="utf-8")
    response = client.post("/dashboard/refresh", json={"project_id": "p_scripts", "block_id": "ok"})
    errored = response.json()
    errored_blocks = {block["id"]: block for block in errored.get("blocks", [])}
    ok_failed_block = errored_blocks.get("ok", {})
    check("an error keeps the previous ok result beside the error",
          errored.get("ok") is True and "ok" in errored.get("errors", {})
          and ok_failed_block.get("status") == "error"
          and "deliberate failure" in str(ok_failed_block.get("error"))
          and ok_failed_block.get("result", {}).get("kind") == "metrics"
          and ok_failed_block.get("result", {}).get("data", {}).get("items", [{}])[0].get("label")
          == "verify", ok_failed_block)
    ok_fail_flag.unlink()

    cached_scripts = dashboard.load_cache("p_scripts") or {}
    check("the cache keeps runs and input_hash beside the blocks",
          isinstance(cached_scripts.get("runs"), list) and cached_scripts["runs"]
          and cached_scripts.get("blocks", {}).get("ok", {}).get("input_hash"),
          cached_scripts.get("runs", [])[-2:])

    seeded = dashboard.load_cache("p_scripts") or {}
    seeded["runs"] = [{"id": "old", "at": "2026-12-24T00:00:00+03:00",
                       "duration_ms": 1, "exit_code": 0} for _ in range(60)]
    dashboard.save_cache("p_scripts", seeded)
    client.post("/dashboard/refresh", json={"project_id": "p_scripts", "block_id": "ok"})
    trimmed = dashboard.load_cache("p_scripts") or {}
    check("runs[] in the cache is truncated to 50 entries",
          len(trimmed.get("runs", [])) == 50
          and trimmed["runs"][-1].get("id") == "ok"
          and trimmed["runs"][-1].get("exit_code") == 0, len(trimmed.get("runs", [])))

    response = client.post("/dashboard/refresh", json={"project_id": "p_scripts", "block_id": "nope"})
    check("an unknown block_id is unknown_block with HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "unknown_block", response.json().get("code"))
    response = client.post("/dashboard/refresh", json={"project_id": "p_scripts", "block_id": "note"})
    check("a non-script block_id is refused as unknown_block",
          response.status_code == 200 and response.json().get("code") == "unknown_block",
          response.json().get("code"))
    response = client.post("/dashboard/refresh", json={
        "project_id": "p_scripts", "block_id": "../escape"})
    check("a malformed block_id is unknown_block",
          response.status_code == 200 and response.json().get("code") == "unknown_block",
          response.json().get("code"))
    response = client.post("/dashboard/refresh", json={"project_id": "p_badmanifest"})
    check("refreshing a broken manifest is bad_manifest with HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "bad_manifest", response.json().get("code"))

    response = client.get("/dashboard", params={"project_id": "p_scripts"})
    final_blocks = {block["id"]: block for block in response.json().get("blocks", [])}
    check("GET /dashboard serves the cached ok result after refresh",
          response.json().get("ok") is True
          and final_blocks.get("ok", {}).get("status") == "ok"
          and final_blocks.get("ok", {}).get("result", {}).get("kind") == "metrics",
          final_blocks.get("ok", {}).get("status"))

    # --- IMP-105: freshness, stale on read, due ----------------------------
    section("IMP-105: ttl boundary, input_hash, stale on read, /dashboard/due")
    ttl_block = {"id": "x", "status": "ok", "source": "script", "ttl": 60,
                 "updated_at": "2026-12-24T12:00:00+03:00", "input_hash": "same"}
    ttl_fresh = dashboard.decorate_status(ttl_block, "2026-12-24T12:00:59+03:00", "same")
    ttl_exact = dashboard.decorate_status(ttl_block, "2026-12-24T12:01:00+03:00", "same")
    ttl_stale = dashboard.decorate_status(ttl_block, "2026-12-24T12:01:01+03:00", "same")
    check("a block inside ttl stays ok", ttl_fresh.get("status") == "ok", ttl_fresh.get("status"))
    check("a block exactly at its ttl is not stale yet", ttl_exact.get("status") == "ok",
          ttl_exact.get("status"))
    check("a block past ttl reads stale without mutating the input block",
          ttl_stale.get("status") == "stale" and ttl_block.get("status") == "ok",
          (ttl_stale.get("status"), ttl_block.get("status")))
    hash_stale = dashboard.decorate_status(ttl_block, "2026-12-24T12:00:01+03:00", "other")
    check("a changed input hash reads stale before ttl", hash_stale.get("status") == "stale",
          hash_stale.get("status"))
    stale_reason = dashboard.stale_reason(ttl_block, "2026-12-24T12:00:01+03:00", "other")
    check("the stale reason for a changed hash is input", stale_reason == "input", stale_reason)
    missing_old = {**ttl_block, "status": "missing", "updated_at": "2020-01-01T00:00:00+00:00"}
    check("a missing block does not turn stale",
          dashboard.decorate_status(missing_old, "2026-12-24T12:00:01+03:00", "other").get("status")
          == "missing")
    error_old = {**ttl_block, "status": "error", "updated_at": "2020-01-01T00:00:00+00:00"}
    check("an error block can go stale",
          dashboard.decorate_status(error_old, "2026-12-24T12:00:01+03:00", "same").get("status")
          == "stale")

    tproj = SCRATCH / "freshproj"
    tscripts = tproj / "scripts"
    tscripts.mkdir(parents=True)
    (tproj / ".hermes").mkdir(parents=True)
    (tproj / "README.md").write_text("fresh\n", encoding="utf-8")
    tscript = tscripts / "hello.sh"
    tscript.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' '{\"v\":1,\"kind\":\"text\",\"data\":{\"text\":\"fresh\"}}'\n",
        encoding="utf-8")
    tscript.chmod(0o755)
    tmanifest = tproj / ".hermes" / "dashboard.toml"
    tmanifest.write_text(
        'version = 1\n\n'
        '[[blocks]]\n'
        'id = "first"\n'
        'title = "First"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/hello.sh"]\n'
        'priority = 5\n'
        'ttl = 3600\n\n'
        '[[blocks]]\n'
        'id = "second"\n'
        'title = "Second"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/hello.sh"]\n'
        'priority = 10\n'
        'ttl = 3600\n',
        encoding="utf-8")
    git(tproj, "init", "-q")
    git(tproj, "add", "README.md", "scripts/hello.sh", ".hermes/dashboard.toml")
    git(tproj, "commit", "-q", "-m", "initial")
    store.set_projects([
        {"id": "p_ttl", "label": "Fresh", "paths": [str(tproj)]},
        {"id": "p_missing_due", "label": "Missing", "paths": [str(SCRATCH / "gone")]},
    ])

    tmanifest_ns = tmanifest.stat().st_mtime_ns
    tscript_ns = tscript.stat().st_mtime_ns
    hash_base = dashboard.input_hash(str(tproj), tmanifest_ns, tscript_ns)
    check("input_hash is deterministic for the same HEAD, manifest and script mtimes",
          hash_base == dashboard.input_hash(str(tproj), tmanifest_ns, tscript_ns)
          and len(hash_base) == 40, hash_base)
    check("input_hash changes with the script mtime",
          dashboard.input_hash(str(tproj), tmanifest_ns, tscript_ns + 1) != hash_base)
    check("input_hash changes with the manifest mtime",
          dashboard.input_hash(str(tproj), tmanifest_ns + 1, tscript_ns) != hash_base)

    due_before = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("GET /dashboard/due lists never-run script blocks sorted by priority",
          due_before.get("ok") is True
          and due_before.get("due") == [{"id": "first", "reason": "never"},
                                        {"id": "second", "reason": "never"}], due_before)

    ttl_refresh = client.post("/dashboard/refresh", json={"project_id": "p_ttl"}).json()
    check("refresh runs both script blocks of the freshness project",
          ttl_refresh.get("ok") is True and ttl_refresh.get("ran") == ["first", "second"],
          ttl_refresh.get("ran"))
    due_after = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("after POST /dashboard/refresh the due list is empty",
          due_after.get("ok") is True and due_after.get("due") == [], due_after)

    seeded_ttl = dashboard.load_cache("p_ttl") or {}
    seeded_ttl["blocks"]["first"]["updated_at"] = "2020-01-01T00:00:00+00:00"
    dashboard.save_cache("p_ttl", seeded_ttl)
    due_ttl = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("an expired ttl makes the block due with reason ttl",
          due_ttl.get("due") == [{"id": "first", "reason": "ttl"}], due_ttl)
    stale_dash = client.get("/dashboard", params={"project_id": "p_ttl"}).json()
    stale_blocks = {block["id"]: block for block in stale_dash.get("blocks", [])}
    check("GET /dashboard marks the expired block stale",
          stale_blocks.get("first", {}).get("status") == "stale"
          and stale_blocks.get("second", {}).get("status") == "ok",
          {key: value.get("status") for key, value in stale_blocks.items()})
    cached_ttl = dashboard.load_cache("p_ttl") or {}
    check("stale is not written to the cache",
          cached_ttl.get("blocks", {}).get("first", {}).get("status") == "ok",
          cached_ttl.get("blocks", {}).get("first", {}).get("status"))
    client.post("/dashboard/refresh", json={"project_id": "p_ttl"})
    due_clear = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("refresh clears the ttl due list", due_clear.get("due") == [], due_clear)

    head_before = git(tproj, "rev-parse", "HEAD").strip()
    (tproj / "README.md").write_text("fresh\nchanged\n", encoding="utf-8")
    git(tproj, "add", "README.md")
    git(tproj, "commit", "-q", "-m", "move head")
    head_after = git(tproj, "rev-parse", "HEAD").strip()
    check("the scratch project HEAD really moved", head_before != head_after)
    check("input_hash changes when the project HEAD moves",
          dashboard.input_hash(str(tproj), tmanifest_ns, tscript_ns) != hash_base)
    head_dash = client.get("/dashboard", params={"project_id": "p_ttl"}).json()
    head_blocks = {block["id"]: block for block in head_dash.get("blocks", [])}
    check("a new commit makes both script blocks stale",
          head_blocks.get("first", {}).get("status") == "stale"
          and head_blocks.get("second", {}).get("status") == "stale",
          {key: value.get("status") for key, value in head_blocks.items()})
    cached_head = dashboard.load_cache("p_ttl") or {}
    check("the cache keeps status ok after a stale read from a new HEAD",
          cached_head.get("blocks", {}).get("first", {}).get("status") == "ok"
          and cached_head.get("blocks", {}).get("second", {}).get("status") == "ok",
          cached_head.get("blocks", {}).get("first", {}).get("status"))
    due_head = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("a moved HEAD makes both blocks due with reason input sorted by priority",
          due_head.get("due") == [{"id": "first", "reason": "input"},
                                  {"id": "second", "reason": "input"}], due_head)
    client.post("/dashboard/refresh", json={"project_id": "p_ttl"})
    due_head_cleared = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("refresh after a new commit clears the due list",
          due_head_cleared.get("due") == [], due_head_cleared)

    tstat = tmanifest.stat()
    os.utime(tmanifest, ns=(tstat.st_atime_ns, tstat.st_mtime_ns + 2_000_000_000))
    due_manifest = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("touching the manifest mtime makes both blocks due with reason input",
          due_manifest.get("due") == [{"id": "first", "reason": "input"},
                                      {"id": "second", "reason": "input"}], due_manifest)
    manifest_dash = client.get("/dashboard", params={"project_id": "p_ttl"}).json()
    manifest_blocks = {block["id"]: block for block in manifest_dash.get("blocks", [])}
    check("a moved manifest mtime marks the blocks stale",
          manifest_blocks.get("first", {}).get("status") == "stale"
          and manifest_blocks.get("second", {}).get("status") == "stale",
          {key: value.get("status") for key, value in manifest_blocks.items()})
    client.post("/dashboard/refresh", json={"project_id": "p_ttl"})
    due_manifest_cleared = client.get("/dashboard/due", params={"project_id": "p_ttl"}).json()
    check("refresh after a moved manifest clears the due list",
          due_manifest_cleared.get("due") == [], due_manifest_cleared)

    due_gone = client.get("/dashboard/due", params={"project_id": "p_missing_due"}).json()
    check("GET /dashboard/due for a gone folder is folder_missing with due []",
          due_gone.get("ok") is False and due_gone.get("code") == "folder_missing"
          and due_gone.get("due") == [], due_gone.get("code"))
    check("GET /dashboard/due without project_id is 400",
          client.get("/dashboard/due").status_code == 400)
    check("GET /dashboard/due with a relative project_id is 400",
          client.get("/dashboard/due", params={"project_id": "../etc"}).status_code == 400)

    # --- IMP-106: skill blocks and POST /dashboard/block --------------------
    section("IMP-106: skill blocks, POST /dashboard/block, missing without payload")
    skproj = SCRATCH / "skillproj"
    (skproj / "scripts").mkdir(parents=True)
    (skproj / ".hermes").mkdir(parents=True)
    skill_script = skproj / "scripts" / "tick.sh"
    skill_script.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' '{\"v\":1,\"kind\":\"text\",\"data\":{\"text\":\"tick\"}}'\n",
        encoding="utf-8")
    skill_script.chmod(0o755)
    (skproj / ".hermes" / "dashboard.toml").write_text(
        'version = 1\n\n'
        '[[blocks]]\n'
        'id = "next"\n'
        'title = "What next"\n'
        'kind = "markdown"\n'
        'source = "skill"\n'
        'skill = "project-dashboard"\n'
        'priority = 40\n\n'
        '[[blocks]]\n'
        'id = "tick"\n'
        'title = "Tick"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/tick.sh"]\n'
        'priority = 45\n\n'
        '[[blocks]]\n'
        'id = "plain"\n'
        'title = "Plain"\n'
        'source = "builtin"\n'
        'priority = 60\n',
        encoding="utf-8")
    store.set_projects([
        {"id": "p_skill", "label": "Skill", "paths": [str(skproj)]},
        {"id": "p_skill_gone", "label": "Gone", "paths": [str(SCRATCH / "gone")]},
        {"id": "p_skill_none", "label": "None", "paths": []},
        {"id": "p_skill_bad", "label": "BadManifest", "paths": [str(mbadproj)]},
    ])
    skill_tree_before = tree(skproj)

    skill_dash = client.get("/dashboard", params={"project_id": "p_skill"})
    skill_body = skill_dash.json()
    skill_blocks = {block["id"]: block for block in skill_body.get("blocks", [])}
    check("a skill block without a payload is status missing with no result",
          skill_dash.status_code == 200 and skill_body.get("ok") is True
          and skill_blocks.get("next", {}).get("status") == "missing"
          and skill_blocks.get("next", {}).get("source") == "skill"
          and skill_blocks.get("next", {}).get("kind") == "markdown"
          and skill_blocks.get("next", {}).get("skill") == "project-dashboard"
          and "result" not in skill_blocks.get("next", {}),
          skill_blocks.get("next"))
    check("blocks stay ordered by priority", list(skill_blocks) == ["next", "tick", "plain"],
          list(skill_blocks))
    skill_due = client.get("/dashboard/due", params={"project_id": "p_skill"}).json()
    check("GET /dashboard/due lists only script blocks, never the skill block",
          skill_due.get("ok") is True
          and skill_due.get("due") == [{"id": "tick", "reason": "never"}], skill_due)

    skill_payload = {
        "v": 1, "title": "What next", "kind": "markdown",
        "data": {"markdown": "## Next\n- ship IMP-106"},
        "updated_at": "2026-12-24T15:00:00+03:00",
        "source_url": "artifacts/next.html",
    }
    pushed = client.post("/dashboard/block", json={
        "project_id": "p_skill", "block_id": "next", "payload": skill_payload})
    pushed_body = pushed.json()
    print(f"  dashboard block: {json.dumps(pushed_body, ensure_ascii=False)}")
    check("POST /dashboard/block accepts a valid envelope for a skill block",
          pushed.status_code == 200 and pushed_body.get("ok") is True
          and pushed_body.get("block_id") == "next"
          and isinstance(pushed_body.get("updated_at"), str)
          and set(pushed_body) == {"ok", "block_id", "updated_at"}, pushed_body)

    after_push = client.get("/dashboard", params={"project_id": "p_skill"}).json()
    pushed_blocks = {block["id"]: block for block in after_push.get("blocks", [])}
    pushed_next = pushed_blocks.get("next", {})
    check("the pushed skill block appears in GET /dashboard with status ok",
          pushed_next.get("status") == "ok"
          and pushed_next.get("updated_at") == pushed_body.get("updated_at")
          and pushed_next.get("result", {}).get("kind") == "markdown"
          and pushed_next.get("result", {}).get("data", {}).get("markdown")
          == "## Next\n- ship IMP-106"
          and pushed_next.get("result", {}).get("source_url") == "artifacts/next.html",
          pushed_next)
    check("the script and builtin blocks stay missing after the skill push",
          pushed_blocks.get("tick", {}).get("status") == "missing"
          and pushed_blocks.get("plain", {}).get("status") == "missing",
          {key: value.get("status") for key, value in pushed_blocks.items()})
    check("pushing a skill block writes nothing into the project folder",
          tree(skproj) == skill_tree_before)
    skill_cache = dashboard.load_cache("p_skill") or {}
    cached_next = skill_cache.get("blocks", {}).get("next", {})
    check("the cache stores the skill block with source_url and input_hash",
          cached_next.get("status") == "ok"
          and cached_next.get("source_url") == "artifacts/next.html"
          and cached_next.get("result", {}).get("data", {}).get("markdown")
          == "## Next\n- ship IMP-106"
          and isinstance(cached_next.get("input_hash"), str)
          and len(cached_next.get("input_hash")) == 40, cached_next)

    next_manifest = skproj / ".hermes" / "dashboard.toml"
    stat_now = next_manifest.stat()
    os.utime(next_manifest, ns=(stat_now.st_atime_ns, stat_now.st_mtime_ns + 2_000_000_000))
    stale_skill = client.get("/dashboard", params={"project_id": "p_skill"}).json()
    stale_next = {block["id"]: block for block in stale_skill.get("blocks", [])}.get("next", {})
    check("a moved manifest mtime marks the skill block stale and keeps its result",
          stale_next.get("status") == "stale"
          and stale_next.get("result", {}).get("data", {}).get("markdown")
          == "## Next\n- ship IMP-106", stale_next.get("status"))
    stale_due = client.get("/dashboard/due", params={"project_id": "p_skill"}).json()
    check("a stale skill block is still not in GET /dashboard/due",
          stale_due.get("due") == [{"id": "tick", "reason": "never"}], stale_due)
    repushed = client.post("/dashboard/block", json={
        "project_id": "p_skill", "block_id": "next",
        "payload": {**skill_payload, "data": {"markdown": "## Next\n- repushed"}}}).json()
    check("a second push replaces the skill result", repushed.get("ok") is True)
    fresh_skill = client.get("/dashboard", params={"project_id": "p_skill"}).json()
    fresh_next = {block["id"]: block for block in fresh_skill.get("blocks", [])}.get("next", {})
    check("the re-pushed skill block reads ok with the new content",
          fresh_next.get("status") == "ok"
          and fresh_next.get("result", {}).get("data", {}).get("markdown")
          == "## Next\n- repushed", fresh_next.get("status"))

    for name, block_id, expected in (
        ("a declared builtin block is not_a_skill_block", "plain", "not_a_skill_block"),
        ("a declared script block is not_a_skill_block", "tick", "not_a_skill_block"),
        ("an undeclared block is unknown_block", "ghost", "unknown_block"),
        ("a malformed block id is unknown_block", "../next", "unknown_block"),
        ("a missing block id is unknown_block", None, "unknown_block"),
    ):
        body = {"project_id": "p_skill", "payload": skill_payload}
        if block_id is not None:
            body["block_id"] = block_id
        response = client.post("/dashboard/block", json=body)
        check(name, response.status_code == 200 and response.json().get("ok") is False
              and response.json().get("code") == expected, response.json().get("code"))

    for name, payload in (
        ("missing payload", None),
        ("payload is a string", "{\"v\":1}"),
        ("payload v is not 1", {**skill_payload, "v": 2}),
        ("payload without data", {"v": 1, "kind": "markdown"}),
        ("payload over the markdown cap", {
            "v": 1, "kind": "markdown", "data": {"markdown": "x" * (32 * 1024 + 1)}}),
    ):
        response = client.post("/dashboard/block", json={
            "project_id": "p_skill", "block_id": "next", "payload": payload})
        check(f"POST /dashboard/block refuses {name} as bad_payload",
              response.status_code == 200 and response.json().get("ok") is False
              and response.json().get("code") == "bad_payload",
              response.json().get("code"))
    unchanged = client.get("/dashboard", params={"project_id": "p_skill"}).json()
    unchanged_next = {block["id"]: block for block in unchanged.get("blocks", [])}.get("next", {})
    check("a refused payload leaves the previous skill result in place",
          unchanged_next.get("status") == "ok"
          and unchanged_next.get("result", {}).get("data", {}).get("markdown")
          == "## Next\n- repushed", unchanged_next.get("status"))

    for bad in ("", "relative/path", "../etc", "a/b"):
        response = client.post("/dashboard/block", json={
            "project_id": bad, "block_id": "next", "payload": skill_payload})
        check(f"POST /dashboard/block project_id={bad!r} is 400",
              response.status_code == 400, response.status_code)
    check("POST /dashboard/block without project_id is 400",
          client.post("/dashboard/block", json={"block_id": "next"}).status_code == 400)
    gone_push = client.post("/dashboard/block", json={
        "project_id": "p_skill_gone", "block_id": "next", "payload": skill_payload}).json()
    check("POST /dashboard/block for a gone folder is folder_missing with HTTP 200",
          gone_push.get("ok") is False and gone_push.get("code") == "folder_missing",
          gone_push.get("code"))
    none_push = client.post("/dashboard/block", json={
        "project_id": "p_skill_none", "block_id": "next", "payload": skill_payload}).json()
    check("POST /dashboard/block for a project with no folder is not_a_project",
          none_push.get("ok") is False and none_push.get("code") == "not_a_project",
          none_push.get("code"))
    bad_manifest_push = client.post("/dashboard/block", json={
        "project_id": "p_skill_bad", "block_id": "next", "payload": skill_payload}).json()
    check("POST /dashboard/block on a broken manifest is bad_manifest",
          bad_manifest_push.get("ok") is False
          and bad_manifest_push.get("code") == "bad_manifest",
          bad_manifest_push.get("code"))

    # --- IMP-108: history, source_url links, file route, HTML export ---------
    section("IMP-108: history[], /dashboard/history, source_url, /dashboard/file, /dashboard/export")
    histproj = SCRATCH / "histproj"
    (histproj / "scripts").mkdir(parents=True)
    (histproj / ".hermes").mkdir(parents=True)
    hist_script = histproj / "scripts" / "count.sh"
    hist_script.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' '{\"v\":1,\"kind\":\"text\",\"data\":{\"text\":\"value\"}}'\n",
        encoding="utf-8")
    hist_script.chmod(0o755)
    bad_hist_script = histproj / "scripts" / "bad.sh"
    bad_hist_script.write_text("#!/bin/sh\necho boom >&2\nexit 2\n", encoding="utf-8")
    bad_hist_script.chmod(0o755)
    (histproj / ".hermes" / "dashboard.toml").write_text(
        'version = 1\n\n'
        '[[blocks]]\n'
        'id = "count"\n'
        'title = "Count"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/count.sh"]\n'
        'priority = 10\n\n'
        '[[blocks]]\n'
        'id = "bad"\n'
        'title = "Bad"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/bad.sh"]\n'
        'priority = 20\n',
        encoding="utf-8")
    store.set_projects([
        {"id": "p_hist", "label": "History", "paths": [str(histproj)]},
        {"id": "p_hist_gone", "label": "Gone", "paths": [str(SCRATCH / "gone")]},
        {"id": "p_skill", "label": "Skill", "paths": [str(skproj)]},
        {"id": "p_repo", "label": "Repo", "paths": [str(repo)]},
    ])
    fresh_hist = client.get("/dashboard", params={"project_id": "p_hist"}).json()
    fresh_blocks = {block["id"]: block for block in fresh_hist.get("blocks", [])}
    check("a block before its first run has no history in GET /dashboard",
          fresh_blocks.get("count", {}).get("status") == "missing"
          and "history" not in fresh_blocks.get("count", {}), fresh_blocks.get("count"))
    hist_before = client.get("/dashboard/history", params={
        "project_id": "p_hist", "block_id": "count"}).json()
    check("GET /dashboard/history is empty before any run",
          hist_before == {"ok": True, "block_id": "count", "history": []}, hist_before)

    for _ in range(2):
        client.post("/dashboard/refresh", json={"project_id": "p_hist", "block_id": "count"})
    hist_cache = (dashboard.load_cache("p_hist") or {}).get("blocks", {}).get("count", {})
    hist_rows = hist_cache.get("history", [])
    check("two refreshes leave two {at,status,result} history rows",
          len(hist_rows) == 2
          and all(set(row) == {"at", "status", "result"} for row in hist_rows)
          and all(row.get("status") == "ok" and row.get("result", {}).get("kind") == "text"
                  for row in hist_rows)
          and all(isinstance(row.get("at"), str) and row["at"] for row in hist_rows), hist_rows)
    hist_route = client.get("/dashboard/history", params={
        "project_id": "p_hist", "block_id": "count"}).json()
    check("GET /dashboard/history answers the cached rows",
          hist_route.get("ok") is True and hist_route.get("block_id") == "count"
          and hist_route.get("history") == hist_rows, hist_route)
    hist_dash = client.get("/dashboard", params={"project_id": "p_hist"}).json()
    check("GET /dashboard blocks do not carry history",
          all("history" not in block for block in hist_dash.get("blocks", [])),
          [list(block) for block in hist_dash.get("blocks", [])])

    client.post("/dashboard/refresh", json={"project_id": "p_hist", "block_id": "count"})
    three = (dashboard.load_cache("p_hist") or {}).get("blocks", {}).get("count", {}).get("history", [])
    check("a third refresh appends a third history row", len(three) == 3, len(three))

    seeded_hist = dashboard.load_cache("p_hist") or {}
    seeded_hist["blocks"]["count"]["history"] = [
        {"at": f"old-{index}", "status": "ok",
         "result": {"v": 1, "kind": "text", "data": {"text": f"old {index}"}}}
        for index in range(10)
    ]
    dashboard.save_cache("p_hist", seeded_hist)
    client.post("/dashboard/refresh", json={"project_id": "p_hist", "block_id": "count"})
    trimmed_history = (dashboard.load_cache("p_hist") or {}).get("blocks", {}).get("count", {}).get("history", [])
    check("history is capped at 10 and drops the oldest row",
          len(trimmed_history) == 10 and trimmed_history[0].get("at") == "old-1"
          and trimmed_history[-1].get("status") == "ok"
          and trimmed_history[-1].get("result", {}).get("data", {}).get("text") == "value",
          [row.get("at") for row in trimmed_history])

    client.post("/dashboard/refresh", json={"project_id": "p_hist", "block_id": "bad"})
    bad_rows = (dashboard.load_cache("p_hist") or {}).get("blocks", {}).get("bad", {}).get("history", [])
    check("a failed run records an error row with no result",
          len(bad_rows) == 1 and bad_rows[0].get("status") == "error"
          and bad_rows[0].get("result") is None, bad_rows)

    skill_hist = (dashboard.load_cache("p_skill") or {}).get("blocks", {}).get("next", {}).get("history", [])
    check("skill pushes record history rows with the pushed envelope",
          len(skill_hist) >= 2 and all(row.get("status") == "ok" for row in skill_hist)
          and "repushed" in json.dumps(skill_hist[-1].get("result", {})), skill_hist[-1])
    skill_hist_route = client.get("/dashboard/history", params={
        "project_id": "p_skill", "block_id": "next"}).json()
    check("GET /dashboard/history serves a skill block's history",
          skill_hist_route.get("ok") is True and skill_hist_route.get("history") == skill_hist,
          skill_hist_route.get("history"))

    repo_git_before = (dashboard.load_cache("p_repo") or {}).get("blocks", {}).get("git", {}).get("history", [])
    client.get("/dashboard", params={"project_id": "p_repo"})
    repo_git_after = (dashboard.load_cache("p_repo") or {}).get("blocks", {}).get("git", {}).get("history", [])
    client.get("/dashboard", params={"project_id": "p_repo"})
    repo_git_again = (dashboard.load_cache("p_repo") or {}).get("blocks", {}).get("git", {}).get("history", [])
    check("a builtin block records its value once and does not repeat it while unchanged",
          len(repo_git_after) == len(repo_git_again)
          and len(repo_git_after) == max(len(repo_git_before), 1)
          and repo_git_again[-1].get("status") == "ok", (len(repo_git_before), len(repo_git_after)))
    repo_gates_before = (dashboard.load_cache("p_repo") or {}).get("blocks", {}).get("gates", {})
    write_gates(repo, {"verify": {"status": "ok", "exit_code": 0, "summary": "507 reopened again"}})
    client.get("/dashboard", params={"project_id": "p_repo"})
    repo_gates_changed = (dashboard.load_cache("p_repo") or {}).get("blocks", {}).get("gates", {}).get("history", [])
    check("a changed builtin value appends one history row",
          len(repo_gates_changed) >= 2
          and repo_gates_changed[-1].get("result", {}).get("data", {}).get("items", [{}])[0].get("hint")
          == "507 reopened again",
          (repo_gates_changed[-2:], repo_gates_before.get("status")))

    check("GET /dashboard/history without block_id is 400",
          client.get("/dashboard/history", params={"project_id": "p_hist"}).status_code == 400)
    bad_hist_id = client.get("/dashboard/history", params={
        "project_id": "p_hist", "block_id": "../x"}).json()
    check("GET /dashboard/history with a malformed block_id is unknown_block",
          bad_hist_id.get("ok") is False and bad_hist_id.get("code") == "unknown_block",
          bad_hist_id.get("code"))
    check("GET /dashboard/history for an unknown block id is ok with empty history",
          client.get("/dashboard/history", params={
              "project_id": "p_hist", "block_id": "ghost"}).json()
          == {"ok": True, "block_id": "ghost", "history": []})
    gone_hist = client.get("/dashboard/history", params={
        "project_id": "p_hist_gone", "block_id": "count"}).json()
    check("GET /dashboard/history for a gone folder is folder_missing",
          gone_hist.get("ok") is False and gone_hist.get("code") == "folder_missing"
          and gone_hist.get("history") == [], gone_hist.get("code"))
    check("GET /dashboard/history with a malformed project_id is 400",
          client.get("/dashboard/history", params={
              "project_id": "../etc", "block_id": "count"}).status_code == 400)

    # source_url: https, existing relative file, missing/dir/oversize/outside
    srcproj = SCRATCH / "srcproj"
    (srcproj / "scripts").mkdir(parents=True)
    (srcproj / ".hermes").mkdir(parents=True)
    (srcproj / "artifacts").mkdir(parents=True)
    (srcproj / "artifacts" / "report.html").write_text(
        "<!DOCTYPE html><title>report</title><p>artifact body</p>\n", encoding="utf-8")
    (srcproj / "artifacts" / "notes.md").write_text("# notes\nplain text\n", encoding="utf-8")
    (srcproj / "artifacts" / "dir").mkdir()
    (srcproj / "artifacts" / "big.txt").write_text("x" * (512 * 1024 + 1), encoding="utf-8")
    secret_outside = outside / "secret.txt"
    secret_outside.write_text("do not serve\n", encoding="utf-8")
    (srcproj / "artifacts" / "link.txt").symlink_to(secret_outside)
    src_script = srcproj / "scripts" / "src.sh"
    src_script.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  https) url='https://example.com/report' ;;\n"
        "  rel) url='artifacts/report.html' ;;\n"
        "  missing) url='artifacts/nope.html' ;;\n"
        "  dir) url='artifacts/dir' ;;\n"
        "  big) url='artifacts/big.txt' ;;\n"
        "  escape) url='artifacts/link.txt' ;;\n"
        "esac\n"
        "printf '{\"v\":1,\"kind\":\"text\",\"data\":{\"text\":\"%s\"},\"source_url\":\"%s\"}\\n' \"$1\" \"$url\"\n",
        encoding="utf-8")
    src_script.chmod(0o755)
    src_names = ("https", "rel", "missing", "dir", "big", "escape")
    (srcproj / ".hermes" / "dashboard.toml").write_text(
        'version = 1\n\n'
        + "".join(
            '[[blocks]]\n'
            f'id = "{name}"\n'
            f'title = "{name.title()}"\n'
            'kind = "text"\n'
            'source = "script"\n'
            f'command = ["scripts/src.sh", "{name}"]\n'
            f'priority = {(index + 1) * 10}\n\n'
            for index, name in enumerate(src_names)
        ),
        encoding="utf-8")
    store.set_projects([
        {"id": "p_src", "label": "Source", "paths": [str(srcproj)]},
        {"id": "p_hist_gone", "label": "Gone", "paths": [str(SCRATCH / "gone")]},
    ])
    src_refresh = client.post("/dashboard/refresh", json={"project_id": "p_src"}).json()
    check("the source_url fixture blocks all run ok",
          src_refresh.get("ok") is True and src_refresh.get("ran") == list(src_names)
          and src_refresh.get("errors") == {}, (src_refresh.get("ran"), src_refresh.get("errors")))
    src_dash = client.get("/dashboard", params={"project_id": "p_src"}).json()
    src_blocks = {block["id"]: block for block in src_dash.get("blocks", [])}
    check("an https source_url is served as is in GET /dashboard",
          src_blocks.get("https", {}).get("source_url") == "https://example.com/report",
          src_blocks.get("https", {}).get("source_url"))
    check("a relative source_url of an existing file is served",
          src_blocks.get("rel", {}).get("source_url") == "artifacts/report.html",
          src_blocks.get("rel", {}).get("source_url"))
    for name in ("missing", "dir", "big", "escape"):
        check(f"a relative source_url that cannot be served is dropped ({name})",
              "source_url" not in src_blocks.get(name, {}),
              src_blocks.get(name, {}).get("source_url"))
    src_cache = (dashboard.load_cache("p_src") or {}).get("blocks", {})
    check("the cache keeps the raw source_url even when the response drops it",
          src_cache.get("missing", {}).get("source_url") == "artifacts/nope.html",
          src_cache.get("missing", {}).get("source_url"))

    file_ok = client.get("/dashboard/file", params={"project_id": "p_src", "path": "artifacts/report.html"})
    check("GET /dashboard/file serves an html artifact with text/html; charset=utf-8",
          file_ok.status_code == 200
          and file_ok.headers.get("content-type") == "text/html; charset=utf-8"
          and file_ok.headers.get("x-content-type-options") == "nosniff"
          and "artifact body" in file_ok.text,
          (file_ok.status_code, file_ok.headers.get("content-type")))
    md_file = client.get("/dashboard/file", params={"project_id": "p_src", "path": "artifacts/notes.md"})
    check("GET /dashboard/file serves a markdown artifact as plain text",
          md_file.status_code == 200
          and md_file.headers.get("content-type") == "text/plain; charset=utf-8"
          and "plain text" in md_file.text, md_file.headers.get("content-type"))
    dir_file = client.get("/dashboard/file", params={"project_id": "p_src", "path": "artifacts/dir"}).json()
    check("GET /dashboard/file refuses a directory as not_a_file",
          dir_file.get("ok") is False and dir_file.get("code") == "not_a_file", dir_file.get("code"))
    big_file = client.get("/dashboard/file", params={"project_id": "p_src", "path": "artifacts/big.txt"}).json()
    check("GET /dashboard/file refuses a file over 512 KiB as file_too_large",
          big_file.get("ok") is False and big_file.get("code") == "file_too_large",
          big_file.get("code"))
    missing_file = client.get("/dashboard/file", params={
        "project_id": "p_src", "path": "artifacts/nope.html"}).json()
    check("GET /dashboard/file reports a missing file as file_missing",
          missing_file.get("ok") is False and missing_file.get("code") == "file_missing",
          missing_file.get("code"))
    for label, raw_path in (
        ("parent traversal", "../outside/secret.txt"),
        ("absolute path", str(outside / "secret.txt")),
        ("symlink outside", "artifacts/link.txt"),
    ):
        escaped_file = client.get("/dashboard/file", params={
            "project_id": "p_src", "path": raw_path}).json()
        check(f"GET /dashboard/file refuses {label} as bad_path",
              escaped_file.get("ok") is False and escaped_file.get("code") == "bad_path"
              and "do not serve" not in json.dumps(escaped_file), escaped_file.get("code"))
    check("GET /dashboard/file without path is 400",
          client.get("/dashboard/file", params={"project_id": "p_src"}).status_code == 400)
    check("GET /dashboard/file with malformed project_id is 400",
          client.get("/dashboard/file", params={
              "project_id": "../etc", "path": "artifacts/notes.md"}).status_code == 400)
    file_gone = client.get("/dashboard/file", params={
        "project_id": "p_hist_gone", "path": "artifacts/notes.md"}).json()
    check("GET /dashboard/file for a gone folder is folder_missing",
          file_gone.get("ok") is False and file_gone.get("code") == "folder_missing",
          file_gone.get("code"))

    # HTML export: all five kinds, priority order, standalone, empty_dashboard
    expproj = SCRATCH / "expproj"
    (expproj / "scripts").mkdir(parents=True)
    (expproj / ".hermes").mkdir(parents=True)
    exp_script = expproj / "scripts" / "kind.sh"
    exp_script.write_text(
        r"""#!/bin/sh
case "$1" in
  metrics) printf '%s\n' '{"v":1,"title":"Metrics","kind":"metrics","data":{"items":[{"label":"verify","value":"EXIT=0","tone":"ok","hint":"507 passed"},{"label":"dirty","value":"2 changed","tone":"warn"}]}}' ;;
  table) printf '%s\n' '{"v":1,"title":"Table","kind":"table","data":{"columns":["Name","State"],"rows":[["cella","ok"],["cellb","warn"]]}}' ;;
  list) printf '%s\n' '{"v":1,"title":"List","kind":"list","data":{"items":[{"text":"first item","hint":"hint one"},"second item"]}}' ;;
  text) printf '%s\n' '{"v":1,"title":"Text","kind":"text","data":{"text":"a < b & c"}}' ;;
  markdown) printf '%s\n' '{"v":1,"title":"Markdown","kind":"markdown","data":{"markdown":"## Next\n\n- ship IMP-108\n- keep it short"}}' ;;
esac
""",
        encoding="utf-8")
    exp_script.chmod(0o755)
    (expproj / ".hermes" / "dashboard.toml").write_text(
        'version = 1\n\n'
        '[[blocks]]\n'
        'id = "never"\n'
        'title = "Never"\n'
        'kind = "markdown"\n'
        'source = "skill"\n'
        'skill = "project-dashboard"\n'
        'priority = 1\n\n'
        '[[blocks]]\n'
        'id = "markdown"\n'
        'title = "Markdown"\n'
        'kind = "markdown"\n'
        'source = "script"\n'
        'command = ["scripts/kind.sh", "markdown"]\n'
        'priority = 50\n\n'
        '[[blocks]]\n'
        'id = "metrics"\n'
        'title = "Metrics"\n'
        'kind = "metrics"\n'
        'source = "script"\n'
        'command = ["scripts/kind.sh", "metrics"]\n'
        'priority = 10\n\n'
        '[[blocks]]\n'
        'id = "table"\n'
        'title = "Table"\n'
        'kind = "table"\n'
        'source = "script"\n'
        'command = ["scripts/kind.sh", "table"]\n'
        'priority = 20\n\n'
        '[[blocks]]\n'
        'id = "list"\n'
        'title = "List"\n'
        'kind = "list"\n'
        'source = "script"\n'
        'command = ["scripts/kind.sh", "list"]\n'
        'priority = 30\n\n'
        '[[blocks]]\n'
        'id = "text"\n'
        'title = "Text"\n'
        'kind = "text"\n'
        'source = "script"\n'
        'command = ["scripts/kind.sh", "text"]\n'
        'priority = 40\n',
        encoding="utf-8")
    store.set_projects([
        {"id": "p_export", "label": "Export", "paths": [str(expproj)]},
        {"id": "p_export_gone", "label": "Gone", "paths": [str(SCRATCH / "gone")]},
        {"id": "p_plain", "label": "Plain", "paths": [str(plain)]},
    ])
    exp_refresh = client.post("/dashboard/refresh", json={"project_id": "p_export"}).json()
    check("the export fixture runs all five kind blocks",
          exp_refresh.get("ok") is True and exp_refresh.get("errors") == {}
          and sorted(exp_refresh.get("ran", [])) == ["list", "markdown", "metrics", "table", "text"],
          exp_refresh.get("ran"))
    exp_resp = client.get("/dashboard/export", params={"project_id": "p_export"})
    exp_html = exp_resp.text
    check("GET /dashboard/export answers text/html; charset=utf-8",
          exp_resp.status_code == 200
          and exp_resp.headers.get("content-type") == "text/html; charset=utf-8"
          and exp_resp.headers.get("x-content-type-options") == "nosniff",
          (exp_resp.status_code, exp_resp.headers.get("content-type")))
    lower_html = exp_html.lower()
    check("the export is one standalone document with inline CSS and no script or external resource",
          exp_html.startswith("<!DOCTYPE html>") and "<style>" in lower_html
          and "</style>" in lower_html and "<script" not in lower_html
          and "<link" not in lower_html and "@import" not in lower_html
          and "src=" not in lower_html, exp_html[:80])
    positions = [exp_html.find(title) for title in ("Metrics", "Table", "List", "Text", "Markdown")]
    check("the export renders blocks in priority order and skips blocks with no data",
          all(pos > 0 for pos in positions) and positions == sorted(positions)
          and "Never" not in exp_html, positions)
    check("the export renders every kind: metrics chips, table rows, list items, escaped text and markdown",
          "EXIT=0" in exp_html and "507 passed" in exp_html
          and "<table>" in exp_html and "<th>Name</th>" in exp_html and "<td>cella</td>" in exp_html
          and "first item" in exp_html and "hint one" in exp_html
          and "a &lt; b &amp; c" in exp_html and "a < b & c" not in exp_html
          and "<h4>Next</h4>" in exp_html and "<li>ship IMP-108</li>" in exp_html,
          (("EXIT=0" in exp_html), ("<table>" in exp_html), ("a &lt; b &amp; c" in exp_html)))
    exp_empty = client.get("/dashboard/export", params={"project_id": "p_plain"})
    exp_empty_body = exp_empty.json()
    check("GET /dashboard/export for a project with no data blocks answers empty_dashboard as JSON",
          exp_empty.status_code == 200
          and exp_empty.headers.get("content-type", "").startswith("application/json")
          and exp_empty_body.get("ok") is False
          and exp_empty_body.get("code") == "empty_dashboard", exp_empty_body)
    exp_gone = client.get("/dashboard/export", params={"project_id": "p_export_gone"}).json()
    check("GET /dashboard/export for a gone folder is folder_missing",
          exp_gone.get("ok") is False and exp_gone.get("code") == "folder_missing",
          exp_gone.get("code"))
    exp_unknown = client.get("/dashboard/export", params={"project_id": "p_unknown"}).json()
    check("GET /dashboard/export for an unknown project is not_a_project",
          exp_unknown.get("ok") is False and exp_unknown.get("code") == "not_a_project",
          exp_unknown.get("code"))
    check("GET /dashboard/export without project_id is 400",
          client.get("/dashboard/export").status_code == 400)
    check("GET /dashboard/export with malformed project_id is 400",
          client.get("/dashboard/export", params={"project_id": "../etc"}).status_code == 400)

    print(f"\n{len(FAILURES)} failure(s) in {time.monotonic() - started:.1f}s")
    if FAILURES:
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
