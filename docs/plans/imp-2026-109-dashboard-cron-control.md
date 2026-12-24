---
schema: imp/v1
id: imp-2026-109-dashboard-cron-control
name: "Дашборд проекта: cron-задача и форма расписания в плагине"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, cron, ui]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: a6d0d67
wave: 3
phases: 3
phase_statuses:
  P1: done
  P2: done
  P3: done
progress: 3/3
finalization_status: closed
---

# Дашборд проекта: cron-задача и форма расписания в плагине

## Standalone scope contract

**Outcome:** у проекта есть Hermes cron-задача `pcc-dashboard-<project_id>`, которая по
расписанию обновляет его дашборд (script-блоки через `POST /dashboard/refresh`, skill-блоки —
агент по скиллу `project-dashboard`). Плагин сам создаёт, правит, ставит на паузу, запускает и
удаляет эту задачу через CLI Hermes (`hermes cron`), а в секции Dashboard на странице проекта
есть форма «Расписание»: включить/выключить, выбрать период (пресеты или своё cron-выражение),
включить/выключить агентские skill-блоки, увидеть состояние задачи (следующий/последний запуск)
и нажать «Сохранить», «Запустить сейчас», «Удалить».

**In scope:** модуль `dashboard_cron.py` (поиск `hermes`, чтение `~/.hermes/cron/jobs.json`
только на чтение, вызовы `hermes cron create|edit|pause|resume|run|remove` через argv без shell,
валидация расписания, шаблон промпта), роуты `GET /dashboard/cron`, `POST /dashboard/cron`,
`POST /dashboard/cron/run`, `POST /dashboard/cron/remove`, форма `DashboardCronPopover` в шапке
`DashboardSection`, тесты (python с подставным бинарником `hermes`), документация.

**Out of scope:** собственный планировщик в плагине (SDK не даёт таймеров; расписание исполняет
Hermes cron), запись в `jobs.json` или `state.db` напрямую (только CLI), глобальная задача на все
проекты (job на проект), доставка результатов в чат (всегда `--deliver local`), редактирование
промпта руками в UI (промпт собирает плагин).

**Инварианты:**
- мутации cron-стора — только через `hermes cron …` (CLI сам держит блокировку и id);
  `jobs.json` читается только на чтение;
- argv-массив, никакого shell; таймаут на вызов 20 с; путь к бинарнику: env
  `HERMES_CRON_BIN` → `shutil.which("hermes")` → `~/.local/bin/hermes`;
- имя задачи детерминированное: `pcc-dashboard-<project_id>`; одна задача на проект;
- `project_id` — по существующему `_DASHBOARD_ID_RE` (иначе 400); папка проекта — только из
  board store (иначе `not_a_project` / `folder_missing`);
- расписание валидируется: `^\d+[mhd]$`, `^every \d+[mhd]$` или 5-полевое cron-выражение;
  иначе `bad_schedule` (HTTP 400);
- в папку проекта и в `state.db` плагин не пишет; настройки формы кешируются в
  `plugin-data/cron/<project_id>.json`.

**Acceptance criteria:**
- AC-109-1: `GET /dashboard/cron?project_id=…` отвечает `{ok, project_id, job|null, settings,
  defaults, available:{cli, bin}, presets[]}`; `job` собран из `jobs.json` по имени
  `pcc-dashboard-<project_id>` (`id`, `name`, `schedule_display`, `enabled`, `state`,
  `next_run_at`, `last_run_at`, `last_status`, `last_error`, `prompt`, `workdir`, `skills`);
  `available.cli=false`, если бинарник не найден (роуты мутаций тогда `cli_unavailable`).
- AC-109-2: `POST /dashboard/cron {project_id, enabled, schedule, agent_blocks}` создаёт задачу
  (`hermes cron create <schedule> <prompt> --name pcc-dashboard-<id> --workdir <папка>
  --deliver local` и `--skill project-dashboard`, если `agent_blocks`), а при существующей —
  правит её (`hermes cron edit <job_id> --schedule … [--prompt …] [--add-skill/--remove-skill …]`)
  и ставит `pause`/`resume` по `enabled`; ответ — как у GET.
- AC-109-3: `POST /dashboard/cron/run` → `hermes cron run <job_id>`; `POST /dashboard/cron/remove`
  → `hermes cron remove <job_id>`; без задачи оба отвечают `no_job`; кривой `project_id` — 400.
- AC-109-4: в шапке секции Dashboard есть кнопка «Расписание»; по клику — форма: чекбокс
  «Автообновление», пресеты периода (`30m`, `1h`, `6h`, `0 9 * * *`) и поле своего выражения,
  чекбокс «Skill-блоки агентом», строка состояния (состояние, следующий/последний запуск,
  ошибка), кнопки «Сохранить», «Запустить сейчас», «Удалить»; ошибки показываются текстом;
  стили только `var(--ui-*)` / `var(--dt-*)`, новых импортов SDK нет.
- AC-109-5: тесты: python — подставной бинарник `hermes` (env `HERMES_CRON_BIN`), который пишет
  argv в файл и печатает заданный вывод: создание, правка, пауза/резюм, run, remove, валидация
  расписания, `cli_unavailable`, `no_job`, `not_a_project`, 400; node source-level — форма и
  её вызовы роутов, отсутствие `fetch(`, hex и новых импортов.

## Analysis:

- `docs/dashboard-cron.md` (IMP-106) уже описывает алгоритм задачи и готовую команду `hermes cron
  create` — форма и роуты реализуют ровно её; документ обновляется: «плагин создаёт и правит
  задачу сам, вручную команду запускать не нужно».
- `hermes cron create` принимает `schedule` (`30m`, `every 2h`, `0 9 * * *`), `prompt`, `--name`,
  `--skill`, `--workdir`, `--deliver`; `hermes cron edit <job_id> --schedule/--prompt/--add-skill/
  --remove-skill/--workdir/--deliver`; `hermes cron pause|resume|run|remove <job_id>`.
- В `desktop/plugin.js` уже есть образец поповера настроек — `Lanes` (Popover + Button с
  `settings-gear`), `S.lanesPop`, `S.kmenuHead`; форму расписания делать в том же стиле.
- `dashboard/plugin_api.py`: `_dashboard()` loader, `_DASHBOARD_ID_RE`, `_dashboard_folders`,
  `board_store` для путей проекта.

## Blockers

IMP-106 (скилл и документ cron), IMP-105 (`due`).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9 (stdlib); Node v24.24.0 |
| Hermes cron | `~/.hermes/cron/jobs.json`; CLI `hermes cron create|edit|pause|resume|run|remove` |
| Гейты | `python3 tests/test_dashboard_cron.py`; `node --test tests/*.test.mjs`; `hermes plugins validate .` |

## Phase 1: модуль `dashboard_cron.py`

- `hermes_bin()`, `_run(argv, timeout=20)`, `load_jobs()` (read-only), `job_for(project_id)`,
  `default_prompt(project_id, folder, agent_blocks)`, `describe(project_id, folder)`,
  `save_settings/load_settings`, `apply(project_id, folder, settings)` (create или edit + pause/
  resume), `run_now(project_id)`, `remove(project_id)`, `valid_schedule(text)`.
- Тесты с подставным бинарником.

**Гейт фазы:** `python3 tests/test_dashboard_cron.py`.

## Phase 2: роуты

- `GET /dashboard/cron`, `POST /dashboard/cron`, `POST /dashboard/cron/run`,
  `POST /dashboard/cron/remove` в `dashboard/plugin_api.py`; регистрация `test_dashboard_cron.py`
  в `Makefile` (`PY_SUITES`); `docs/backend.md`; обновить `docs/dashboard-cron.md`.

**Гейт фазы:** `python3 tests/test_dashboard_cron.py` + `hermes plugins validate .`.

## Phase 3: форма в UI

- `DashboardCronPopover` в шапке `DashboardSection` рядом с «Обновить»; состояние, пресеты,
  своё выражение, чекбоксы, кнопки, тексты ошибок; инвалидация `[QUERY_ROOT,'dashboard',projectId]`.
- Source-level тесты в `tests/dashboard_section.test.mjs`.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`.

## Definition of Done

- [x] AC-109-1…AC-109-5 подтверждены.
- [x] Коммит `feat(dashboard): cron job control and schedule form in the plugin`.

## Finalization audit

2026-12-24, выполнено (два коммита, ветка `feat/session-actions-and-providers`).

- Коммиты: `385c71b` — feat(dashboard): cron job control routes backed by hermes cron (`dashboard_cron.py`, 4 роута, `tests/test_dashboard_cron.py`); `56ebf50` — feat(dashboard): schedule form for the project cron job (`DashboardCronPopover`).
- Гейты: `node --check` OK; `node --test tests/*.test.mjs` 309 / 308 pass / 1 fail (предсуществующий `graph_layout`); `python3 tests/test_dashboard_cron.py` all checks passed; `test_dashboard.py` 0 failures; `test_session_actions.py` ok; `test_providers.py` 0; `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам. Настоящий `hermes cron` в тестах не вызывался (подставной бинарник через `HERMES_CRON_BIN`); живая задача в UI не создавалась — требует перезапуска приложения и тикета дашборда.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
