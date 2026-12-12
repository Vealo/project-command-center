# Architecture: session actions, multi-provider items, handoff

Status: proposal on `feat/session-actions-and-providers`. Written against upstream
`master` (280e7f9) and Hermes 0.23.x gateway contracts.

Scope: three decisions the fork has to make before any UI work.

## 1. Session actions are RPC-only, one door

Everything the plugin needs exists in the gateway as JSON-RPC, so the plugin adds **no
proxy routes** and no core imports (which `boundary_lint` would reject).

| Action | Call |
|---|---|
| Compress | `session.compress {session_id, focus_topic?}` |
| Archive | `session.archive {session_id}` |
| Delete | `session.delete {session_id}` |
| Hide | `session.set_hidden {session_id, hidden}` |
| Export | `session.export {session_id}` (`jsonl`/`md`/`qmd`) |
| Workspace move | `session.workspace.move {session_key, cwd}` |
| Bind / unbind / auto project | `session.mutate {session_id, request_id, expected_revision, operation: "sidebar", payload: {project_membership: {state: "assigned"\|"detached"\|"auto", project_id?}}}` |

`session.mutate` is revision-fenced and retry-idempotent: `expected_revision` is required
(plus `expected_generation` for `delete`/`compress`/`workspace`/`branch`/`model`/`rewind`/
`reset`). The board therefore has to keep each row's revision in the desktop store and, on a
`revision_conflict`, re-read the row and retry once.

Busy/lock answers are states, not errors: `session_busy` (workspace move during a turn) and
`lock_held` (compression already running) render as a badge on the card.

`detached` is the missing verb everywhere else in Hermes — no other surface offers "unbind this
chat from its project". It is the cheapest visible win of the whole fork.

## 2. Ownership: `sessions.project_id` is the truth

Two stores currently claim a chat's project: Hermes' `sessions.project_id` (used by
`projects.tree`, the sidebar, the Desktop overlay) and the plugin's `board.db.link.project_id`.
They already disagree in practice, and every disagreement shows up as a chat in the wrong lane.

Decision:

- **Membership: `sessions.project_id` only.** `assigned` / `detached` (`''`) / `auto` (`NULL`)
  as the three states the core defines.
- **`link` keeps work state only**: `issue`, `pr`, `pr_url`, `repo`, and the session's lane
  (`status`, `note`, `status_source`). `link.project_id` becomes a cached projection of the
  session row, refreshed on read, never authoritative.
- **Migration**: on first board read after the upgrade, for every `link` row whose
  `project_id` disagrees with `sessions.project_id`, the session row wins and the link row is
  rewritten; the rewrite count is logged once and shown in `/diagnose`.

Why not the other way: the tree, the sidebar, `projects.tree` and every future surface read the
session row. Making the plugin authoritative would mean the core's own UI contradicts it.

## 3. Remote repositories: providers, not just GitHub

Today `plugin_api.py` hardcodes `API = "https://api.github.com"`, a GitHub credential ladder
(`token` → `gh` CLI → none) and GitHub-shaped rows (`IssueRow`, `PullRow` with `draft`/`merged`).

Requirement: several hosting providers at once — github.com plus one or more GitLab
instances (self-hosted, several domains). Design:

**3.1 Provider resolution per repository**

Resolve from the git remote's host, not from a global setting:

```
gitlab.lca.ooo        -> {kind: "gitlab", api: "https://gitlab.lca.ooo/api/v4"}
gitlab.legalca.ru     -> {kind: "gitlab", api: "https://gitlab.legalca.ru/api/v4"}
github.com            -> {kind: "github", api: "https://api.github.com"}
unknown host          -> {kind: "none"}   # repo/branch/dirty only, as today without auth
```

A per-project override lives in `board.db.project` (`provider`, `api_base`, `repo_slug`), so a
repo whose remote is unreadable can still be pointed at an instance by hand.

**3.2 Credentials by host**

Credentials must be per host, not per provider: three GitLab instances may each have their own
token. Config lives in the plugin's data dir (`providers.json`, chmod 600) plus an optional env
fallback:

```
{ "gitlab.lca.ooo": {"kind": "gitlab", "token_env": "GITLAB_TOKEN_LCA"},
  "github.com":     {"kind": "github", "credential": "gh"} }
```

`GITHUB_TOKEN` / `GITLAB_TOKEN` keep working as the single-instance default. Nothing secret is
ever returned by a route: the health payload reports `{host, kind, credential: "token"|"cli"|"none",
user}` only.

**3.3 One normalized item model**

Both providers normalize into one shape, so the desktop half keeps one renderer:

```
Item {kind: "issue"|"pr", number, title, state, state_reason, url, author, labels,
      assignees, updated_at,        // common
      draft?, merged?,              // pr-only, gitlab maps MR draft -> draft, state=merged -> merged
      review_state?}                // approved | changes_requested | review_ready | none
```

GitLab mapping: issues → `issues`, merge requests → `pr` (`iid` is the number); notes → comments;
`state_event=close|reopen` → state writes; approvals API → `review_state`.

**3.4 Transport**

Reads go straight to the provider REST API with the host's token (httpx, already a dependency).
The `gh`/`glab` CLIs are fallback-only, for a host with no token but an authenticated CLI. This
keeps one code path for both providers and removes the current `gh api` string building.

**3.5 Cache**

Cache keys gain the host: `(host, provider, path, route params)`. TTLs stay as documented (60 s
items, 300 s graph by fingerprint, 600 s commit, 300–3600 s icons). A failure is never cached.

**3.6 What stays out**

Multi-*machine* (a project on another Hermes gateway) is **not** this feature. The core models it
with `connectionId`/`profile` on a project node, and `/api/plugins/*` is mounted only on the local
gateway, so remote-host support needs a transport decision of its own. Out of scope here.

## 4. Handoff: a durable note, not a summary

`/handoff` in Hermes means "continue this conversation on Telegram/Discord" — unrelated.
Compression (`session.compress`) keeps the knowledge *inside* the lineage: it shrinks context but
does not survive deleting the session, and it costs a summarizer run.

A handoff that lets an agent accumulate work instead of losing it needs a **file that outlives the
session**:

**4.1 The note** — `.hermes/handoffs/<YYYY-MM-DD>-<slug>.md` inside the project's primary folder
(or the configured notes folder for a chat with no project):

```
# <title>
session: <session_id>   project: <slug>   branch: <branch>   when: <iso>
## Goal            (one paragraph)
## Decisions       (what was chosen and WHY — the part compression loses)
## Changes         (files, commits, PRs)
## Open questions  (what is still undecided)
## Next steps      (ordered, concrete)
## Links           (issue/PR URLs, docs, handoff predecessors)
```

**4.2 The index** — the plugin keeps `handoffs` rows in `board.db`
(`session_id`, `project_id`, `path`, `created_at`, `summary` ≤ 400 chars), so the board can show
"this chat has a handoff" and the newest note is one click away.

**4.3 The loop**

1. Agent (or the user) runs Handoff on a session: `session.export` gives the transcript, the agent
   writes the note, `POST /board/handoff` records it, `session.archive` closes the chat
   (soft-hide, reversible — never `delete`).
2. Opening a new chat in that project injects the newest handoff for the project once, the same
   way `card_context` is injected today (existing `pre_llm_call` hook, separate kill file
   `handoff_context.off`).
3. Nothing is written into Helm memory automatically: durable notes are per-project documents,
   and cross-session facts belong in Hermes memory only when the user asks for them.

**4.4 Why not memory**

Memory is injected into every turn of every session and has a hard budget. A handoff is
project-scoped and can be long. Mixing them would blow the budget and leak one project's state
into every other conversation.

## 5. Order of work

| Slice | Content | Guardrail |
|---|---|---|
| S1 | Session menu on the board card: compress/export/archive/delete/hide/bind/unbind, revision-aware | `session.mutate` only; delete behind `ConfirmDialog` |
| S2 | Project settings on the project page: folders (`projects.add_folder`/`remove_folder`/`update`), provider override | no `projects.db` writes from the plugin, RPC only |
| S3 | Provider abstraction + GitLab adapter, cache keyed by host | GitHub behaviour unchanged bit for bit |
| S4 | Handoff: note writer, `/board/handoff`, index, injection hook | archive, never delete; kill files honoured |
| S5 | Ownership migration (`link.project_id` → projected from `sessions.project_id`) | logged reconcile, `/diagnose` line |
