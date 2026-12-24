---
schema: imp/v1
id: imp-2026-102-dashboard-manifest
name: "Дашборд проекта: манифест .hermes/dashboard.toml"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, backend]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: b77a864
wave: 2
phases: 3
phase_statuses:
  P1: done
  P2: done
  P3: done
progress: 3/3
finalization_status: closed
---

# Дашборд проекта: манифест `.hermes/dashboard.toml`

## Standalone scope contract

**Outcome:** плагин читает `.hermes/dashboard.toml` из папки проекта (`version`, `[refresh]`,
`[[blocks]]`), валидирует его, отдаёт `warnings[]`, отклоняет битый манифест кодом
`bad_manifest` и сливает блоки манифеста с builtin по правилам `priority`/конфликта `id`.

**In scope:** `read_manifest`, валидация полей блока, `merge_blocks`, роут
`GET /dashboard/manifest?path=…`, отражение манифеста в `GET /dashboard`.

**Out of scope:** запуск скриптов (IMPD-03), рендер новых `kind` (IMPD-04), TTL/stale (IMPD-05),
skill-блоки (IMPD-06).

**Acceptance criteria:**
- AC-102-1: валидный манифест даёт блоки с `id/title/kind/source/priority/ttl`; дефолты
  `kind=metrics`, `priority=100`, `ttl/timeout` из `[refresh]`.
- AC-102-2: неизвестные поля → `warnings[]`, блок всё равно принимается; кривой TOML или
  отсутствие `version`/`source`/`id` → `ok:false, code:"bad_manifest"`, секция не рисуется.
- AC-102-3: конфликт `id` между builtin и манифестом решается меньшим `priority`; при равенстве
  `script` > `builtin` > `skill`.
- AC-102-4: `[[blocks]] source="script"` без `command`, и `source="skill"` без `skill` —
  `bad_manifest` с указанием id.
- AC-102-5: манифест ищется в primary, затем в остальных папках проекта; найденный путь и
  mtime попадают в ответ.

## Analysis:

- `tomllib` в stdlib Python 3.14.9 — проверено; PyYAML в рантайме нет, поэтому TOML.
- `projects.db`/`board.db` уже дают папки проекта; `inside()` (`handoff.py:228`) защищает пути.
- Образец загрузки модуля и валидации payload — `providers.py` / `plugin_api.py:_providers()`.

## Blockers

IMPD-01 (кеш и `GET /dashboard`, куда манифест встраивается).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9, stdlib `tomllib` |
| Гейты | `python3 tests/test_dashboard.py`; `node --test tests/*.test.mjs`; `hermes plugins validate .` |

## Phase 1: чтение и валидация

- `read_manifest(folder) -> {exists, path, mtime, data, warnings, error}`: ищет
  `<folder>/.hermes/dashboard.toml` в папках проекта, парсит `tomllib`, проверяет `version == 1`,
  типы полей блока, допустимые `kind`/`source`, лимиты (`id` `[a-z0-9_-]{1,32}`, `timeout ≤ 120`,
  `ttl > 0`).
- Ошибки — в `error` (строка) + `ok:false, code:"bad_manifest"`; предупреждения — в `warnings[]`.
- Тесты на все формы.

**Гейт фазы:** `python3 tests/test_dashboard.py`.

## Phase 2: слияние и роут

- `merge_blocks(manifest_blocks, builtin_blocks)`: дедуп по `id`, правило приоритета, сортировка
  по `(priority, id)`.
- `GET /dashboard/manifest?path=…` → `{ok, exists, manifest:{…}, warnings[]}` (отказ `bad_path`
  для относительного пути).
- `GET /dashboard` встраивает `manifest:{exists, path, mtime, warnings}`.
- Тесты.

**Гейт фазы:** `python3 tests/test_dashboard.py` + `validate`.

## Phase 3: UI-состояние манифеста

- В `DashboardSection`: если `manifest.exists === false` и блоков нет — строка-подсказка
  «Add `.hermes/dashboard.toml` to add blocks»; если манифест битый — блок ошибки с текстом.
- JS-сьют: проверка этих двух веток в исходнике.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`.

## Definition of Done

- [x] AC-102-1…AC-102-5 подтверждены.
- [x] `docs/backend.md` описывает `/dashboard/manifest`.
- [x] Коммит `feat(dashboard): read and validate .hermes/dashboard.toml`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `f10216a` — feat(dashboard): read the .hermes/dashboard.toml manifest.
- Гейты: `python3 tests/test_dashboard.py` 0 failures (манифест: валидный/битый TOML, неизвестный kind/source, дубль id, priority/конфликт, warnings, отсутствие файла, путь наружу); `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам (не со слов исполнителя) — `node --test tests/*.test.mjs` 302 / 301 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
