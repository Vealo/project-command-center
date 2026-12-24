---
schema: imp/v1
id: imp-2026-103-dashboard-script-blocks
name: "Дашборд проекта: запуск script-блоков и JSON-конверт"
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

# Дашборд проекта: запуск script-блоков и JSON-конверт

## Standalone scope contract

**Outcome:** объявленный в манифесте блок `source="script"` выполняется как argv-массив из папки
проекта, с таймаутом и лимитом stdout, его stdout разбирается как JSON-конверт §3 спеки, результат
кладётся в кеш; ошибки и таймаут становятся состоянием блока, а не падением страницы.

**In scope:** `resolve_command`, `run_block`, разбор и валидация конверта, `POST /dashboard/refresh`
с `block_id`, хранение `error`/`result`/`runs` в кеше, аудит последних 50 запусков.

**Out of scope:** рендер `table/list/text/markdown` (IMPD-04), stale/TTL/`due` (IMPD-05),
skill-блоки (IMPD-06).

**Acceptance criteria:**
- AC-103-1: `command` запускается без shell (argv-массив), cwd = папка проекта; путь вне папки
  проекта → `bad_path`, процесс не запускается.
- AC-103-2: конверт валиден: `v==1`, `kind` из набора, `data` по форме своего `kind`, лимиты
  (256 KiB, items ≤ 24/50, rows ≤ 200, text ≤ 16 KiB, markdown ≤ 32 KiB); нарушение → блок
  `status:"error"` с текстом, прошлый `ok`-результат сохраняется рядом.
- AC-103-3: таймаут (`timeout` блока, потолок 120 с) → `status:"error", code:"timeout"`, процесс
  убит; остальные блоки считаются.
- AC-103-4: ненулевой exit code → `script_failed` с хвостом stderr ≤ 500; stdout > 256 KiB
  обрезается и это ошибка конверта.
- AC-103-5: `POST /dashboard/refresh {project_id, block_id}` пересчитывает только указанный блок;
  без `block_id` — все объявленные; `runs[]` в кеше ≤ 50 записей.
- AC-103-6: команда из HTTP-тела не выполняется никогда (роут не принимает `command`).

## Analysis:

- Манифест и слияние блоков — IMPD-02. Кеш и `GET /dashboard` — IMPD-01.
- `handoff.inside()` уже проверяет путь через `realpath` внутри папки проекта — переиспользовать.
- В `plugin_api.py` уже есть паттерн запуска процесса с таймаутом (`_run` в GitHub-слое) — взять
  его как образец (без shell, `create_subprocess_exec`).

## Blockers

IMPD-01, IMPD-02.

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9; `asyncio.create_subprocess_exec`, `tomllib` |
| Гейты | `python3 tests/test_dashboard.py`; `hermes plugins validate .` |

## Phase 1: раннер

- `resolve_command(folder, argv)`: argv — непустой список строк; первый элемент относительный путь,
  `resolve()` + `inside()`; отказ `bad_path`.
- `run_block(block, folder, timeout)`: `asyncio.create_subprocess_exec(*argv, cwd=folder,
  stdout=PIPE, stderr=PIPE)`, ожидание с `wait_for`, при таймауте `kill()`; лимит чтения stdout.
- `parse_envelope(text)` → `{ok, envelope}|{ok:false, code, error}` по §3.
- Тесты с временными скриптами в scratch-папке: ok, ненулевой exit, timeout, мусор в stdout,
  путь наружу, лишние строки лога перед конвертом.

**Гейт фазы:** `python3 tests/test_dashboard.py`.

## Phase 2: кеш и роут

- Кеш блока: `{result, error, status, updated_at, duration_ms, input_hash}`; `error` не затирает
  прошлый `result`.
- `runs[]` (id, at, duration_ms, exit_code) с усечением до 50.
- `POST /dashboard/refresh`: выбор блоков, последовательный запуск, ответ `{ok, blocks, ran, errors}`.
- Тесты через `TestClient` на фикстурном проекте с манифестом.

**Гейт фазы:** `python3 tests/test_dashboard.py` + `validate`.

## Phase 3: UI-состояние блока

- В `DashboardBlockCard`: кнопка «Обновить» на блок (зовёт `POST /dashboard/refresh` с `block_id`
  и инвалидирует `[QUERY_ROOT,'dashboard',projectId]`), текст ошибки при `status:"error"`.
- JS-сьют: кнопка и вызов роута с `block_id` присутствуют в исходнике.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`, `validate`.

## Definition of Done

- [x] AC-103-1…AC-103-6 подтверждены.
- [x] `docs/backend.md` описывает тело `POST /dashboard/refresh`.
- [x] Коммит `feat(dashboard): run declared script blocks and parse the envelope`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `df6a55a` — feat(dashboard): run declared script blocks and parse the envelope.
- Гейты: `python3 tests/test_dashboard.py` 0 failures (ok-конверт, ненулевой exit, таймаут, мусор в stdout, `bad_path`, лог-строки перед конвертом, лимиты, refresh с `block_id` и без, `runs[]` ≤ 50, команда из тела игнорируется); `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам (не со слов исполнителя) — `node --test tests/*.test.mjs` 302 / 301 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
