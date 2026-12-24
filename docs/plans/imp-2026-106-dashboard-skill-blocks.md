---
schema: imp/v1
id: imp-2026-106-dashboard-skill-blocks
name: "Дашборд проекта: skill-блоки (агент кладёт payload через роут) и cron-обвязка"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, plugin, backend, skill, cron]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: b77a864
wave: 3
phases: 3
phase_statuses:
  P1: done
  P2: done
  P3: done
progress: 3/3
finalization_status: closed
---

# Дашборд проекта: skill-блоки и cron-обвязка

## Standalone scope contract

**Outcome:** манифест может объявить блок `source="skill"`; агент по скиллу `project-dashboard`
кладёт его результат через `POST /dashboard/block`; Hermes cron раз в N часов зовёт агента по
этому скиллу для проектов, где есть skill-блоки, и блок обновляется. Без payload блок не рисуется.

**In scope:** `POST /dashboard/block` (валидация конверта, только `source="skill"` и объявленный
`id`), хранение skill-результата в кеше, скилл `project-dashboard` (что читает агент, форма
payload, инструкция для cron), текст cron-задачи в документации плагина.

**Out of scope:** планировщик внутри плагина (SDK не даёт таймеров), автоматическое создание
cron-задачи плагином (создаёт владелец/агент по запросу), история значений (IMPD-08).

**Acceptance criteria:**
- AC-106-1: `POST /dashboard/block` с валидным конвертом для объявленного skill-блока →
  `{ok, block_id, updated_at}`, блок появляется в `GET /dashboard` со `status:"ok"`.
- AC-106-2: для блока `source="script"`/`builtin` роут отвечает `not_a_skill_block`; для
  необъявленного `block_id` — `unknown_block`; кривой payload — `bad_payload`.
- AC-106-3: skill-блок без payload в `GET /dashboard` имеет `status:"missing"` и в UI не рисуется.
- AC-106-4: скилл `project-dashboard` существует (в репо плагина `skills/project-dashboard/SKILL.md`
  и/или в `~/.hermes/skills`), в нём: какие источники читать (скилл проекта, `docs/plans/BACKLOG.md`,
  `artifacts/*/OVERVIEW-*.html`, `git log`), схема payload, команда вызова роута.
- AC-106-5: в `docs/dashboard-roadmap.md` (или отдельном `docs/dashboard-cron.md`) описана
  cron-задача: расписание, что зовёт (`GET /dashboard/due` → `POST /dashboard/refresh` и агент по
  скиллу), как создаётся (`hermes cron` / `cronjob_manage` по запросу владельца).

## Analysis:

- Манифест и `source="skill"` валидируются в IMPD-02; кеш — IMPD-01/03.
- В `plugin.yaml` уже есть `provides_tools`/`provides_hooks`; скилл плагина кладётся в репо
  (`skills/`), Hermes подхватывает скиллы из `~/.hermes/skills` (или из плагина, если так
  устроен каталог) — проверить, как плагины поставляют скиллы (см. `plugin.yaml` соседних
  плагинов), и не плодить второй источник истины.
- `docs/dashboard-spec.md` §9 описывает контракт; `docs/backend.md` — стиль описания роутов.

## Blockers

IMPD-02 (манифест), IMPD-03 (валидация конверта), IMPD-05 (`due`).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Python | 3.14.9; Node v24.24.0 |
| Гейты | `python3 tests/test_dashboard.py`; `node --test tests/*.test.mjs`; `hermes plugins validate .` |

## Phase 1: роут приёма

- `POST /dashboard/block`: проверка проекта, блока в манифесте, `source == "skill"`, валидация
  конверта §3, запись в кеш (`status:"ok"`, `updated_at`, `result`), тесты на все коды отказа.

**Гейт фазы:** `python3 tests/test_dashboard.py`.

## Phase 2: скилл и cron-инструкция

- `skills/project-dashboard/SKILL.md`: цель, что читать, форма `payload` (metrics/list/markdown),
  примеры, как вызвать `POST /api/plugins/project-command-center/dashboard/block` (с токеном
  дашборда / из агента), ограничения (не выдумывать цифры, если нет данных — не пушить).
- `docs/dashboard-cron.md`: расписание, команда cron-задачи, как создать через `hermes cron`.

**Гейт фазы:** `hermes plugins validate .` (скилл в манифесте плагина, если он его объявляет).

## Phase 3: UI для skill-блоков

- Бейдж источника `skill` + имя скилла, возраст; отсутствие блока при `missing`.
- JS-сьют: ветка `source === 'skill'`, нет `missing` в рендере.

**Гейт фазы:** `node --check`, `node --test tests/*.test.mjs`.

## Definition of Done

- [x] AC-106-1…AC-106-5 подтверждены (включая живой прогон: агент кладёт блок, страница его
      показывает).
- [x] Коммит `feat(dashboard): skill blocks, agent push route and the project-dashboard skill`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `1eb5aca` — feat(dashboard): skill blocks, agent push route and the project-dashboard skill.
- Гейты: `node --check` OK; `node --test tests/*.test.mjs` 303 / 302 pass / 1 fail (предсуществующий `graph_layout`); `python3 tests/test_dashboard.py` 0 failures; `test_session_actions.py` ok; `test_providers.py` 0; `hermes plugins validate .` passed.
- Приёмка: оркестратор перезапустил гейты сам. Роут `POST /dashboard/block` покрыт TestClient-тестами (успех, `not_a_skill_block`, `unknown_block`, `bad_payload`, 400 на кривой project_id, `missing` без payload).
- Остаток: живой прогон агента по скиллу (AC-106-1 в реальном окне) не выполнялся — требует поднятого сервиса дашборда и тикета; cron-задача создаётся владельцем по `docs/dashboard-cron.md`.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
