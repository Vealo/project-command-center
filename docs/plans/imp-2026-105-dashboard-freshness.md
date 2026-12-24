---
schema: imp/v1
id: imp-2026-105-dashboard-freshness
name: "Дашборд проекта: свежесть — TTL, input_hash, stale и /dashboard/due"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, backend, ui]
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

# Дашборд проекта: свежесть — TTL, input_hash, stale и /dashboard/due

## Standalone scope contract

**Outcome:** блок знает, что устарел: `ttl` и `input_hash` (HEAD папки проекта + mtime манифеста +
mtime файла скрипта). `GET /dashboard` помечает такие блоки `status:"stale"` (в кеш не пишет),
`GET /dashboard/due` отдаёт список к пересчёту для cron-задачи, UI показывает бейдж «устарел» и
возраст `updated_at`.

**In scope:** вычисление `input_hash`, `stale` на чтении, роут `GET /dashboard/due`, бейджи и
текст возраста в UI.

**Out of scope:** сам cron-агент (IMPD-06), авто-пересчёт при открытии, история значений (IMPD-08).

**Acceptance criteria:**
- AC-105-1: блок старше `ttl` → `status:"stale"` в `GET /dashboard`; в кеше статус не меняется.
- AC-105-2: изменился HEAD папки проекта, mtime манифеста или mtime скрипта → `input_hash`
  отличается → блок `stale`.
- AC-105-3: `GET /dashboard/due?project_id=…` возвращает `{ok, due:[{id, reason}]}` с `reason` ∈
  `ttl|input|never`; после `POST /dashboard/refresh` список пуст.
- AC-105-4: в UI блок с `stale` имеет бейдж и кнопку «Обновить»; рядом с `updated_at` — возраст
  («5m ago», «2h ago»).
- AC-105-5: тесты: ttl-граница, смена HEAD (git commit в scratch-репе), смена mtime манифеста,
  `due` до/после refresh; JS-сьют на бейдж.

## Analysis:

- Кеш хранит `input_hash` с IMPD-01/03.
- HEAD папки проекта читается в `/repo` (`git rev-parse HEAD`) — можно переиспользовать
  `_git`-помощник или вызвать resolve один раз.
- `GET /dashboard` уже собирает блоки — stale — вычисление на чтении, без записи.

## Blockers

IMPD-01, IMPD-03 (кеш со `status`/`updated_at`/`input_hash`), IMPD-04 (карточка блока для бейджа).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9; Node v24.24.0 |
| Гейты | `python3 tests/test_dashboard.py`; `node --test tests/*.test.mjs`; `hermes plugins validate .` |

## Phase 1: свежесть

- `input_hash(folder, manifest_mtime, script_mtime)` (sha1) и сравнение с сохранённым.
- `decorate_status(block, now)` → `stale`, если ttl истёк или хеш другой (только для блоков со
  статусом `ok`/`error`).
- Тесты.

**Гейт фазы:** `python3 tests/test_dashboard.py`.

## Phase 2: `/dashboard/due`

- `GET /dashboard/due`: блоки, у которых `never` / `ttl` / `input`; сортировка по `priority`.
- Тесты через `TestClient`.

**Гейт фазы:** `python3 tests/test_dashboard.py` + `validate`.

## Phase 3: UI

- Бейдж `stale` + возраст; кнопка «Обновить» на блоке также пересчитывает `stale`.
- JS-сьют.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`.

## Definition of Done

- [x] AC-105-1…AC-105-5 подтверждены.
- [x] `docs/backend.md` описывает `/dashboard/due`.
- [x] Коммит `feat(dashboard): ttl, input hash, stale badge and /dashboard/due`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `7503fb4` — feat(dashboard): ttl, input hash, stale badge and /dashboard/due.
- Гейты: `python3 tests/test_dashboard.py` 0 failures (ttl-граница, смена HEAD через реальный коммит, смена mtime манифеста, `due` до/после refresh, `stale` не пишется в кеш); `node --test tests/*.test.mjs` 302 / 301 pass / 1 fail (предсуществующий `graph_layout`); `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам (не со слов исполнителя) — `node --test tests/*.test.mjs` 302 / 301 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
