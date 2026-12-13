#!/usr/bin/env python3
"""Handoff: the durable note, its index, and the one-shot injection.

A handoff is the one piece of a session that outlives it: a Markdown file inside the project folder,
indexed in board.db, and handed to the next chat opened in that project exactly once. This suite
proves each of those three sentences against real files and a real board database.

What it proves, in order:

  * ``render_note``: the six sections in the order the architecture doc fixes, the metadata line, the
    title, ``_not recorded_`` for an empty section, and a section cut at 8 000 characters;
  * ``note_path``: the date in the name, a Russian slug, a Latin slug, an empty title, the 40 character
    cut, and the ``.md`` suffix;
  * ``write_note``: parents created, the body written, no temp file left behind, an occupied path
    answered as ``-2`` (and a third as ``-3``) with the first file's bytes untouched, a body over
    64 KiB refused, and a target that is not ``.md`` refused;
  * ``inside``: inside a folder, outside it, ``..``, and a symlinked notes directory that points
    elsewhere;
  * the ``handoff`` table: set/get/latest, the upsert by session id, one claim per note, the session's
    own note never handed back, and an empty project id (the board's home bucket) never injected;
  * the routes: ``POST /board/handoff`` writes into the project folder and answers the path, a second
    POST of the same session indexes the second file, ``GET /board/handoff`` filters by project,
    ``GET /handoff/note`` answers the text and refuses a session with no index row, an explicit path
    outside the folder is ``bad_path``, an oversized note is ``too_large``, a body without a session
    is 400 and a field of the wrong type is 422;
  * the ``pcc_handoff`` tool writes a note for the calling session and answers ok/path/note;
  * ``pre_llm_call`` injects the note once — the second call in the same session carries none — and
    ``handoff_context.off`` switches it off without touching the card injection.

Plain Python like the other suites: no pytest, no network, a scratch home and a scratch project folder
under ``PCC_HANDOFF_SCRATCH`` (rebuilt on every run), never the real plugin data.

    python3 tests/test_handoff.py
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
from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN = Path(__file__).resolve().parent.parent
SCRATCH = Path(os.environ.get("PCC_HANDOFF_SCRATCH",
                              Path.home() / ".hermes" / "cache" / "scratch" / "pcc-handoff"))
FAILURES: list[str] = []

SECTIONS = ("## Goal", "## Decisions", "## Changes", "## Open questions", "## Next steps", "## Links")


def check(name: str, condition: bool, detail: Any = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {name}{f' — {detail}' if detail else ''}")
    if not condition:
        FAILURES.append(name)


def section(title: str) -> None:
    print(f"\n== {title} ".ljust(78, "="))


def load(name: str, path: Path):
    """Import a plugin module the way the plugin loader does: as a package with a search path."""
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=[str(path.parent)])
    if spec is None or spec.loader is None:
        sys.exit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    module.__path__ = [str(path.parent)]
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def section_body(text: str, heading: str) -> str:
    """The lines between one ``## heading`` and the next heading."""
    marker = f"{heading}\n"
    start = text.find(marker)
    if start < 0:
        return ""
    start += len(marker)
    end = text.find("\n## ", start)
    return text[start:] if end < 0 else text[start:end]


def main() -> int:
    home = (SCRATCH / "home").resolve()
    if home == (Path.home() / ".hermes").resolve():
        sys.exit("refusing to run against the real ~/.hermes; point PCC_HANDOFF_SCRATCH elsewhere")
    shutil.rmtree(SCRATCH, ignore_errors=True)
    project = SCRATCH / "project"
    project.mkdir(parents=True)
    (SCRATCH / "project-two").mkdir(parents=True)
    (SCRATCH / "outside").mkdir(parents=True)
    (home / "plugin-data" / "project-command-center").mkdir(parents=True)
    os.environ["HERMES_HOME"] = str(home)
    os.environ["TERMINAL_CWD"] = str(project)
    print(f"HERMES_HOME={home}")
    print(f"project:   {project}")

    handoff = load("pcc_handoff_under_test", PLUGIN / "handoff.py")
    store = load("pcc_handoff_store", PLUGIN / "board_store.py")

    # --- render -------------------------------------------------------------
    section("render_note / six sections, metadata, empties, the section cap")
    fields = {
        "title": "Ship the handoff",
        "session_id": "20261213_101010_abc123",
        "project": "pcc",
        "branch": "feat/session-actions-and-providers",
        "when": datetime(2026, 12, 13, 10, 30, 0),
        "goal": "Make what a session learned survive the session.",
        "decisions": ["A file, not a summary", "Archive stays the user's move"],
        "changes": ["handoff.py", "board_store.py: the handoff table"],
        "open_questions": [],
        "next_steps": ["Open the menu item", "Watch the first real handoff"],
        "links": ["https://github.com/NyllRE/project-command-center/pull/12"],
    }
    text = handoff.render_note(fields)
    print(text)
    headings = [line for line in text.splitlines() if line.startswith("#")]
    check("the title is the first heading", headings[:1] == ["# Ship the handoff"], headings[:1])
    check("all six sections, in order",
          headings[1:] == list(SECTIONS), headings[1:])
    check("the metadata line names session, project, branch and when",
          "session: 20261213_101010_abc123 · project: pcc · "
          "branch: feat/session-actions-and-providers · when: 2026-12-13T10:30:00" in text,
          text.splitlines()[1])
    check("items render as bullets", "- A file, not a summary" in section_body(text, "## Decisions"),
          section_body(text, "## Decisions"))
    check("the goal is one paragraph, not a bullet",
          section_body(text, "## Goal").strip() == "Make what a session learned survive the session.",
          section_body(text, "## Goal"))
    check("an empty section says _not recorded_, not nothing",
          section_body(text, "## Open questions").strip() == "_not recorded_",
          section_body(text, "## Open questions"))
    check("a filled section never says _not recorded_",
          "_not recorded_" not in section_body(text, "## Next steps"))
    check("the note ends with one newline", text.endswith("\n") and not text.endswith("\n\n"))

    sparse = handoff.render_note({"title": "Sparse", "goal": "only the goal"})
    check("a note with one field still carries all six headings",
          [line for line in sparse.splitlines() if line.startswith("## ")] == list(SECTIONS),
          [line for line in sparse.splitlines() if line.startswith("## ")])
    check("a missing branch and project read as dashes",
          "project: - · branch: -" in sparse, sparse.splitlines()[1])
    check("a title of whitespace falls back", handoff.render_note({"title": "  "}).startswith("# Handoff"))

    huge = handoff.render_note({"title": "Huge", "changes": ["x" * 12000]})
    huge_body = section_body(huge, "## Changes")
    check("a big section is cut at 8000 characters", len(huge_body) <= 8000, len(huge_body))
    check("and says it was cut", huge_body.endswith("…"), huge_body[-8:])
    check("the sections after it are still there", "## Open questions" in huge)

    summary = handoff.summary_text(fields)
    check("summary is one line with the goal and the first next steps",
          "\n" not in summary and "Make what a session learned" in summary
          and "Next: Open the menu item" in summary, summary)
    check("summary is capped at 400 characters",
          len(handoff.summary_text({"goal": "word " * 400})) <= 400,
          len(handoff.summary_text({"goal": "word " * 400})))

    # --- naming -------------------------------------------------------------
    section("note_path / date, slug, extension")
    day = date(2026, 12, 13)
    russian = handoff.note_path(project, day, "Передать контекст в новую сессию")
    print(f"  russian: {russian}")
    check("a project note lives in .hermes/handoffs",
          russian.parent == project / ".hermes" / "handoffs", russian.parent)
    check("the date leads the name", russian.name.startswith("2026-12-13-"), russian.name)
    check("a Russian title keeps a readable slug",
          russian.name == "2026-12-13-передать-контекст-в-новую-сессию.md", russian.name)
    check("the extension is .md", russian.suffix == ".md")

    latin = handoff.note_path(project, datetime(2026, 1, 2, 3, 4), "  Fix: the // Handoff  ")
    check("punctuation and repeated separators collapse",
          latin.name == "2026-01-02-fix-the-handoff.md", latin.name)
    check("an empty title is 'handoff'",
          handoff.note_path(project, day, "").name == "2026-12-13-handoff.md",
          handoff.note_path(project, day, "").name)
    check("a title that is only punctuation is 'handoff' too",
          handoff.note_path(project, day, "— / —").name == "2026-12-13-handoff.md",
          handoff.note_path(project, day, "— / —").name)
    long_slug = handoff.note_path(project, day, "y" * 100).name
    check("the slug is cut at 40 characters",
          long_slug == "2026-12-13-" + "y" * 40 + ".md" and len(long_slug) == 54, len(long_slug))
    check("slugify is lowercase", handoff.slugify("MiXeD Case") == "mixed-case")
    check("an ISO string is a date too", handoff.note_day("2026-03-04T10:00:00") == "2026-03-04")

    # --- writing ------------------------------------------------------------
    section("write_note / parents, atomic, never overwrites, 64 KiB, .md only")
    target = SCRATCH / "write" / "2026-12-13-note.md"
    first = handoff.write_note(target, "# hello\n")
    check("the parents are created and the path answered", first == target and target.is_file(), first)
    check("the bytes are the bytes", target.read_text("utf-8") == "# hello\n")
    leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    check("no temp file is left behind", leftovers == [], leftovers)

    second = handoff.write_note(target, "# second\n")
    check("an occupied path answers -2", second.name == "2026-12-13-note-2.md", second.name)
    check("and the first file is untouched", target.read_text("utf-8") == "# hello\n")
    check("the second file holds the new body", second.read_text("utf-8") == "# second\n")
    third = handoff.write_note(target, "# third\n")
    check("a third write answers -3", third.name == "2026-12-13-note-3.md", third.name)

    exact = SCRATCH / "write" / "exact.md"
    handoff.write_note(exact, "z" * (64 * 1024))
    check("exactly 64 KiB is accepted", exact.is_file() and exact.stat().st_size == 64 * 1024)
    try:
        handoff.write_note(SCRATCH / "write" / "toobig.md", "z" * (64 * 1024 + 1))
        check("a body over 64 KiB is refused", False, "no exception")
    except handoff.HandoffError as exc:
        check("a body over 64 KiB is refused", True, str(exc)[:60])
    check("and nothing was written for it", not (SCRATCH / "write" / "toobig.md").exists())
    try:
        handoff.write_note(SCRATCH / "write" / "note.txt", "# x\n")
        check("a target that is not .md is refused", False, "no exception")
    except handoff.HandoffError:
        check("a target that is not .md is refused", True)

    # --- containment --------------------------------------------------------
    section("inside / .. and symlinks resolve to where they point")
    notes = project / ".hermes" / "handoffs"
    notes.mkdir(parents=True, exist_ok=True)
    made = handoff.write_note(notes / "2026-12-13-made.md", "# made\n")
    check("a note in the project's own folder is inside", handoff.inside(made, [project]) is True)
    outside_file = SCRATCH / "outside" / "elsewhere.md"
    outside_file.write_text("# elsewhere\n", encoding="utf-8")
    check("a file outside the folder is not", handoff.inside(outside_file, [project]) is False)
    check("a .. path is judged by where it lands",
          handoff.inside(notes / ".." / ".." / ".." / "outside" / "elsewhere.md", [project]) is False)
    check("and a .. path that stays inside is fine",
          handoff.inside(notes / ".." / "handoffs" / "2026-12-13-made.md", [project]) is True)
    link = project / "linked"
    if not link.exists():
        link.symlink_to(SCRATCH / "outside")
    check("a file through a symlinked directory is outside",
          handoff.inside(link / "elsewhere.md", [project]) is False)
    check("an empty folder list trusts nothing", handoff.inside(made, []) is False)

    # --- the index ----------------------------------------------------------
    section("board_store / set, get, latest, upsert, claim")
    store.set_projects([{"id": "pcc", "label": "Project Command Center", "paths": [str(project)]},
                        {"id": "pcc-two", "label": "Second", "paths": [str(SCRATCH / "project-two")]}])
    store.set_handoff("s-writer", "pcc", str(made), "Made", "Goal: made it")
    row = store.get_handoff("s-writer")
    print(f"  get_handoff: {row}")
    check("a row comes back whole",
          row is not None and row["path"] == str(made) and row["project_id"] == "pcc"
          and row["summary"] == "Goal: made it" and row["injected_at"] is None, row)
    check("an unknown session is None", store.get_handoff("s-nobody") is None)
    check("latest is that row", (store.latest_handoff("pcc") or {}).get("session_id") == "s-writer")
    check("an empty project id has no latest note", store.latest_handoff("") is None)

    store.set_handoff("s-writer", "pcc", str(second), "Made again", "Goal: made it twice")
    rows = store.handoffs("pcc")
    check("a second index write for one session is an upsert, not a second row",
          len([r for r in rows if r["session_id"] == "s-writer"]) == 1,
          [r["session_id"] for r in rows])
    check("and the row follows the newer file",
          store.get_handoff("s-writer")["path"] == str(second), store.get_handoff("s-writer")["path"])
    check("the index sorts newest first", rows[0]["session_id"] == "s-writer", rows[0]["session_id"])

    store.set_handoff("s-older", "pcc", str(made), "Older", "Goal: older",
                      created_at=1.0)
    claims = store.claim_handoff_for_session("s-new", "pcc")
    print(f"  claim: {claims}")
    check("a claim answers the newest un-injected note", (claims or {}).get("session_id") == "s-writer",
          claims)
    check("and marks it injected", (store.get_handoff("s-writer") or {}).get("injected_at") is not None,
          store.get_handoff("s-writer"))
    check("the same session claiming again gets nothing",
          store.claim_handoff_for_session("s-new", "pcc") is None)
    check("the receiving session is marked as already handed a note",
          store.has_handoff_claim("s-new") is True and store.has_handoff_claim("s-nobody") is False)
    check("a session's own note is never handed back",
          store.claim_handoff_for_session("s-older", "pcc") is None)
    check("another session still picks up the older pending note",
          (store.claim_handoff_for_session("s-later", "pcc") or {}).get("session_id") == "s-older",
          store.get_handoff("s-older"))
    check("the home bucket (empty project id) gets nothing",
          store.claim_handoff_for_session("s-fresh", "") is None)
    check("a project with no note claims nothing",
          store.claim_handoff_for_session("s-fresh", "pcc-two") is None)
    check("and that session was not marked as handed one",
          store.has_handoff_claim("s-fresh") is False)

    # --- the routes ---------------------------------------------------------
    section("routes / POST /board/handoff, GET /board/handoff, GET /handoff/note")
    api = load("pcc_handoff_api", PLUGIN / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    # Capture the broadcasts instead of reaching a gateway that is not running here (a real
    # broadcast_plugin_event boots the gateway's own machinery when no gateway is up).
    events: list[tuple[str, str, Any]] = []
    try:
        import hermes_cli.plugin_events as plugin_events
        plugin_events.broadcast_plugin_event = (
            lambda name, event, payload: events.append((name, event, payload)) or 1)
    except Exception:
        pass

    body = {
        "session_id": "20261213_202020_route1",
        "project_id": "pcc",
        "title": "Route note",
        "goal": "Write the note from the route.",
        "decisions": ["One writer for the note", "The route indexes it"],
        "changes": ["dashboard/plugin_api.py"],
        "open_questions": [],
        "next_steps": ["Ship S4b", "Read it back"],
        "links": ["https://example.com/pr"],
    }
    reply = client.post("/board/handoff", json=body)
    payload = reply.json()
    print(f"  POST: {json.dumps(payload, default=str)}")
    check("POST answers 200 and ok", reply.status_code == 200 and payload.get("ok") is True,
          payload.get("code"))
    check("the path is inside the project's handoff folder",
          payload["path"].startswith(str(project / ".hermes" / "handoffs")), payload.get("path"))
    check("and the file is there", Path(payload["path"]).is_file())
    check("the note names the session and the project",
          "session: 20261213_202020_route1" in Path(payload["path"]).read_text("utf-8")
          and "project: pcc" in Path(payload["path"]).read_text("utf-8"))
    check("the index holds the same path",
          (store.get_handoff("20261213_202020_route1") or {}).get("path") == payload["path"])
    check("the write broadcasts board.changed kind=handoff",
          any(event == "board.changed" and (fields or {}).get("kind") == "handoff"
              for _, event, fields in events), events[-1:])
    check("the answer names the session and the project",
          payload.get("session_id") == "20261213_202020_route1" and payload.get("project_id") == "pcc")

    again = client.post("/board/handoff", json={**body, "next_steps": ["Only this one changed"]}).json()
    print(f"  POST again: {json.dumps(again, default=str)}")
    check("a second POST for one session answers ok", again.get("ok") is True, again.get("code"))
    check("and writes a second file, never overwriting the first",
          again["path"] != payload["path"] and again["path"].endswith("-2.md")
          and Path(payload["path"]).is_file(), again.get("path"))
    check("the index follows the second file",
          (store.get_handoff("20261213_202020_route1") or {}).get("path") == again["path"])

    other = client.post("/board/handoff", json={"session_id": "s-two-note", "project_id": "pcc-two",
                                                "goal": "A note in the other project"}).json()
    check("a project with a folder writes there", other.get("ok") is True
          and str(other.get("path", "")).startswith(str(SCRATCH / "project-two")), other.get("path"))
    homeless = client.post("/board/handoff", json={"session_id": "s-no-project",
                                                   "goal": "A chat with no project"}).json()
    check("a chat with no project writes into the hermes notes folder",
          homeless.get("ok") is True and str(homeless.get("path", "")).startswith(str(home / "handoffs")),
          homeless.get("path"))

    listed = client.get("/board/handoff", params={"project_id": "pcc"}).json()
    check("GET /board/handoff answers ok", listed.get("ok") is True, listed.get("code"))
    ids = {row["session_id"] for row in listed.get("handoffs") or []}
    check("it filters by project", "20261213_202020_route1" in ids and "s-no-project" not in ids,
          sorted(ids))
    check("every row carries the index fields",
          all({"session_id", "project_id", "path", "title", "summary", "created_at", "injected_at"}
              <= set(row) for row in listed.get("handoffs") or []), (listed.get("handoffs") or [{}])[0])
    everything = client.get("/board/handoff").json()
    check("no project filter answers every note",
          len(everything.get("handoffs") or []) >= len(listed.get("handoffs") or []),
          len(everything.get("handoffs") or []))

    note = client.get("/handoff/note", params={"session_id": "20261213_202020_route1"}).json()
    check("GET /handoff/note answers the text",
          note.get("ok") is True and note.get("path") == again["path"]
          and note["text"].startswith("# Route note"), str(note)[:120])
    check("the text is capped at 8 KiB", len(note.get("text") or "") <= 8000)
    absent = client.get("/handoff/note", params={"session_id": "s-no-such-session"}).json()
    check("a session with no index row is no_handoff, with no path",
          absent.get("ok") is False and absent.get("code") == "no_handoff"
          and "path" not in absent, absent)

    escaped = client.post("/board/handoff", json={"session_id": "s-escape", "project_id": "pcc",
                                                  "goal": "hi",
                                                  "path": str(SCRATCH / "outside" / "x.md")}).json()
    check("a path outside the project is bad_path",
          escaped.get("ok") is False and escaped.get("code") == "bad_path", escaped.get("code"))
    check("and nothing was written there", not (SCRATCH / "outside" / "x.md").exists())
    traversal = client.post("/board/handoff", json={
        "session_id": "s-escape", "project_id": "pcc", "goal": "hi",
        "path": str(project / ".hermes" / "handoffs" / ".." / ".." / ".." / "outside" / "y.md")}).json()
    check("a .. path is bad_path too",
          traversal.get("ok") is False and traversal.get("code") == "bad_path", traversal.get("code"))
    wrong_suffix = client.post("/board/handoff", json={
        "session_id": "s-escape", "project_id": "pcc", "goal": "hi",
        "path": str(project / "notes.txt")}).json()
    check("a path that is not .md is bad_path",
          wrong_suffix.get("ok") is False and wrong_suffix.get("code") == "bad_path",
          wrong_suffix.get("code"))

    too_big = client.post("/board/handoff", json={"session_id": "s-huge", "project_id": "pcc",
                                                  "title": "T" * (70 * 1024), "goal": "one line"})
    check("an oversized note is too_large, HTTP 200",
          too_big.status_code == 200
          and too_big.json().get("code") == "too_large", too_big.json().get("code"))
    wide = client.post("/board/handoff", json={"session_id": "s-wide", "project_id": "pcc",
                                               "goal": "z" * (70 * 1024)}).json()
    wide_path = Path(wide.get("path") or "/dev/null")
    check("a huge section is cut by the 8000 character cap instead, so the note still fits",
          wide.get("ok") is True and wide_path.is_file() and wide_path.stat().st_size < 64 * 1024,
          wide.get("code") if wide.get("ok") is not True else wide_path.stat().st_size)
    no_session = client.post("/board/handoff", json={"goal": "no session here"})
    check("a body without a session_id is 400", no_session.status_code == 400, no_session.status_code)
    bad_field = client.post("/board/handoff", json={"session_id": "s-bad", "decisions": 5})
    check("a field of the wrong type is 422", bad_field.status_code == 422, bad_field.status_code)

    # --- the tool -----------------------------------------------------------
    section("tool / pcc_handoff writes this session's note")
    plugin = load("pcc_handoff_plugin", PLUGIN / "__init__.py")
    recorded: dict[str, list] = {"tools": [], "hooks": []}

    class Ctx:
        def register_tool(self, *, name, toolset, schema, handler, description, emoji=None):
            recorded["tools"].append(name)

        def register_hook(self, name, callback, *, hold_stream=False):
            recorded["hooks"].append(name)

    plugin.register(Ctx())
    print(f"  tools: {recorded['tools']}")
    check("register() binds the four tools", recorded["tools"] == [
        "pcc_board", "pcc_set_status", "pcc_work_item", "pcc_handoff"], recorded["tools"])
    check("and still the two hooks", recorded["hooks"] == ["pre_llm_call", "post_tool_call"],
          recorded["hooks"])

    tool = json.loads(plugin._pcc_handoff({
        "goal": "Hand the context over from the tool.",
        "decisions": ["Use the shared writer"],
        "changes": ["__init__.py"],
        "open_questions": [],
        "next_steps": ["Open a new chat and read it"],
        "title": "Tool note",
    }, session_id="20261213_303030_tool1"))
    print(f"  tool: {json.dumps(tool, default=str)}")
    check("the tool answers ok with a path", tool.get("ok") is True and bool(tool.get("path")),
          tool.get("code"))
    check("the path is in the project folder",
          str(tool.get("path", "")).startswith(str(project / ".hermes" / "handoffs")), tool.get("path"))
    check("the project came from the session's folder", tool.get("project_id") == "pcc",
          tool.get("project_id"))
    check("the note names the archiving step",
          tool.get("note") == "Ask the user to archive this chat from the board when they are done.",
          tool.get("note"))
    check("the index holds it",
          (store.get_handoff("20261213_303030_tool1") or {}).get("path") == tool.get("path"))
    check("nothing archived or deleted: the answer only asks", "archive" in tool.get("note", ""))
    no_session = json.loads(plugin._pcc_handoff({"goal": "no session"}))
    check("the tool without a session refuses",
          no_session.get("ok") is False and no_session.get("code") == "no_session",
          no_session.get("code"))

    # --- the hook -----------------------------------------------------------
    section("pre_llm_call / the handoff once, its own kill file")
    hooks = load("pcc_handoff_hooks", PLUGIN / "hooks.py")
    fresh = handoff.write_note(notes / "2026-12-13-hook-note.md", handoff.render_note({
        "title": "Hook note", "session_id": "s-hook-writer", "project": "pcc",
        "goal": "A note the hook should inject.", "next_steps": ["Open a new chat"]}))
    store.set_handoff("s-hook-writer", "pcc", str(fresh), "Hook note",
                      "A note the hook should inject. — Next: Open a new chat")

    first_call = hooks.pre_llm_call(session_id="20261214_101010_hook1")
    text = (first_call or {}).get("context", "")
    print(f"  first: {text!r}")
    check("the first call carries the handoff", "Handoff of this project" in text, text[-160:])
    check("it names the note's path", str(fresh) in text)
    check("it names the date", "from 2026-12-13" in text, text[-160:])
    check("it carries the summary", "A note the hook should inject." in text)
    check("and the card is still there", text.startswith("Board:"), text[:40])

    second_call = hooks.pre_llm_call(session_id="20261214_101010_hook1")
    second_text = (second_call or {}).get("context", "")
    print(f"  second: {second_text[:80]!r}")
    check("the second call in the same session carries no handoff",
          "Handoff of this project" not in second_text, second_text[-120:])
    check("but the card is still injected", second_text.startswith("Board:"), second_text[:40])
    check("and the note is recorded as injected",
          (store.get_handoff("s-hook-writer") or {}).get("injected_at") is not None)

    section("pre_llm_call / the kill file and the independence of the two parts")
    again_note = handoff.write_note(notes / "2026-12-13-killed.md", handoff.render_note({
        "title": "Killed note", "session_id": "s-hook-writer-2", "project": "pcc",
        "goal": "This one must not be injected while the switch is off."}))
    store.set_handoff("s-hook-writer-2", "pcc", str(again_note), "Killed note", "off")
    kill = hooks.handoff_kill_file()
    kill.write_text("", encoding="utf-8")
    try:
        killed = (hooks.pre_llm_call(session_id="20261214_202020_hook2") or {}).get("context", "")
        print(f"  killed: {killed[:100]!r}")
        check("handoff_context.off stops the handoff", "Handoff of this project" not in killed)
        check("and the card still arrives", killed.startswith("Board:"))
        check("nothing was claimed while it was off",
              (store.get_handoff("s-hook-writer-2") or {}).get("injected_at") is None)
    finally:
        kill.unlink(missing_ok=True)

    section("pre_llm_call / a killed card does not cost the handoff")
    card_kill = hooks.card_kill_file()
    card_kill.write_text("", encoding="utf-8")
    try:
        only_handoff = (hooks.pre_llm_call(session_id="20261214_303030_hook3") or {}).get("context", "")
        print(f"  card off: {only_handoff[:120]!r}")
        check("the handoff is injected with the card switched off",
              "Handoff of this project" in only_handoff)
        check("and the card is not", not only_handoff.startswith("Board:"))
    finally:
        card_kill.unlink(missing_ok=True)

    print()
    if FAILURES:
        print(f"FAILED: {len(FAILURES)} check(s)")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())