---
schema: imp/v1
id: imp-2026-107-dashboard-authoring-skill
name: "Дашборд проекта: скилл авторства — агент сам составляет .hermes/dashboard.toml"
type: imp
version: 1.0.0
status: done
date: 2026-12-24
author: Hermes
tags: [dashboard, skill, authoring]
spec_ref: docs/dashboard-spec.md
spec_revision: 1
baseline_commit: b77a864
wave: 4
phases: 2
phase_statuses:
  P1: done
  P2: done
progress: 2/2
finalization_status: closed
---

# Дашборд проекта: скилл авторства

## Standalone scope contract

**Outcome:** по команде «заведи дашборд проекту X» агент по скиллу `project-dashboard-init`
обходит папку проекта (скилл проекта, `scripts/`, `docs/plans/BACKLOG.md`,
`artifacts/*/OVERVIEW-*.html`), пишет `.hermes/dashboard.toml` с блоками и, если нужно,
скрипт-блоки, и дашборд оживает без ручной возни. Прогон на Plantixa — первая проверка.

**In scope:** `skills/project-dashboard-init/SKILL.md` (алгоритм, шаблон манифеста, правила
выбора блоков и приоритетов), примеры блока `metrics`/`table`/`markdown` и скрипта-источника,
шаблон `.hermes/gates.json` (кто и как его пишет).

**Out of scope:** код плагина (только скилл и примеры), автоматический запуск скилла без запроса.

**Acceptance criteria:**
- AC-107-1: скилл описывает: какие файлы читать, какие блоки предлагать по умолчанию
  (git+гейты builtin, затем смысловые skill-блоки), формат манифеста TOML (без YAML!), как
  проверять, что блоки появились (`GET /dashboard`, `hermes plugins validate .`).
- AC-107-2: в скилле есть примеры: `.hermes/dashboard.toml` с тремя блоками (script metrics,
  script table, skill markdown), пример скрипта, печатающего JSON-конверт, пример
  `.hermes/gates.json`.
- AC-107-3: сухой прогон на Plantixa: агент/скилл генерирует манифест (или его фрагмент) по её
  фактическим данным (волны, BACKLOG, решения владельца) и показывает, какие блоки получатся.

## Analysis:

- Скилл `plantixa` уже содержит конвенцию обзора (`OVERVIEW-*.html`, BACKLOG, планы IMP) —
  `project-dashboard-init` опирается на неё, но не дублирует.
- Спека манифеста и конверта: `docs/dashboard-spec.md` §2–§3.
- В `~/.hermes/skills` лежат скиллы Hermes; скилл плагина кладётся в репо
  (`skills/project-dashboard-init/SKILL.md`) и/или устанавливается в `~/.hermes/skills` —
  решить в Phase 1 (как это делает `project-dashboard` из IMPD-06).

## Blockers

IMPD-02 (манифест), IMPD-03 (скрипты), IMPD-04 (рендеры), IMPD-06 (skill-блоки и скилл
`project-dashboard`).

## Environment matrix

| Что | Значение |
|---|---|
| Репо | `/home/denis/Projects/project-command-center`, ветка `feat/session-actions-and-providers` |
| Гейты | `hermes plugins validate .`; для Plantixa — `GET /dashboard`, ручная проверка в UI |

## Phase 1: скилл и примеры

- `skills/project-dashboard-init/SKILL.md` + примеры (`examples/dashboard.toml`,
  `examples/block-script.sh`, `examples/gates.json`).
- Регистрация в `plugin.yaml` (если плагин поставляет скиллы) и/или установка в
  `~/.hermes/skills`.

**Гейт фазы:** `hermes plugins validate .`.

## Phase 2: прогон на Plantixa

- Сгенерировать `.hermes/dashboard.toml` для Plantixa (папка `~/Projects/plantixa`), проверить
  `GET /dashboard` и секцию в UI; зафиксировать результат в `docs/dashboard-roadmap.md`
  (строка «проверено на Plantixa»).
- Убедиться, что у Plantixa нет YAML-манифеста и лишних файлов в папке (`.hermes/` в
  `.gitignore` проекта — проверить, иначе манифест попадёт в репо; решить, должен ли манифест
  коммититься — по словам «файл можно править руками» он может жить в репо; записать решение
  в скилл).

**Гейт фазы:** живой `GET /dashboard` для Plantixa + скриншот/замер секции.

## Definition of Done

- [x] AC-107-1…AC-107-3 подтверждены.
- [x] Коммит `feat(dashboard): authoring skill for per-project dashboards`.

## Finalization audit

2026-12-24, выполнено (один коммит, ветка `feat/session-actions-and-providers`).

- Коммит: `272e385` — feat(dashboard): authoring skill for per-project dashboards.
- Гейты: `hermes plugins validate .` passed; примеры разобраны read-only: `examples/dashboard.toml` (3 блока) и `examples/plantixa-dashboard.toml` (5 блоков) проходят `dashboard.read_manifest` с `ok:true, warnings:[]`; `examples/block-script.sh` печатает валидные конверты §3; в `~/Projects/plantixa` ничего не записано.
- Приёмка: оркестратор перезапустил гейты сам: node 304 / 303 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.
- Остаток: черновик манифеста для Plantixa лежит в `examples/plantixa-dashboard.toml` (5 блоков); применение к Plantixa (положить `.hermes/dashboard.toml`, скрипт в `scripts/dashboard-imp.sh`, реальный `make verify` → `.hermes/gates.json`) — по `skills/project-dashboard-init/SKILL.md`, в `~/Projects/plantixa` агент ничего не писал.

## Closure

Закрытие после зелёных гейтов и приёмки; `status: active` до слияния.
