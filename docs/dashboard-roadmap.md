---
schema: roadmap/v1
id: roadmap-2026-001-pcc-dashboard
name: "Project Command Center: дашборды проектов — roadmap и волны реализации"
type: roadmap
version: 1.5.0
status: active
freeze: false
date: 2026-12-24
last_reviewed: 2026-12-24
author: Hermes
tags: [pcc, plugin, dashboard, roadmap, waves]
relations:
  specs: [spec-2026-010-pcc-project-dashboard]
  adrs: []
---

# Project Command Center: дашборды проектов — roadmap и волны реализации

## Цель и аудитория

Документ показывает, куда развивается дашборд проектов в PCC: какие волны реализации идут
следующими, что от чего зависит и что сознательно вне горизонта. Аудитория — владелец продукта,
архитектор и исполнители, которым нужен общий порядок без чтения всех планов.

Канонические требования — в [spec-2026-010-pcc-project-dashboard](dashboard-spec.md) (v1.0.0,
`active`); решения владельца — в [dashboard-decisions.md](dashboard-decisions.md); порядок
поставки — в IMP-планах `docs/plans/imp-2026-10x-*.md`, индекс —
[dashboard-plans.md](dashboard-plans.md). Roadmap не заменяет ни один из них.

## Обзор возможностей, функций и требований

| Capability / feature | Ценность или требование | Высокоуровневая функция | Область / сервис | Связанные документы |
|---|---|---|---|---|
| Секция Dashboard на странице проекта | Дашборд живёт в постоянном UI, а не в одноразовом артефакте | Блоки на `ProjectDetailPage`, порядок по `priority` | `desktop/plugin.js` | IMP-2026-101 |
| Builtin-блоки `git` и `gates` | Работает без настройки, если есть данные | Ветка/HEAD/dirty/ahead-behind из `/repo`; плитки гейтов из `.hermes/gates.json` | `dashboard.py`, `plugin_api.py` | IMP-2026-101 |
| Манифест `.hermes/dashboard.toml` | Проект сам объявляет свои блоки и источники | `version`, `[refresh]`, `[[blocks]]`: `id/title/kind/source/command/skill/priority/ttl` | `dashboard.py` | IMP-2026-102 |
| Скрипт-блоки и JSON-конверт | Детерминированные цифры без LLM | argv без shell, cwd = папка проекта, таймаут, stdout-конверт `{v,title,kind,data,updated_at,source_url}` | `dashboard.py`, `plugin_api.py` | IMP-2026-103 |
| Рендеры `metrics/table/list/text/markdown` | Один рендерер на все виды данных | Карточка блока по `kind`, обрезка больших таблиц | `desktop/plugin.js` | IMP-2026-104 |
| Свежесть: TTL, `input_hash`, `stale`, `due` | Видно, что данные протухли, и что пересчитать | `stale` на чтении, `GET /dashboard/due` для cron, бейджи и возраст в UI | `dashboard.py`, `plugin_api.py`, `desktop/plugin.js` | IMP-2026-105 |
| Skill-блоки (агент по скиллу) | Смысловые блоки: решения владельца, «что дальше» | `POST /dashboard/block` только для `source="skill"`, скилл `project-dashboard`, cron-задача | `plugin_api.py`, `skills/` | IMP-2026-106 |
| Авторство дашборда | «Заведи дашборд проекту X» без ручной возни | Скилл `project-dashboard-init`: обход проекта → манифест и примеры скриптов | `skills/` | IMP-2026-107 |
| История, ссылки `source_url`, экспорт HTML | Зрелость: прошлые значения, переход к артефакту, выгрузка | `history[]` ≤ 10, ссылки на артефакты, `GET /dashboard/export` | `dashboard.py`, `plugin_api.py`, `desktop/plugin.js` | IMP-2026-108 |

## Scope / Non-scope

**Входит в горизонт roadmap:** блоки на странице проекта в PCC, builtin-блоки, манифест и
скрипт-блоки, рендеры всех `kind`, свежесть и `due`, skill-блоки с cron, скилл авторства,
история/ссылки/экспорт.

**Не входит и не начинается без отдельного решения владельца:**

- планировщик внутри плагина (SDK не даёт таймеров) — расписание живёт в Hermes cron;
- YAML-манифест (PyYAML в рантайме нет) — только `.hermes/dashboard.toml`;
- отдельная страница «Дашборд» в PCC — блоки на странице проекта;
- пуш блока агентом по своей инициативе (без cron) — ручной пересчёт через `POST /dashboard/refresh`;
- дефолтные блоки «сессии/борда», «issues/PR», «что дальше» — issues/PR уже есть отдельной
  секцией GitHub, «что дальше» — агентский блок по манифесту;
- мульти-хост / другие машины — вне дашборда.

## Карта системы и ключевые границы

- **Плагин — две половины:** `dashboard.py` (stdlib: манифест, кеш, раннер, свежесть) +
  `dashboard/plugin_api.py` (роуты под `/api/plugins/project-command-center/`) и
  `desktop/plugin.js` (секция `DashboardSection` на странице проекта).
- **Кеш — только в `plugin-data/dashboard/<project_id>.json`**, манифест — в папке проекта
  (`.hermes/dashboard.toml`); в папке проекта плагин ничего не создаёт (кроме артефактов,
  которые пишет сам скрипт-блок).
- **Источники:** `script` (argv из манифеста, без shell, таймаут), `builtin` (`git` из `/repo`,
  `gates` из `.hermes/gates.json`), `skill` (payload агента через `POST /dashboard/block`).
- **Приоритет:** `priority` задаёт порядок блоков и решает конфликт `id` (меньше — выше;
  равенство → `script` > `builtin` > `skill`).
- **Свежесть:** `input_hash` = HEAD папки + mtime манифеста + mtime скрипта; `ttl` из блока;
  `stale` вычисляется на чтении, в кеш не пишется.
- **Безопасность:** команды только из манифеста, HTTP-тело команду не задаёт; пути — внутри
  папок проекта (`inside()`); в state.db не пишем.

## Волны реализации

Волны — порядок крупных этапов, а не календарный контракт. Каждая волна открывает отдельные IMP
со своими фазами, evidence и финальным аудитом. Один IMP — одна фича. Решения владельца по
порядку (бриф, 2026-12-24): сначала дешёвый builtin без манифеста, потом манифест и скрипты,
потом агентские блоки и cron.

### Волна 1 — Ядро дашборда: builtin-блоки (без манифеста)

**Цель:** секция Dashboard на странице проекта, которая уже сейчас что-то показывает: блок `git`
из существующего `/repo` и блок `gates` из `.hermes/gates.json`.

**Входит:** IMP-2026-101 (секция Dashboard + builtin `git`/`gates` + кеш + `GET /dashboard` и
`POST /dashboard/refresh` + рендер `metrics`).

**Планы волны (`status: ready`):**
[imp-2026-101-dashboard-builtin-blocks](plans/imp-2026-101-dashboard-builtin-blocks.md).

**Зависимости:** нет (S1–S4a уже в ветке; БД-документы брифа — в `docs/`).

**Выход волны:**

- проект с git показывает блок `git` (ветка, short HEAD, dirty counts, ahead/behind); проект без
  git — блока нет;
- проект с `.hermes/gates.json` показывает блок `gates`; без файла — блока нет, секция не рисуется;
- `GET /dashboard?project_id=…` и `POST /dashboard/refresh` работают; кеш пишется атомарно в
  `plugin-data/dashboard/<project_id>.json`;
- `node --check`, node-тесты, `test_dashboard.py`, `hermes plugins validate .` зелёные.

**Статус (2026-12-24): реализовано.** IMP-2026-101 закрыт (`status: done`, `finalization_status: closed`, коммит `d3152e5`); evidence — `Finalization audit` в плане, `tests/test_dashboard.py`, `tests/dashboard_section.test.mjs`.

**После волны:** открывает Волну 2 (манифест и скрипты).

### Волна 2 — Манифест и скрипты

**Цель:** блоки из манифеста: чтение `.hermes/dashboard.toml`, запуск script-блоков с JSON-конвертом,
рендер всех `kind`, приоритеты и конфликт `id`, свежесть.

**Входит:** IMP-2026-102 (манифест), IMP-2026-103 (раннер скриптов и конверт), IMP-2026-104
(рендеры `table/list/text/markdown`), IMP-2026-105 (свежесть: `ttl`, `input_hash`, `stale`, `due`).

**Планы волны (`status: ready`):**
[imp-2026-102-dashboard-manifest](plans/imp-2026-102-dashboard-manifest.md) ·
[imp-2026-103-dashboard-script-blocks](plans/imp-2026-103-dashboard-script-blocks.md) ·
[imp-2026-104-dashboard-block-renderers](plans/imp-2026-104-dashboard-block-renderers.md) ·
[imp-2026-105-dashboard-freshness](plans/imp-2026-105-dashboard-freshness.md).

**Зависимости:** Волна 1. Внутри: 102 после 101; 103 после 102; 104 после 103 (можно параллельно с
105 — разные файлы: 104 только `plugin.js`, 105 — Python + мелкий UI); 105 после 103 и 104.

**Выход волны:**

- манифест с `[[blocks]]` читается, валидируется, отдаёт `warnings[]`; битый — `bad_manifest`;
- script-блоки выполняются argv-массивом из папки проекта с таймаутом и лимитом stdout; ошибка
  или таймаут — состояние блока, а не падение страницы;
- UI рисует все пять `kind`, порядок по `priority`, бейдж `stale`, кнопку «Обновить» на блок;
- `GET /dashboard/due` отдаёт `ttl`/`input`/`never`; после `refresh` — пуст.

**Статус (2026-12-24): реализовано.** IMP-2026-102…105 закрыты (`status: done`, `finalization_status: closed`, коммиты `f10216a`, `df6a55a`, `fa08d5c`, `7503fb4`); итоговые гейты — node 302 / 301 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

**После волны:** открывает Волну 3 (skill-блоки и cron).

### Волна 3 — Агентские блоки и cron

**Цель:** смысловые блоки заполняет агент по скиллу `project-dashboard`, запуск — Hermes cron
(агент кладёт payload в кеш через `POST /dashboard/block`); `due` подсказывает, что пересчитать.

**Входит:** IMP-2026-106 (`POST /dashboard/block`, скилл `project-dashboard`, cron-обвязка) и
IMP-2026-109 (cron-задача на проект, управляемая из плагина: роуты `/dashboard/cron` и форма
«Расписание» в секции Dashboard).

**Планы волны (`status: ready`):**
[imp-2026-106-dashboard-skill-blocks](plans/imp-2026-106-dashboard-skill-blocks.md).

**Зависимости:** Волна 2 (манифест, валидация конверта, `due`).

**Выход волны:**

- `POST /dashboard/block` принимает payload только для объявленного `source="skill"` блока;
- скилл `project-dashboard` существует и описывает источники, форму payload и вызов роута;
- в документации плагина есть cron-задача: расписание, `due` → `refresh` + агент по скиллу;
- живой прогон: агент кладёт блок, страница его показывает.

**Статус (2026-12-24): реализовано.** IMP-2026-106 закрыт (`status: done`, `finalization_status: closed`, коммит `1eb5aca`); скилл `skills/project-dashboard/SKILL.md`, cron-инструкция `docs/dashboard-cron.md`, итоговые гейты — node 303 / 302 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

**Статус (2026-12-24): реализовано.** IMP-2026-109 закрыт (`status: done`, `finalization_status: closed`, коммиты `385c71b`, `56ebf50`): роуты `/dashboard/cron`, `/dashboard/cron/run`, `/dashboard/cron/remove` и форма «Расписание» в секции Dashboard (создание/правка/пауза/запуск/удаление задачи `pcc-dashboard-…` через CLI `hermes cron`). Итоговые гейты — node 309 / 308 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

**После волны:** открывает Волну 4 (авторство).

### Волна 4 — Авторство дашборда

**Цель:** по команде «заведи дашборд проекту X» агент по скиллу `project-dashboard-init` пишет
`.hermes/dashboard.toml` по фактическим данным проекта.

**Входит:** IMP-2026-107 (скилл авторства + примеры + прогон на Plantixa).

**Планы волны (`status: ready`):**
[imp-2026-107-dashboard-authoring-skill](plans/imp-2026-107-dashboard-authoring-skill.md).

**Зависимости:** Волны 2–3.

**Выход волны:**

- скилл описывает обход проекта (скилл проекта, `scripts/`, `docs/plans/BACKLOG.md`,
  `artifacts/*/OVERVIEW-*.html`), выбор блоков и формат манифеста;
- примеры `.hermes/dashboard.toml`, скрипта-блока с JSON-конвертом, `.hermes/gates.json`;
- сухой прогон на Plantixa: манифест и блоки получаются из её фактических данных.

**Статус (2026-12-24): реализовано.** IMP-2026-107 закрыт (`status: done`, `finalization_status: closed`, коммит `272e385`); скилл `skills/project-dashboard-init/SKILL.md`, примеры в `examples/` (включая черновик манифеста для Plantixa на 5 блоков).

**После волны:** открывает Волну 5 (по мере надобности).

### Волна 5 — Зрелость

**Цель:** история значений блока, кликабельные `source_url`, экспорт дашборда в HTML.

**Входит:** IMP-2026-108 (история, ссылки, экспорт).

**Планы волны (`status: ready`):**
[imp-2026-108-dashboard-history-export](plans/imp-2026-108-dashboard-history-export.md).

**Зависимости:** Волны 2–4.

**Выход волны:**

- `history[]` ≤ 10 на блок и `GET /dashboard/history`;
- `source_url` рисуется ссылкой (https) или открывается через роут плагина (внутри проекта);
- `GET /dashboard/export?project_id=…` отдаёт автономный HTML (`text/html`, inline-CSS).

**Статус (2026-12-24): реализовано.** IMP-2026-108 закрыт (`status: done`, `finalization_status: closed`, коммит `4f027ce`): `history[]` ≤ 10, `GET /dashboard/history`, `source_url` (https и `GET /dashboard/file`), `GET /dashboard/export` (автономный HTML, `empty_dashboard`). Итоговые гейты: node 304 / 303 pass / 1 fail (предсуществующий `graph_layout`), python-сьюты зелёные, `hermes plugins validate .` passed.

**Итог: все пять волн реализованы (2026-12-24).**

## Риски

| Риск | Чем закрыт |
|---|---|
| Скрипт-блок вешает страницу | таймаут на блок (30 с, потолок 120), синхронный `refresh` отдельным запросом, страница читает кеш |
| Пути наружу из проекта | `resolve()` + проверка `inside()` (как в handoff), `bad_path` |
| Кривой манифест ломает страницу | `bad_manifest` + `warnings[]`, секция не рисуется, остальной проект живёт |
| Два источника одного блока | `priority`, равенство → `script` > `builtin` > `skill` |
| Данные протухли, а UI молчит | `input_hash` + `ttl` → бейдж `stale`, «Обновить» на блок |
| Агент кладёт мусор | `POST /dashboard/block` только для объявленного `source="skill"` блока, payload валидируется по конверту |
