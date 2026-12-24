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

    print(f"\n{len(FAILURES)} failure(s) in {time.monotonic() - started:.1f}s")
    if FAILURES:
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
