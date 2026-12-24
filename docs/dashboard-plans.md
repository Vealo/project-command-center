# Project dashboards — индекс IMP-планов (один план = одна фича)

Спека: [`dashboard-spec.md`](dashboard-spec.md) · роадмап: [`dashboard-roadmap.md`](dashboard-roadmap.md) ·
протокол брифа: [`dashboard-decisions.md`](dashboard-decisions.md)

Каждая фича — отдельный IMP-план в `docs/plans/`. Планы сгруппированы в волны (см.
[dashboard-roadmap.md](dashboard-roadmap.md)); волны идут по зависимостям, каждый IMP
заканчивается зелёными гейтами (`node --check desktop/plugin.js`, `node --test tests/*.test.mjs`,
python-сьюты, `hermes plugins validate .`) и отдельным коммитом в
`feat/session-actions-and-providers`.

| IMP | Фича | Волна | Зависит от | Статус |
|---|---|---|---|---|
| [imp-2026-101](plans/imp-2026-101-dashboard-builtin-blocks.md) | Секция Dashboard + builtin-блоки `git` и `gates`, кеш, `GET /dashboard`, `POST /dashboard/refresh`, рендер `metrics` | 1 | — | ready |
| [imp-2026-102](plans/imp-2026-102-dashboard-manifest.md) | Манифест `.hermes/dashboard.toml`: чтение, валидация, `warnings`, `bad_manifest`, слияние блоков по `priority`/конфликту `id`, `/dashboard/manifest` | 2 | 101 | ready |
| [imp-2026-103](plans/imp-2026-103-dashboard-script-blocks.md) | Запуск script-блоков (argv без shell, таймаут, путь внутри проекта) и разбор JSON-конверта; `refresh` по `block_id`; аудит запусков | 2 | 101, 102 | ready |
| [imp-2026-104](plans/imp-2026-104-dashboard-block-renderers.md) | Рендеры `table` / `list` / `text` / `markdown` в карточке блока | 2 | 101, 103 | ready |
| [imp-2026-105](plans/imp-2026-105-dashboard-freshness.md) | Свежесть: `ttl`, `input_hash` (HEAD/mtime манифеста/скрипта), `stale` на чтении, `GET /dashboard/due`, бейджи в UI | 2 | 101, 103, 104 | ready |
| [imp-2026-106](plans/imp-2026-106-dashboard-skill-blocks.md) | Skill-блоки: `POST /dashboard/block`, скилл `project-dashboard`, cron-обвязка (документ) | 3 | 102, 103, 105 | ready |
| [imp-2026-107](plans/imp-2026-107-dashboard-authoring-skill.md) | Скилл авторства `project-dashboard-init` (пишет манифест по проекту), прогон на Plantixa | 4 | 102, 103, 104, 106 | ready |
| [imp-2026-109](plans/imp-2026-109-dashboard-cron-control.md) | Cron-задача на проект: создание/правка/пауза/запуск/удаление через `hermes cron`, форма «Расписание» в секции Dashboard | 3 | 106 | ready |
| [imp-2026-108](plans/imp-2026-108-dashboard-history-export.md) | История значений блока, ссылки `source_url`, экспорт дашборда в HTML | 5 | 103, 104, 105 | ready |

## Порядок реализации по волнам

| Волна | IMP | Параллельно внутри волны |
|---|---|---|
| **Волна 1 — Ядро (builtin)** | 101 | — |
| **Волна 2 — Манифест и скрипты** | 102 → 103 → 104 ‖ 105 | 104 (только `plugin.js`) ‖ 105 (Python + мелкий UI) после 103 |
| **Волна 3 — Агентские блоки и cron** | 106 | — |
| **Волна 4 — Авторство** | 107 | — |
| **Волна 5 — Зрелость** | 108 | — |

101–103 — одна файловая область (`dashboard.py` / `plugin_api.py`), поэтому только последовательно:
два исполнителя в одних файлах теряют работу друг друга. 104 — только `desktop/plugin.js` — может
идти параллельно с Python-цепочкой после 101.

## Волны → IMP-планы

| Срез | IMP-планы |
|---|---|
| Волна 1 — Ядро дашборда: builtin-блоки, без манифеста | 101 |
| Волна 2 — Манифест и скрипты | 102, 103, 104, 105 |
| Волна 3 — Агентские блоки и cron | 106 |
| Волна 4 — Авторство | 107 |
| Волна 5 — Зрелость | 108 |

## Общие правила для всех IMP

- Плагин остаётся stdlib-only (Python) и без JSX / без новых импортов SDK (JS); цвета — только
  `var(--ui-*)` / `var(--dt-*)`; никаких `fetch(` к чужим API.
- В state.db не пишем; пути — только внутри папок проекта (`inside()` из `handoff.py`).
- Каждый IMP добавляет свои тесты и **регистрирует** их в `Makefile` (`PY_SUITES` / `test-js`).
- Каждый IMP обновляет `docs/backend.md` (новые роуты) и, при необходимости,
  `docs/dashboard-roadmap.md`.
- Предсуществующие красные гейты (не чинить, не выдавать за свои): `graph_layout` —
  `real window: hermes-agent octopus readable crop` (node), `test_hooks` (3), `test_git_routes` (2).
