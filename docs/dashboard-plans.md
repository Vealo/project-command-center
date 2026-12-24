# Project dashboards — индекс IMP-планов (один план = одна фича)

Спека: [`dashboard-spec.md`](dashboard-spec.md) · роадмап: [`dashboard-roadmap.md`](dashboard-roadmap.md) ·
протокол брифа: [`dashboard-decisions.md`](dashboard-decisions.md)

Каждая фича — отдельный IMP-план в `docs/plans/`. Срезы идут по зависимостям; каждый IMP
заканчивается зелёными гейтами (`node --check desktop/plugin.js`, `node --test tests/*.test.mjs`,
python-сьюты, `hermes plugins validate .`) и отдельным коммитом в
`feat/session-actions-and-providers`.

| IMP | Фича | Срез | Зависит от | Статус |
|---|---|---|---|---|
| [imp-2026-101](plans/imp-2026-101-dashboard-builtin-blocks.md) | Секция Dashboard + builtin-блоки `git` и `gates`, кеш, `GET /dashboard`, `POST /dashboard/refresh`, рендер `metrics` | D1 | — | ready |
| [imp-2026-102](plans/imp-2026-102-dashboard-manifest.md) | Манифест `.hermes/dashboard.toml`: чтение, валидация, `warnings`, `bad_manifest`, слияние блоков по `priority`/конфликту `id`, `/dashboard/manifest` | D2 | 101 | ready |
| [imp-2026-103](plans/imp-2026-103-dashboard-script-blocks.md) | Запуск script-блоков (argv без shell, таймаут, путь внутри проекта) и разбор JSON-конверта; `refresh` по `block_id`; аудит запусков | D2 | 101, 102 | ready |
| [imp-2026-104](plans/imp-2026-104-dashboard-block-renderers.md) | Рендеры `table` / `list` / `text` / `markdown` в карточке блока | D2 | 101, 103 | ready |
| [imp-2026-105](plans/imp-2026-105-dashboard-freshness.md) | Свежесть: `ttl`, `input_hash` (HEAD/mtime манифеста/скрипта), `stale` на чтении, `GET /dashboard/due`, бейджи в UI | D2 | 101, 103, 104 | ready |
| [imp-2026-106](plans/imp-2026-106-dashboard-skill-blocks.md) | Skill-блоки: `POST /dashboard/block`, скилл `project-dashboard`, cron-обвязка (документ) | D3 | 102, 103, 105 | ready |
| [imp-2026-107](plans/imp-2026-107-dashboard-authoring-skill.md) | Скилл авторства `project-dashboard-init` (пишет манифест по проекту), прогон на Plantixa | D4 | 102, 103, 104, 106 | ready |
| [imp-2026-108](plans/imp-2026-108-dashboard-history-export.md) | История значений блока, ссылки `source_url`, экспорт дашборда в HTML | D5 | 103, 104, 105 | ready |

## Порядок реализации

1. **101** → 2. **102** → 3. **103** → 4. **104** → 5. **105** → 6. **106** → 7. **107** → 8. **108**.

101–103 — бэкенд-цепочка (одна файловая область `dashboard.py` / `plugin_api.py`, поэтому
последовательно), 104 — UI-рендеры (можно параллельно с 105 после 103), 105 — свежесть
(бэкенд + мелкий UI), 106 — skill-блоки и скилл, 107 — скилл авторства, 108 — зрелость.

## Исходная разбивка по срезам (для трассировки)

| Срез | IMP-планы |
|---|---|
| D1 — builtin, без манифеста | 101 |
| D2 — манифест и скрипты | 102, 103, 104, 105 |
| D3 — агентские блоки и cron | 106 |
| D4 — авторство | 107 |
| D5 — зрелость | 108 |

## Общие правила для всех IMP

- Плагин остаётся stdlib-only (Python) и без JSX / без новых импортов SDK (JS); цвета — только
  `var(--ui-*)` / `var(--dt-*)`; никаких `fetch(` к чужим API.
- В state.db не пишем; пути — только внутри папок проекта (`inside()` из `handoff.py`).
- Каждый IMP добавляет свои тесты и **регистрирует** их в `Makefile` (`PY_SUITES` / `test-js`).
- Каждый IMP обновляет `docs/backend.md` (новые роуты) и, при необходимости,
  `docs/dashboard-roadmap.md`.
- Предсуществующие красные гейты (не чинить, не выдавать за свои): `graph_layout` —
  `real window: hermes-agent octopus readable crop` (node), `test_hooks` (3), `test_git_routes` (2).
