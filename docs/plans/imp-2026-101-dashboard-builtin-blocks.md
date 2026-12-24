---
schema: imp/v1
id: imp-2026-101-dashboard-builtin-blocks
name: "Дашборд проекта: builtin-блоки git и gates"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, backend, ui]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: b77a864
wave: 1
phases: 3
phase_statuses:
  P1: done
  P2: done
  P3: done
progress: 3/3
finalization_status: closed
---

# Дашборд проекта: builtin-блоки git и gates

## Standalone scope contract

**Outcome:** на странице проекта в PCC появляется секция Dashboard с двумя builtin-блоками —
`git` (ветка, HEAD, dirty, ahead/behind из существующего `/repo`) и `gates` (из
`.hermes/gates.json`, если файл есть). Кеш — в `plugin-data/dashboard/<project_id>.json`.
Манифест не читается, скрипты не запускаются.

**In scope:** `dashboard.py` (кеш, gates-файл, builtin-блоки, чтение дашборда), роуты
`GET /dashboard`, `POST /dashboard/refresh` (только builtin), секция Dashboard на
`ProjectDetailPage` (рендер `metrics`), тесты, `docs/backend.md`.

**Out of scope:** манифест `.hermes/dashboard.toml` (IMPD-02), запуск скриптов (IMPD-03),
остальные `kind` (IMPD-04), TTL/stale (IMPD-05), skill-блоки (IMPD-06).

**Acceptance criteria:**
- AC-101-1: проект с git показывает блок `git` (ветка, short HEAD, dirty counts, ahead/behind);
  проект без git — блока нет.
- AC-101-2: проект с `.hermes/gates.json` показывает блок `gates` (metrics из файла); без файла
  блока нет, секция не рисуется.
- AC-101-3: `GET /dashboard?project_id=…` отдаёт `{ok, project_id, path, manifest:{exists:false},
  blocks:[…], fetched_at}`; `POST /dashboard/refresh` пересчитывает builtin-блоки и возвращает их.
- AC-101-4: кеш пишется атомарно в `plugin-data/dashboard/<project_id>.json`; в папке проекта
  ничего не создаётся; в state.db не пишем.
- AC-101-5: `node --check`, node-тесты (288+ новых, единственный красный — предсуществующий
  `graph_layout`), `test_dashboard.py` зелёный, `hermes plugins validate .` passed.

## Analysis:

- Страница проекта (`desktop/plugin.js:11036`, `ProjectDetailPage`) уже монтирует
  `ProjectFoldersPanel` (`:11394`) и `GithubSection` (`:9699`); между ними — место для секции.
- `/repo` (`dashboard/plugin_api.py`) уже отдаёт ветку/HEAD/dirty/ahead-behind — `git`-блок
  переиспользует его логику, а не вызывает HTTP сам с собой.
- Загрузчик модулей по пути — образец `_providers()` (`plugin_api.py:4865`) и `_handoff()`
  (`:4890`); `inside()` для путей — `handoff.py:228`.
- Каталог данных плагина: `plugin_data_dir(PLUGIN_NAME)` (`board_store.py`), там же `board.db`.
- Базовые числа гейтов: node 288/287/1, python-сьюты зелёные кроме предсуществующих
  `test_hooks` (3) и `test_git_routes` (2).

## Blockers

Нет. Зависит только от уже закоммиченного `b77a864` (документы) и S1–S4a.

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9 (stdlib only в плагине; `tomllib` доступен) |
| Node | v24.24.0 |
| Гейты | `node --check desktop/plugin.js`; `node --test tests/*.test.mjs`; `python3 tests/test_dashboard.py`; `hermes plugins validate .` |

## Phase 1: `dashboard.py` — кеш, gates-файл, builtin-блоки

- `cache_path(project_id)`, `load_cache`, `save_cache` (temp + `os.replace`, pid-lock).
- `gates_from_file(folder)` — читает `.hermes/gates.json` (JSON, ≤ 32 KiB), валидирует форму
  `{"verify": {"status","exit_code","summary","at"}, "migrations": {...}}`; нет файла/битый —
  `None` (блок не строится).
- `builtin_blocks(folder, repo_payload)` — `git` из `/repo`-данных, `gates` из файла; `priority`
  100, `id` фиксированные.
- `read_dashboard(project_id, project_paths)` — собирает ответ `GET /dashboard`.
- Тесты: `tests/test_dashboard.py` (scratch-home, стиль `test_providers.py`).

**Гейт фазы:** `python3 tests/test_dashboard.py` зелёный.

## Phase 2: роуты

- `GET /dashboard?project_id=…` — валидирует проект (папка из `projects.db`/`board.db` read-only),
  отдаёт блоки; `folder_missing`/`not_a_project` — `ok:false` HTTP 200.
- `POST /dashboard/refresh {project_id}` — пересчитывает builtin-блоки, пишет кеш, отдаёт блоки.
- `_dashboard()` loader по образцу `_providers()`.
- Тесты через `TestClient`: оба роута, отказы, идемпотентность.

**Гейт фазы:** `python3 tests/test_dashboard.py` + `hermes plugins validate .`.

## Phase 3: UI-секция

- `DashboardSection` + `DashboardBlockCard` + рендер `metrics` (сетка чипов label/value/tone/hint).
- Стили `S.dash*` только через `var(--ui-*)`/`var(--dt-*)`.
- Запрос `GET /dashboard?project_id=…`, queryKey `[QUERY_ROOT,'dashboard',projectId]`,
  `staleTime: 15000`, `refetchInterval: 60000`; при пустом списке блоков секция не рисуется.
- `tests/dashboard_section.test.mjs` (source-level): секция между Folders и GitHub, читает
  `/dashboard?project_id=`, нет `fetch(` к чужим API, нет hex-цветов.
- `docs/backend.md`: два роута.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`, `hermes plugins validate .`.

## Definition of Done

- [x] AC-101-1…AC-101-5 подтверждены выводом команд.
- [x] `tests/test_dashboard.py` и `tests/dashboard_section.test.mjs` зарегистрированы в `Makefile`.
- [x] `docs/backend.md` описывает `GET /dashboard` и `POST /dashboard/refresh`.
- [x] Коммит `feat(dashboard): builtin git and gates blocks on the project page`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `d3152e5` — feat(dashboard): builtin git and gates blocks on the project page.
- Гейты: node --check OK; node --test 295 tests / 294 pass / 1 fail (предсуществующий `graph_layout`); `python3 tests/test_dashboard.py` 0 failures; `test_session_actions.py` ok; `test_providers.py` 0; `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам (не со слов исполнителя) — `node --test tests/*.test.mjs` 302 / 301 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

## Closure

Закрытие — после зелёных гейтов и приёмки владельцем; `status: active` до слияния.
