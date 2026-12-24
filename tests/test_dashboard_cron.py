#!/usr/bin/env python3
"""Dashboard cron harness (IMP-109): module helpers and the four cron routes.

Plain Python like the other suites: no pytest, no network, no real ``hermes cron`` call. A
stand-in ``hermes`` script under the scratch folder records its argv as JSON lines and prints a
configured stdout with a configured exit code; ``HERMES_CRON_BIN`` points the module at it.
Everything lives under ``PCC_CRON_SCRATCH`` (a throwaway ``HERMES_HOME``), so the real
``~/.hermes/cron/jobs.json`` and real plugin data are never read or written.

    python3 tests/test_dashboard_cron.py
"""

from __future__ import annotations

import sys as _sys

_sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

import _bootstrap  # noqa: E402,F401  finds the Hermes tree and a sandbox home

import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN = Path(__file__).resolve().parent.parent
SCRATCH = Path(os.environ.get("PCC_CRON_SCRATCH",
                              Path.home() / ".hermes" / "cache" / "scratch" / "pcc-dashboard-cron"))
FAILURES: list[str] = []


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


def tree(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def main() -> int:
    started = time.monotonic()
    home = (SCRATCH / "home").resolve()
    if home == (Path.home() / ".hermes").resolve():
        sys.exit("refusing to run against the real ~/.hermes; point PCC_CRON_SCRATCH elsewhere")
    shutil.rmtree(SCRATCH, ignore_errors=True)
    home.mkdir(parents=True)
    (home / "plugin-data" / "project-command-center").mkdir(parents=True)
    os.environ["HERMES_HOME"] = str(home)
    print(f"HERMES_HOME={home}")

    repo = SCRATCH / "repo"
    plain = SCRATCH / "plain"
    for folder in (repo, plain):
        folder.mkdir(parents=True)
    # A marker inside the project folder proves nothing writes there.
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    (plain / "README.md").write_text("plain\n", encoding="utf-8")

    fake_bin = SCRATCH / "bin" / "hermes"
    fake_bin.parent.mkdir(parents=True)
    fake_bin.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "log = os.environ.get('FAKE_CRON_ARGV_LOG')\n"
        "if log:\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "out = os.environ.get('FAKE_CRON_STDOUT', '')\n"
        "if out:\n"
        "    sys.stdout.write(out)\n"
        "sys.exit(int(os.environ.get('FAKE_CRON_EXIT', '0')))\n",
        encoding="utf-8")
    fake_bin.chmod(0o755)
    arglog = SCRATCH / "argv.jsonl"

    def set_fake(exit_code: int = 0, stdout: str = "", bin_path: Any = None) -> None:
        os.environ["HERMES_CRON_BIN"] = str(bin_path if bin_path is not None else fake_bin)
        os.environ["FAKE_CRON_ARGV_LOG"] = str(arglog)
        os.environ["FAKE_CRON_EXIT"] = str(exit_code)
        os.environ["FAKE_CRON_STDOUT"] = stdout

    def reset_log() -> None:
        if arglog.exists():
            arglog.unlink()

    def argv_log() -> list[list[str]]:
        if not arglog.exists():
            return []
        return [json.loads(line) for line in
                arglog.read_text(encoding="utf-8").splitlines() if line.strip()]

    def write_jobs(jobs: list[dict[str, Any]]) -> Path:
        path = home / "cron" / "jobs.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"jobs": jobs, "updated_at": "2026-12-24T00:00:00+03:00"},
                                   ensure_ascii=False), encoding="utf-8")
        return path

    def jobs_file() -> Path:
        return home / "cron" / "jobs.json"

    set_fake()
    cron = load("pcc_cron_test", PLUGIN / "dashboard_cron.py")
    store = load("pcc_cron_store", PLUGIN / "board_store.py")
    api = load("pcc_cron_api", PLUGIN / "dashboard" / "plugin_api.py")
    print(f"dashboard_cron.py: {cron.__file__}")

    # --- module helpers ------------------------------------------------------
    section("valid_schedule, default_prompt, settings round trip")
    for good in ("30m", "1h", "6h", "every 2h", "every 1d", "0 9 * * *", "*/5 * * * *",
                 "0 */6 * * *"):
        check(f"valid_schedule accepts {good!r}", cron.valid_schedule(good) is True)
    for bad in ("", "   ", "1x", "every", "every x", "0 9 * *", "0 9 * * * *", "a b c d e",
                "0 9 1 1 1; rm -rf /", None, 60):
        check(f"valid_schedule refuses {bad!r}", cron.valid_schedule(bad) is False)

    folder_text = str(repo.resolve())
    prompt_agent = cron.default_prompt("p_repo", folder_text, True)
    print(f"  prompt(agent=True): {prompt_agent}")
    check("agent prompt names the project, folder, gateway URL and token path",
          "p_repo" in prompt_agent and folder_text in prompt_agent
          and "127.0.0.1:9119" in prompt_agent
          and "dashboard_session_token" in prompt_agent, prompt_agent)
    check("agent prompt carries the due/refresh/block algorithm and skill",
          "/dashboard/due" in prompt_agent and "/dashboard/refresh" in prompt_agent
          and "/dashboard/block" in prompt_agent
          and "project-dashboard" in prompt_agent, prompt_agent)
    prompt_script = cron.default_prompt("p_repo", folder_text, False)
    print(f"  prompt(agent=False): {prompt_script}")
    check("script-only prompt has refresh but no skill-block push",
          "/dashboard/refresh" in prompt_script and "/dashboard/block" not in prompt_script
          and "project-dashboard" not in prompt_script, prompt_script)

    expected_settings_path = home / "plugin-data" / "project-command-center" / "cron" / "p_s.json"
    check("settings_path is plugin-data/cron/<project_id>.json",
          cron.settings_path("p_s").resolve() == expected_settings_path.resolve(),
          cron.settings_path("p_s"))
    check("settings_path refuses escaping ids",
          all(_raises(cron.settings_path, bad) is True
              for bad in ("", "../x", "a/b", ".x")))
    check("missing settings read as None", cron.load_settings("p_s") is None)
    written = cron.save_settings("p_s", {"enabled": True, "schedule": "30m", "agent_blocks": False})
    check("save_settings round trips", cron.load_settings("p_s") == {
        "enabled": True, "schedule": "30m", "agent_blocks": False}, cron.load_settings("p_s"))
    left = [p.name for p in written.parent.iterdir() if p.name.endswith(".tmp")]
    check("no temp file survives a successful settings save", left == [], left)
    written.write_text("{broken", encoding="utf-8")
    check("a corrupt settings file reads as None", cron.load_settings("p_s") is None)
    cron.settings_path("p_s").unlink()

    # --- routes --------------------------------------------------------------
    store.set_projects([
        {"id": "p_repo", "label": "Repo", "paths": [str(repo)]},
        {"id": "p_plain", "label": "Plain", "paths": [str(plain)]},
        {"id": "p_gone", "label": "Gone", "paths": [str(SCRATCH / "gone")]},
        {"id": "p_none", "label": "NoFolder", "paths": []},
    ])
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    write_jobs([])
    before_tree = {name: tree(SCRATCH / name) for name in ("repo", "plain")}

    section("GET /dashboard/cron: no job, defaults, available")
    response = client.get("/dashboard/cron", params={"project_id": "p_repo"})
    body = response.json()
    print(f"  GET no job: {json.dumps(body, ensure_ascii=False)}")
    check("GET answers 200 with ok true", response.status_code == 200 and body.get("ok") is True)
    check("job is null and project_id is echoed",
          body.get("job") is None and body.get("project_id") == "p_repo", body.get("job"))
    check("settings are the defaults when no settings file and no job",
          body.get("settings") == {"enabled": False, "schedule": "1h", "agent_blocks": True},
          body.get("settings"))
    check("defaults carry deliver local and the deterministic job name",
          body.get("defaults") == {"enabled": False, "schedule": "1h", "agent_blocks": True,
                                   "deliver": "local", "job_name": "pcc-dashboard-p_repo"},
          body.get("defaults"))
    check("available reports the CLI and its bin",
          body.get("available") == {"cli": True, "bin": str(fake_bin)},
          body.get("available"))
    check("presets are the four values with labels",
          [p.get("value") for p in body.get("presets", [])] == ["30m", "1h", "6h", "0 9 * * *"]
          and all(p.get("label") for p in body.get("presets", [])), body.get("presets"))

    section("POST /dashboard/cron: create with and without agent blocks")
    reset_log()
    before_jobs = jobs_file().read_bytes()
    response = client.post("/dashboard/cron", json={
        "project_id": "p_repo", "enabled": True, "schedule": "1h", "agent_blocks": True})
    created = response.json()
    print(f"  create: {json.dumps(created, ensure_ascii=False)}")
    calls = argv_log()
    expected_create = [
        "cron", "create", "1h", cron.default_prompt("p_repo", folder_text, True),
        "--name", "pcc-dashboard-p_repo", "--workdir", folder_text,
        "--deliver", "local", "--skill", "project-dashboard",
    ]
    check("create answers ok true", response.status_code == 200 and created.get("ok") is True,
          created.get("code"))
    check("create argv matches schedule, prompt, --name, --workdir, --deliver local, --skill",
          calls == [expected_create], calls)
    check("create response carries the updated settings",
          created.get("settings") == {"enabled": True, "schedule": "1h", "agent_blocks": True},
          created.get("settings"))
    check("jobs.json was not written by the plugin", jobs_file().read_bytes() == before_jobs)
    saved = json.loads(cron.settings_path("p_repo").read_text(encoding="utf-8"))
    check("settings were cached under plugin-data/cron",
          saved == {"enabled": True, "schedule": "1h", "agent_blocks": True}, saved)
    got = client.get("/dashboard/cron", params={"project_id": "p_repo"}).json()
    check("GET reads back the saved settings",
          got.get("settings") == {"enabled": True, "schedule": "1h", "agent_blocks": True},
          got.get("settings"))

    reset_log()
    plain_text = str(plain.resolve())
    response = client.post("/dashboard/cron", json={
        "project_id": "p_plain", "enabled": True, "schedule": "30m", "agent_blocks": False})
    created_plain = response.json()
    calls = argv_log()
    expected_plain = [
        "cron", "create", "30m", cron.default_prompt("p_plain", plain_text, False),
        "--name", "pcc-dashboard-p_plain", "--workdir", plain_text, "--deliver", "local",
    ]
    check("create without agent_blocks omits --skill",
          response.status_code == 200 and created_plain.get("ok") is True
          and calls == [expected_plain], calls)

    section("existing job: GET shape, settings fallback, edit + pause/resume")
    cron.settings_path("p_repo").unlink()
    base_job = {
        "id": "job123", "name": "pcc-dashboard-p_repo", "prompt": "old prompt",
        "skills": ["project-dashboard"], "skill": None,
        "schedule": {"kind": "interval", "minutes": 60, "display": "every 60m"},
        "schedule_display": "every 60m", "enabled": True, "state": "scheduled",
        "next_run_at": "2026-12-24T17:00:00+03:00", "last_run_at": "2026-12-24T16:00:00+03:00",
        "last_status": "ok", "last_error": None, "workdir": folder_text, "deliver": "local",
    }
    write_jobs([base_job])
    body = client.get("/dashboard/cron", params={"project_id": "p_repo"}).json()
    print(f"  GET with job: {json.dumps(body, ensure_ascii=False)}")
    job = body.get("job") or {}
    check("GET reports the job fields from jobs.json",
          job.get("id") == "job123" and job.get("name") == "pcc-dashboard-p_repo"
          and job.get("schedule_display") == "every 60m" and job.get("enabled") is True
          and job.get("state") == "scheduled" and job.get("next_run_at") == base_job["next_run_at"]
          and job.get("last_run_at") == base_job["last_run_at"]
          and job.get("last_status") == "ok" and job.get("last_error") is None
          and job.get("prompt") == "old prompt" and job.get("workdir") == folder_text
          and job.get("skills") == ["project-dashboard"], job)
    check("without a settings file settings come from the job",
          body.get("settings") == {"enabled": True, "schedule": "1h", "agent_blocks": True},
          body.get("settings"))

    reset_log()
    response = client.post("/dashboard/cron", json={
        "project_id": "p_repo", "enabled": False, "schedule": "6h", "agent_blocks": False})
    edited = response.json()
    calls = argv_log()
    print(f"  edit: {calls}")
    expected_edit = [
        ["cron", "edit", "job123", "--schedule", "6h",
         "--prompt", cron.default_prompt("p_repo", folder_text, False),
         "--name", "pcc-dashboard-p_repo", "--deliver", "local", "--workdir", folder_text,
         "--remove-skill", "project-dashboard"],
        ["cron", "pause", "job123"],
    ]
    check("edit invokes cron edit then cron pause when disabled",
          response.status_code == 200 and edited.get("ok") is True
          and calls == expected_edit, calls)
    check("edit updates the cached settings",
          edited.get("settings") == {"enabled": False, "schedule": "6h", "agent_blocks": False},
          edited.get("settings"))

    job_no_skill = {**base_job, "skills": [], "enabled": False, "state": "paused",
                    "schedule": {"kind": "cron", "expr": "0 9 * * *", "display": "0 9 * * *"},
                    "schedule_display": "0 9 * * *"}
    write_jobs([job_no_skill])
    reset_log()
    response = client.post("/dashboard/cron", json={
        "project_id": "p_repo", "enabled": True, "schedule": "0 9 * * *", "agent_blocks": True})
    edited2 = response.json()
    calls = argv_log()
    expected_edit2 = [
        ["cron", "edit", "job123", "--schedule", "0 9 * * *",
         "--prompt", cron.default_prompt("p_repo", folder_text, True),
         "--name", "pcc-dashboard-p_repo", "--deliver", "local", "--workdir", folder_text,
         "--add-skill", "project-dashboard"],
        ["cron", "resume", "job123"],
    ]
    check("edit invokes --add-skill and cron resume when enabled",
          response.status_code == 200 and edited2.get("ok") is True
          and calls == expected_edit2, calls)
    check("edit with cron expression saves it",
          edited2.get("settings") == {"enabled": True, "schedule": "0 9 * * *",
                                      "agent_blocks": True}, edited2.get("settings"))
    check("GET falls back to schedule_display when settings file is absent",
          _unlink_ok(cron.settings_path("p_repo"))
          and client.get("/dashboard/cron", params={"project_id": "p_repo"}).json()
          .get("settings", {}).get("schedule") == "0 9 * * *")

    section("run and remove")
    write_jobs([base_job])
    reset_log()
    response = client.post("/dashboard/cron/run", json={"project_id": "p_repo"})
    ran = response.json()
    check("run answers ok, job_id and ran true with cron run argv",
          response.status_code == 200 and ran == {"ok": True, "job_id": "job123", "ran": True}
          and argv_log() == [["cron", "run", "job123"]], (ran, argv_log()))
    response = client.post("/dashboard/cron/run", json={"project_id": "p_none"})
    check("run for a project with no folder is not_a_project at HTTP 200",
          response.status_code == 200 and response.json().get("code") == "not_a_project",
          response.json())
    # p_plain has a folder but no job.
    response = client.post("/dashboard/cron/run", json={"project_id": "p_plain"})
    check("run without a job answers no_job",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "no_job", response.json())
    response = client.post("/dashboard/cron/remove", json={"project_id": "p_plain"})
    check("remove without a job answers no_job",
          response.status_code == 200 and response.json().get("code") == "no_job",
          response.json())

    cron.save_settings("p_repo", {"enabled": True, "schedule": "1h", "agent_blocks": True})
    reset_log()
    response = client.post("/dashboard/cron/remove", json={"project_id": "p_repo"})
    removed = response.json()
    check("remove answers ok removed with cron remove argv",
          response.status_code == 200 and removed == {"ok": True, "removed": True}
          and argv_log() == [["cron", "remove", "job123"]], (removed, argv_log()))
    check("remove drops the cached settings", not cron.settings_path("p_repo").exists())

    section("refusals: bad_schedule, cron_failed, cli_unavailable, missing project, 400")
    write_jobs([base_job])
    reset_log()
    response = client.post("/dashboard/cron", json={
        "project_id": "p_repo", "enabled": True, "schedule": "wat", "agent_blocks": True})
    check("bad_schedule is HTTP 400 with ok false and code",
          response.status_code == 400 and response.json().get("ok") is False
          and response.json().get("code") == "bad_schedule"
          and response.json().get("error"), (response.status_code, response.json()))
    check("bad_schedule never calls hermes", argv_log() == [], argv_log())

    set_fake(exit_code=1, stdout="")
    response = client.post("/dashboard/cron", json={
        "project_id": "p_repo", "enabled": True, "schedule": "1h", "agent_blocks": True})
    check("a failing hermes create/edit answers cron_failed at HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "cron_failed"
          and response.json().get("error"), response.json())
    response = client.post("/dashboard/cron/run", json={"project_id": "p_repo"})
    check("a failing hermes run answers cron_failed at HTTP 200",
          response.status_code == 200 and response.json().get("code") == "cron_failed",
          response.json())
    response = client.post("/dashboard/cron/remove", json={"project_id": "p_repo"})
    check("a failing hermes remove answers cron_failed at HTTP 200",
          response.status_code == 200 and response.json().get("code") == "cron_failed",
          response.json())
    set_fake(exit_code=0, stdout="")

    missing_bin = SCRATCH / "bin" / "missing-hermes"
    set_fake(bin_path=missing_bin)
    body = client.get("/dashboard/cron", params={"project_id": "p_repo"}).json()
    check("GET reports available.cli false and bin null when hermes is missing",
          body.get("available") == {"cli": False, "bin": None}, body.get("available"))
    check("GET still reports the job from jobs.json without a CLI",
          (body.get("job") or {}).get("id") == "job123", body.get("job"))
    reset_log()
    response = client.post("/dashboard/cron", json={
        "project_id": "p_repo", "enabled": True, "schedule": "1h", "agent_blocks": True})
    check("POST save without a CLI answers cli_unavailable at HTTP 200",
          response.status_code == 200 and response.json().get("ok") is False
          and response.json().get("code") == "cli_unavailable", response.json())
    response = client.post("/dashboard/cron/run", json={"project_id": "p_repo"})
    check("POST run without a CLI answers cli_unavailable",
          response.status_code == 200 and response.json().get("code") == "cli_unavailable",
          response.json())
    response = client.post("/dashboard/cron/remove", json={"project_id": "p_repo"})
    check("POST remove without a CLI answers cli_unavailable",
          response.json().get("code") == "cli_unavailable", response.json())
    check("no hermes call happened while the CLI was unavailable", argv_log() == [], argv_log())
    set_fake()

    for pid, code in (("p_unknown", "not_a_project"), ("p_gone", "folder_missing"),
                      ("p_none", "not_a_project")):
        response = client.get("/dashboard/cron", params={"project_id": pid})
        check(f"GET {pid} is {code} at HTTP 200",
              response.status_code == 200 and response.json().get("ok") is False
              and response.json().get("code") == code,
              (response.status_code, response.json()))
        response = client.post("/dashboard/cron", json={
            "project_id": pid, "enabled": True, "schedule": "1h", "agent_blocks": True})
        check(f"POST {pid} is {code} at HTTP 200",
              response.status_code == 200 and response.json().get("code") == code,
              response.json())

    for bad in ("", "relative/path", "../etc", "a/b"):
        response = client.get("/dashboard/cron", params={"project_id": bad})
        check(f"GET project_id={bad!r} is 400", response.status_code == 400,
              response.status_code)
        response = client.post("/dashboard/cron", json={"project_id": bad, "schedule": "1h"})
        check(f"POST /dashboard/cron project_id={bad!r} is 400",
              response.status_code == 400, response.status_code)
        response = client.post("/dashboard/cron/run", json={"project_id": bad})
        check(f"POST /dashboard/cron/run project_id={bad!r} is 400",
              response.status_code == 400, response.status_code)
        response = client.post("/dashboard/cron/remove", json={"project_id": bad})
        check(f"POST /dashboard/cron/remove project_id={bad!r} is 400",
              response.status_code == 400, response.status_code)
    check("GET /dashboard/cron without project_id is 400",
          client.get("/dashboard/cron").status_code == 400)
    check("POST /dashboard/cron without project_id is 400",
          client.post("/dashboard/cron", json={}).status_code == 400)

    check("no state.db was created", not (home / "state.db").exists())
    for name in ("repo", "plain"):
        check(f"project folder {name} is untouched",
              tree(SCRATCH / name) == before_tree[name],
              set(tree(SCRATCH / name)) ^ set(before_tree[name]))

    print(f"\n{'FAILED: ' + ', '.join(FAILURES) if FAILURES else 'all checks passed'}"
          f" in {time.monotonic() - started:.2f}s")
    return 1 if FAILURES else 0


def _raises(func: Any, value: str) -> bool:
    try:
        func(value)
    except ValueError:
        return True
    return False


def _unlink_ok(path: Path) -> bool:
    if path.exists():
        path.unlink()
    return True


if __name__ == "__main__":
    sys.exit(main())
