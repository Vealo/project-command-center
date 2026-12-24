---
schema: imp/v1
id: imp-2026-108-dashboard-history-export
name: "Дашборд проекта: история значений блока, ссылки source_url и экспорт в HTML"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, ui, export]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: b77a864
wave: 5
phases: 3
phase_statuses:
  P1: done
  P2: done
  P3: done
progress: 3/3
finalization_status: closed
---

# Дашборд проекта: история значений, source_url и экспорт

## Standalone scope contract

**Outcome:** у блока хранится не только последний результат, а короткая история (последние N
обновлений: `at`, `status`, `result`), `source_url` из конверта становится кликабельной ссылкой
на артефакт/PR/issue, а весь дашборд проекта можно выгрузить одним HTML-файлом (аналог
`REMAINING-*.html`).

**In scope:** `history[]` в кеше блока (≤ 10 записей, обновляется при каждом `ok`/`error`),
`GET /dashboard/history?project_id=&block_id=` (или история в `GET /dashboard`),
ссылки `source_url` в `DashboardBlockCard` (относительный путь → `/api/plugins/project-command-center/file?…`
или ссылка на артефакт; https → внешняя ссылка), `GET /dashboard/export?project_id=` →
автономный HTML с inline-CSS.

**Out of scope:** рендер HTML-экспорта в UI (скачивание — через ссылку/буфер), графики/история
на графике, сравнение блоков между проектами.

**Acceptance criteria:**
- AC-108-1: после двух-трёх `refresh` в кеше блока есть `history[]` ≤ 10, старые записи
  вытесняются; `GET /dashboard/history` отдаёт их по `block_id`.
- AC-108-2: `source_url` (https) рисуется ссылкой с `target="_blank" rel="noreferrer"`;
  относительный путь открывает файл через роут плагина или (если файла нет) не рисуется.
- AC-108-3: `GET /dashboard/export?project_id=…` отдаёт `text/html` (один файл, inline-CSS,
  без внешних шрифтов/скриптов) со всеми блоками в порядке `priority`; тест проверяет, что
  ответ валидный HTML (asha/парсер не обязательны — проверка строк и структуры).
- AC-108-4: если у проекта нет ни одного блока с данными — экспорт отвечает `ok:false,
  code:"empty_dashboard"`, а не пустой HTML.
- AC-108-5: тесты python + JS-сьют на ссылку `source_url`.

## Analysis:

- Кеш блока — IMPD-01/03; `source_url` в конверте — IMPD-03.
- Plantixa-артефакты (`artifacts/*/OVERVIEW-*.html`) — образец стиля экспорта (inline CSS,
  страницы-секции, KPI-блоки) — переиспользовать структуру, не код.
- `handoff.py:inside()` — для проверки, что `source_url`-путь не выходит из папки проекта.

## Blockers

IMPD-03 (конверт и кеш с результатами), IMPD-04 (рендеры), IMPD-05 (статусы/время).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9; Node v24.24.0 |
| Гейты | `python3 tests/test_dashboard.py`; `node --test tests/*.test.mjs`; `hermes plugins validate .` |

## Phase 1: история

- В `dashboard.py`: append в `history[]`, усечение до 10, запись при `ok`/`error`.
- Роут `GET /dashboard/history`.
- Тесты.

**Гейт фазы:** `python3 tests/test_dashboard.py`.

## Phase 2: source_url в UI

- В `DashboardBlockCard`: если `source_url` начинается с `http` — `<a>`; если относительный путь
  — проверка `inside()` на бэке (роут `GET /file?path=` c проверкой: только файлы, не каталоги,
  ≤ 512 KiB) или скрыть ссылку.
- JS-сьют.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`.

## Phase 3: экспорт HTML

- `GET /dashboard/export?project_id=…` — собирает HTML из тех же блоков (inline-CSS, те же
  `kind`), Content-Type `text/html; charset=utf-8`.
- Тест: структура HTML, порядок блоков, `empty_dashboard`.

**Гейт фазы:** `python3 tests/test_dashboard.py` + `validate`.

## Definition of Done

- [x] AC-108-1…AC-108-5 подтверждены.
- [x] `docs/backend.md` описывает роуты истории/экспорта/файла.
- [x] Коммит `feat(dashboard): block history, source links and html export`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `4f027ce` — feat(dashboard): block history, source links and html export.
- Гейты: `node --check` OK; `node --test tests/*.test.mjs` 304 / 303 pass / 1 fail (предсуществующий `graph_layout`); `python3 tests/test_dashboard.py` 0 failures; `test_session_actions.py` ok; `test_providers.py` 0; `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам: node 304 / 303 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
