# Project dashboards — IMP-планы по срезам

Спека: `docs/dashboard-spec.md`; роадмап: `docs/dashboard-roadmap.md`; бриф:
`docs/dashboard-decisions.md`. Все срезы — в ветке `feat/session-actions-and-providers`,
отдельный коммит на срез, гейты после каждого: `node --check desktop/plugin.js`,
`node --test tests/*.test.mjs` (предсуществующий `graph_layout` остаётся единственным красным),
python-сьюты, `hermes plugins validate .`.

## D1 — builtin-блоки без манифеста (MVP)

**Цель.** Секция Dashboard на странице проекта, которая уже сейчас что-то показывает: git-блок
из существующего `/repo` и gates-блок из `.hermes/gates.json`, когда он есть.

**Файлы.**
- новый `dashboard.py` (stdlib, рядом с `board_store.py`, грузится `_dashboard()` по образцу
  `_providers()` в `plugin_api.py`): `cache_path(project_id)`, `load_cache`, `save_cache`
  (атомарно temp + `os.replace`), `gates_from_file(folder)`, `input_hash(folder)`,
  `builtin_blocks(folder)`, `read_dashboard(project_id, project_paths)`.
- `dashboard/plugin_api.py`: `GET /dashboard?project_id=…`, `POST /dashboard/refresh {project_id}`
  (в D1 пересчитывает только builtin-блоки), `_dashboard()` loader.
- `desktop/plugin.js`: `ProjectDetailPage` — новая секция `Dashboard` между Folders и GitHub;
  компонент `DashboardSection` + `DashboardBlockCard` + рендер `metrics`; стили `S.dash*` через
  `var(--ui-*)`; запрос `GET /dashboard?project_id=…` (`[QUERY_ROOT,'dashboard',projectId]`).
- `tests/test_dashboard.py` (новый, зарегистрировать в `Makefile: PY_SUITES`): кеш, gates-файл,
  builtin-блоки, роуты через `TestClient`, отсутствие данных → блок не в списке.
- `tests/dashboard_section.test.mjs` (новый, в `test-js`): source-level — секция между Folders и
  GitHub, читает `/dashboard?project_id=`, нет fetch к чужим API, нет hex-цветов.
- `docs/backend.md`: описать два роута.

**Контракт.** `GET /dashboard` → `{ok, project_id, path, manifest:{exists:false}, blocks:[{id,
title, kind, source, priority, status, result, updated_at, error}], fetched_at}`.
`blocks` — только блоки со статусом `ok`/`error`/`stale`; `missing` не отдаётся в списке (но
`block_ids` с `missing` допускается опустить). `POST /dashboard/refresh` возвращает `{ok, blocks}`.

**Запреты.** Манифест не читается (D2). Скрипты не запускаются. В state.db не пишем. Папка
проекта — из `projects.db`/`board.db` read-only; если папки нет — `folder_missing`.

**AC.** AC-1 спеки; AC-6; тесты зелёные; `validate` зелёный.

## D2 — манифест `.hermes/dashboard.toml` и скрипт-блоки

**Цель.** Блоки из манифеста: script-блоки с JSON-конвертом, рендер всех `kind`, приоритеты,
конфликт `id`, TTL/stale/`input_hash`, таймаут, `bad_path`, `bad_manifest`, аудит-лог.

**Файлы.** `dashboard.py`: `read_manifest(folder)` (tomllib; валидация полей, `warnings[]`),
`resolve_command(folder, argv)` (argv-массив, `inside()` из `handoff.py` или свой аналог,
никакого shell), `run_block(block, folder, timeout)` (subprocess, stdout-лимит 256 KiB, разбор
конверта §3, ошибки в `error`), `merge_blocks(manifest_blocks, builtin_blocks)` (конфликт `id` по
`priority`, равенство → `script` > `builtin` > `skill`). `plugin_api.py`: `GET /dashboard/manifest`,
`POST /dashboard/refresh` с `block_id`, `stale` по `ttl`/`input_hash`. `desktop/plugin.js`: рендеры
`table`/`list`/`text`/`markdown`, бейджи `stale`/источник, кнопка «Обновить» на блок, ошибка.
Тесты: расширить `test_dashboard.py` (манифест, конфликт, таймаут, пути, конверт), JS-сьют.

**AC.** AC-2, AC-3, AC-6.

## D3 — агентские блоки и cron

**Цель.** Блоки `source="skill"`: приём payload, `due`, скилл и cron-задача.

**Файлы.** `plugin_api.py`: `POST /dashboard/block` (`not_a_skill_block`, `bad_payload`), `GET
/dashboard/due`. `dashboard.py`: приём payload в кеш (`source:"skill"`, `status:"ok"`). Новый скилл
`~/.hermes/skills/project-dashboard/SKILL.md` (или в репо плагина `skills/`): что агент читает
(скилл проекта, `docs/plans/BACKLOG.md`, `artifacts/*/OVERVIEW-*.html`, `git log`), структура
payload, как запускается cron. В `docs/backend.md` — роуты. Тесты: `POST` для skill-блока,
отказ для script-блока, `due` после TTL/смены HEAD.

**AC.** AC-4, AC-5.
