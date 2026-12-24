---
schema: imp/v1
id: imp-2026-104-dashboard-block-renderers
name: "Дашборд проекта: рендеры блоков table / list / text / markdown"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, ui]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: b77a864
wave: 2
phases: 2
phase_statuses:
  P1: done
  P2: done
progress: 2/2
finalization_status: closed
---

# Дашборд проекта: рендеры блоков table / list / text / markdown

## Standalone scope contract

**Outcome:** `DashboardBlockCard` рисует все пять `kind` из спеки по форме их `data`:
`metrics` (уже есть из IMPD-01), `table`, `list`, `text`, `markdown`. Неизвестный/битый `kind`
показывается как `text` с пояснением, а не ломает секцию.

**In scope:** компоненты-рендеры в `desktop/plugin.js`, стили `S.dash*` через `var(--ui-*)`.

**Out of scope:** бэкенд и валидация конверта (IMPD-03), stale-бейджей (IMPD-05), истории (IMPD-08).

**Acceptance criteria:**
- AC-104-1: `table` рисует заголовки и строки (≤ 8 колонок, 200 строк; лишние строки обрезаются с
  подписью «…N more»), пустой `rows` показывает `data.empty` или «No rows».
- AC-104-2: `list` рисует пункты с `hint`/`tone`-цветом из палитры `--ui-*`.
- AC-104-3: `text` — абзац с сохранением переводов строк; `markdown` — через существующий
  компонент файла (`MessageTextContent`), фолбэк при его отсутствии — preformatted.
- AC-104-4: ни одного hex/rgb-цвета в новых стилях; новых импортов из SDK нет (только уже
  импортированные компоненты).
- AC-104-5: source-level сьют проверяет все пять веток `kind`, наличие `MessageTextContent`
  и отсутствие hex-цветов; `node --check` и `validate` зелёные.

## Analysis:

- `metrics`-рендер появился в IMPD-01 (`DashboardBlockCard`).
- В `desktop/plugin.js` уже импортированы `MessageTextContent`, `Badge`, `Button`, `Codicon`, `Tip`
  и есть образцы таблиц (GitHub-секция) — новых импортов не требуется.
- Контракт `data` по `kind` — `docs/dashboard-spec.md` §3.

## Blockers

IMPD-01 (карточка блока), IMPD-03 (данные конверта).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Node | v24.24.0 (ESM, `jsx()/jsxs()`, без сборки) |
| Гейты | `node --check desktop/plugin.js`; `node --test tests/*.test.mjs`; `hermes plugins validate .` |

## Phase 1: рендеры

- `DashboardBlockBody({kind, data})`: ветки `metrics`/`table`/`list`/`text`/`markdown`, обрезка
  строк таблицы, tone-цвета (`ok` → `--ui-green`/аналог из существующих токенов, `warn` →
  `--ui-orange`, `bad` → `--dt-destructive`, проверить какие токены реально есть в файле).
- Стили `S.dashTable*`, `S.dashList*`, `S.dashText`, `S.dashMarkdown`.

**Гейт фазы:** `node --check`.

## Phase 2: тесты и validate

- `tests/dashboard_section.test.mjs`: ветки всех `kind`, `MessageTextContent` для markdown, нет
  hex-цветов, нет новых импортов вне разрешённых специфаеров.
- `hermes plugins validate .`.

**Гейт фазы:** `node --test tests/*.test.mjs`, `validate`.

## Definition of Done

- [x] AC-104-1…AC-104-5 подтверждены.
- [x] Коммит `feat(dashboard): render table, list, text and markdown blocks`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `fa08d5c` — feat(dashboard): render table, list, text and markdown blocks.
- Гейты: `node --check desktop/plugin.js` OK; `node --test tests/dashboard_section.test.mjs` 12/12; полный node-сьют 300 / 299 pass / 1 fail (предсуществующий `graph_layout`); в новых стилях нет hex/rgb, новых импортов нет.
- Приёмка: оркестратор перезапустил гейты сам (не со слов исполнителя) — `node --test tests/*.test.mjs` 302 / 301 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
