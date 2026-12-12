#!/usr/bin/env python3
"""The board card's fence: revision, generation, hidden and project_id, read from state.db.

A board card can only act on its session if it can name the row: ``session.mutate`` is fenced by
``expected_revision`` (plus ``expected_generation`` on the destructive verbs), Hide/Unhide and
Archive/Restore have to print the state the row is actually in, and Unbind only exists for a session
that is bound to a project. ``session.list`` — where every card's row comes from — carries none of
them, so the plugin reads them from the store that owns the row and puts them on the card.

What this suite proves, in order:

  * a card built from a real ``state.db`` carries the four fields, with the values the row holds;
  * the same fields ride the project-resolved card shape (``card_for_project``);
  * a session with no row, and a home with no ``state.db`` at all, answer ``None`` for every field
    instead of raising: the board loses no row over a read it could not make;
  * ``/sessions/labels`` carries them in its ``sessions`` map, which is what a menu asks before it
    offers a fenced verb, and ``/sessions/archived`` carries them on every row it lists.

Plain Python like the other suites: no pytest, no network, a scratch home under
``PCC_SESSION_ACTIONS_SCRATCH`` (rebuilt on every run) and never the real plugin data.

    python3 tests/test_session_actions.py
"""

from __future__ import annotations

import sys as _sys

_sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

import _bootstrap  # noqa: E402,F401  finds the Hermes tree and a sandbox home

import importlib.util
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

PLUGIN = Path(__file__).resolve().parent.parent
SCRATCH = Path(os.environ.get("PCC_SESSION_ACTIONS_SCRATCH",
                              Path.home() / ".hermes" / "cache" / "scratch" / "pcc-session-actions"))
FAILURES: list[str] = []
STATE_FIELDS = ("revision", "generation", "hidden", "project_id")

# The session this suite acts on, in the gateway's own id shape so `/sessions/labels` will look it up.
LINKED = "20261112_101010_abc123"
ARCHIVED = "20261112_111111_def456"
NO_ROW = "20261112_121212_aaa999"


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {name}{f' :: {detail}' if detail else ''}")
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


def build_state_db(path: Path) -> None:
    """A real ``state.db`` through the published surface, then the one row this suite fences.

    ``create_session`` writes the schema and the row; the fence columns are stamped with plain SQL
    because no public call sets a revision (a runtime turn does), and this suite is about reading
    them back, not about how a turn bumps them.
    """
    from hermes_state import SessionDB

    db = SessionDB(path)
    try:
        db.create_session(LINKED, "desktop")
        db.create_session(ARCHIVED, "desktop")
    finally:
        db.close()
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "UPDATE sessions SET runtime_revision = ?, runtime_generation = ?, hidden = ?, archived = ?, "
            "project_id = ?, title = ? WHERE id = ?",
            (7, 3, 1, 0, "pcc-other", "A bound session", LINKED))
        conn.execute(
            "UPDATE sessions SET runtime_revision = ?, runtime_generation = ?, hidden = ?, archived = ?, "
            "project_id = ?, title = ? WHERE id = ?",
            (11, 0, 0, 1, "", "An archived session", ARCHIVED))
        conn.commit()
    finally:
        conn.close()


def state_of(card: dict[str, Any]) -> dict[str, Any]:
    return {key: card.get(key) for key in STATE_FIELDS}


def main() -> int:
    home = (SCRATCH / "home").resolve()
    if home == (Path.home() / ".hermes").resolve():
        sys.exit("refusing to run against the real ~/.hermes; point PCC_SESSION_ACTIONS_SCRATCH elsewhere")
    shutil.rmtree(SCRATCH, ignore_errors=True)
    home.mkdir(parents=True)
    data = home / "plugin-data" / "project-command-center"
    data.mkdir(parents=True)
    os.environ["HERMES_HOME"] = str(home)
    os.environ["TERMINAL_CWD"] = str(PLUGIN)
    print(f"HERMES_HOME={home}")

    build_state_db(home / "state.db")
    store = load("pcc_session_actions_store", PLUGIN / "board_store.py")

    # --- the card the hook and the board read -------------------------------
    section("card / a real state.db row reaches the card")
    store.set_projects([{"id": "pcc", "label": "Project Command Center", "paths": [str(PLUGIN)]}])
    store.set_status("pcc", "active", "the project's own lane")
    store.set_link(LINKED, "pcc", repo="acme/widget", issue=7, title="A bound session")
    store.set_link(ARCHIVED, "pcc", title="An archived session")
    card = store.session_card(LINKED)
    print(f"  session_card: {state_of(card)}")
    check("the card carries all four fields",
          all(key in card for key in STATE_FIELDS), str(sorted(card)))
    check("revision is runtime_revision", card.get("revision") == 7, str(card.get("revision")))
    check("generation is runtime_generation", card.get("generation") == 3, str(card.get("generation")))
    check("hidden is a bool, not the column's integer",
          card.get("hidden") is True, repr(card.get("hidden")))
    check("project_id is the session's own membership", card.get("project_id") == "pcc-other",
          repr(card.get("project_id")))
    check("the card still answers what it answered before the fence came along",
          card.get("ok") is True and (card.get("lane") or {}).get("status") == "active"
          and bool(card.get("link")), str(card.get("lane")))

    section("card / the project-resolved shape carries the same fence")
    project_card = store.card_for_project("pcc", session_id=LINKED)
    print(f"  card_for_project: {state_of(project_card)}")
    check("card_for_project carries all four fields",
          all(key in project_card for key in STATE_FIELDS), str(sorted(project_card)))
    check("and the values are the row's",
          (project_card.get("revision"), project_card.get("generation"),
           project_card.get("hidden"), project_card.get("project_id")) == (7, 3, True, "pcc-other"),
          str(state_of(project_card)))
    check("a detached membership reads as no project, never as a fake id",
          (store.card_for_project("pcc", session_id=ARCHIVED).get("project_id")) == "",
          repr(store.card_for_project("pcc", session_id=ARCHIVED).get("project_id")))

    section("card / no row is None on every field, never an exception")
    store.set_link(NO_ROW, "pcc", title="A session this store no longer holds")
    gone = store.session_card(NO_ROW)
    print(f"  session_card (no row): {state_of(gone)}")
    check("no state.db row answers None for all four",
          all(gone.get(key) is None for key in STATE_FIELDS), str(state_of(gone)))
    check("the card is still a card",
          gone.get("ok") is True and gone.get("link") is not None, str(gone.get("code")))
    empty = store.session_card("")
    check("no session id answers None too, without reading anything",
          all(empty.get(key) is None for key in STATE_FIELDS), str(state_of(empty)))

    section("card / a home with no state.db is None, not a failed read")
    # The board store lives under the same home, so the store is kept and only the state database
    # moves aside: this is the "state.db was never created / was moved" shape, which must leave a
    # card that still renders instead of an exception in the hook path.
    state_db = home / "state.db"
    moved = home / "state.db.hidden-for-this-check"
    state_db.replace(moved)
    try:
        orphan = store.session_card(LINKED)
        print(f"  session_card (no state.db): {state_of(orphan)}")
        check("every field is None when there is no store to read",
              all(orphan.get(key) is None for key in STATE_FIELDS), str(state_of(orphan)))
        check("and the card still renders its lane",
              orphan.get("ok") is True and bool(orphan.get("link")), str(orphan.get("code")))
    finally:
        moved.replace(state_db)

    # --- the routes the Desktop half reads ----------------------------------
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load("pcc_session_actions_api", PLUGIN / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    real_goal_db = api._goal_db

    # A fabricated store, like the other route suites: what is proved here is the PAYLOAD the menu
    # reads, not SQLite. `get_session` is the full-row read the state fields come from and
    # `get_session_list_row` the picker read the titles come from, so both are answered separately —
    # which is also what lets a broken state read be told apart from a broken title read.
    BROKEN = "20261112_131313_bbb000"
    asked: dict[str, Any] = {"reads": 0, "titles": 0, "fail": False}
    fabricated = {
        LINKED: {"id": LINKED, "title": "A bound session", "runtime_revision": 7,
                 "runtime_generation": 3, "hidden": 1, "archived": 0, "project_id": "pcc-other"},
        ARCHIVED: {"id": ARCHIVED, "title": "An archived session", "runtime_revision": 11,
                   "runtime_generation": 0, "hidden": 0, "archived": 1, "project_id": None},
        BROKEN: {"id": BROKEN, "title": "A session with a locked state read", "runtime_revision": 4,
                 "runtime_generation": 0, "hidden": 0, "archived": 0, "project_id": ""},
    }

    class FakeDB:
        def get_session_list_row(self, session_id: str) -> Optional[dict[str, Any]]:
            asked["titles"] += 1
            if asked["fail"]:
                raise RuntimeError("state.db is locked for this test")
            row = fabricated.get(session_id)
            return None if row is None else {"id": session_id, "title": row["title"]}

        def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
            asked["reads"] += 1
            if asked["fail"] or session_id == BROKEN:
                raise RuntimeError("state.db is locked for this test")
            return fabricated.get(session_id)

        def close(self) -> None:
            pass

    def labels(ids: str, refresh: Optional[int] = None) -> dict[str, Any]:
        params: dict[str, Any] = {"ids": ids}
        if refresh is not None:
            params["refresh"] = refresh
        return client.get("/sessions/labels", params=params).json()

    try:
        section("route /sessions/labels / the fence a menu asks for before it offers a verb")
        setattr(api, "_goal_db", lambda: FakeDB())
        api._CACHE.clear()
        payload = labels(f"{LINKED},{ARCHIVED},{BROKEN},{NO_ROW}")
        found = payload.get("sessions") or {}
        print(f"  sessions: {found}")
        check("200 and ok: true", payload.get("ok") is True, str(payload)[:160])
        check("the bound session's row is in the map", LINKED in found, str(sorted(found)))
        check("it carries revision, generation, hidden, archived and project_id",
              all(key in (found.get(LINKED) or {})
                  for key in STATE_FIELDS + ("archived",)), str(found.get(LINKED)))
        check("its values are the row's",
              found.get(LINKED) == {"revision": 7, "generation": 3, "hidden": True,
                                    "archived": False, "project_id": "pcc-other"},
              str(found.get(LINKED)))
        check("a detached/auto membership is an empty string, so Unbind stays hidden",
              (found.get(ARCHIVED) or {}).get("project_id") == "", str(found.get(ARCHIVED)))
        check("an id with no row is absent from the map, not a zero it invented",
              NO_ROW not in found, str(sorted(found)))
        check("a state read that raised leaves the id out of the map and still answers the title",
              BROKEN not in found and (payload.get("labels") or {}).get(BROKEN) ==
              "A session with a locked state read", str(payload.get("labels")))
        check("the title read is unchanged by the new map",
              (payload.get("labels") or {}).get(LINKED) == "A bound session", str(payload.get("labels")))

        section("route /sessions/labels / refresh=1 is the read a conflict retry needs")
        api._CACHE.clear()
        asked["reads"] = asked["titles"] = 0
        first = labels(LINKED)
        cached = labels(LINKED)
        reads_after_cache = asked["reads"]
        fresh = labels(LINKED, refresh=1)
        print(f"  cached={cached.get('cached')} fresh_cached={fresh.get('cached')} "
              f"reads={reads_after_cache}->{asked['reads']}")
        check("a second read answers from the 30 s cache", cached.get("cached") is True,
              str(cached.get("cached")))
        check("the cached answer cost no store read", reads_after_cache == 1, str(reads_after_cache))
        check("refresh=1 reads the store again", "cached" not in fresh and asked["reads"] == 2,
              f"reads={asked['reads']} keys={sorted(fresh)}")
        check("and answers the same fence",
              (fresh.get("sessions") or {}).get(LINKED, {}).get("revision") == 7,
              str(fresh.get("sessions")))

        section("route /sessions/labels / a build without the picker read still answers")
        api._CACHE.clear()

        class NoPicker:
            """A published ``SessionDB`` that narrows to the plugin guide's list: `get_session` only."""

            def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
                asked["reads"] += 1
                return fabricated.get(session_id)

            def close(self) -> None:
                pass

        setattr(api, "_goal_db", lambda: NoPicker())
        payload = labels(LINKED)
        assert not hasattr(NoPicker(), "get_session_list_row")
        check("a handle without get_session_list_row still answers the title",
              (payload.get("labels") or {}).get(LINKED) == "A bound session", str(payload)[:160])
        check("and the fence that title's menu needs",
              (payload.get("sessions") or {}).get(LINKED, {}).get("revision") == 7,
              str(payload.get("sessions")))

        section("route /sessions/labels / an unreadable store is still one sentence")
        api._CACHE.clear()
        setattr(api, "_goal_db", lambda: FakeDB())
        asked["fail"] = True
        payload = labels(LINKED)
        check("200 with ok: false and the route's own code",
              payload.get("ok") is False and payload.get("code") == "sessions_unavailable",
              str(payload)[:120])
    finally:
        setattr(api, "_goal_db", real_goal_db)
        api._CACHE.clear()

    section("route /sessions/archived / a restore row carries the same fence")
    archived = client.get("/sessions/archived", params={"limit": 10}).json()
    rows = archived.get("sessions") or []
    listed = next((row for row in rows if row.get("id") == ARCHIVED), {})
    print(f"  archived row: {json.dumps({key: listed.get(key) for key in STATE_FIELDS + ('archived',)}, default=str)}")
    check("the archived session is listed", archived.get("ok") is True and bool(listed),
          str(archived)[:160])
    check("every archived row carries the four fields that fence a restore",
          bool(rows) and all(all(key in row for key in STATE_FIELDS) for row in rows), str(rows[:1]))
    check("the values are the row's",
          (listed.get("revision"), listed.get("generation"), listed.get("hidden")) == (11, 0, False),
          str(state_of(listed)))
    check("an archived row is still marked archived", listed.get("archived") is True,
          repr(listed.get("archived")))

    api._CACHE.clear()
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
