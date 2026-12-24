---
schema: spec/v1
id: spec-2026-010-pcc-project-dashboard
name: "Project Command Center: постоянные дашборды проектов"
type: spec
version: 1.0.0
status: active
date: 2026-12-24
author: Hermes
tags: [pcc, plugin, dashboard]
---

# Project dashboards — спецификация

Статус: active (v1.0.0, после брифа 2026-12-24). Источник решений:
`docs/dashboard-decisions.md`. Рядом: `dashboard-roadmap.md`, `dashboard-plans.md`.

Цель: у каждого проекта Hermes на странице проекта в PCC появляется постоянный дашборд — набор
информационных блоков. Каждый блок объявлен в манифесте проекта и производится скриптом
(детерминированные данные) или агентом по скиллу (смысловые блоки). Плагин только читает
манифест, вызывает объявленные команды, хранит кеш и рисует блоки по их `kind`.

## 1. Инварианты

1. Плагин не запускает ничего, чего нет в манифесте проекта: `command` берётся только оттуда,
   HTTP-тело никогда не задаёт команду.
2. Никакого shell: `command` — argv-массив; пути относительные от папки проекта и после
   `resolve()` обязаны лежать внутри одной из папок проекта.
3. Блок без входных данных не рисуется: builtin-gates без `.hermes/gates.json` и skill-блок без
   присланного payload отсутствуют в UI (в API — со статусом `missing`).
4. Кеш — в `plugin-data`, не в репозитории проекта; манифест — в папке проекта (`.hermes/`).
5. В state.db не пишем; проекты/папки читаются read-only (как в S1–S4a).
6. Каждый вызов скрипта ограничен таймаутом и режет stdout; ошибка одного блока не ломает
   страницу и остальные блоки.
7. Формат манифеста — TOML (`tomllib`, stdlib); YAML не поддерживается (PyYAML в рантайме нет).

## 2. Манифест `.hermes/dashboard.toml`

Лежит в любой папке проекта (первая найденная по порядку: primary, затем остальные folders).
Отсутствие файла — не ошибка: работают только builtin-блоки.

```toml
version = 1

[refresh]
ttl = 3600          # сек, TTL по умолчанию для блоков
timeout = 30        # сек, таймаут скрипта по умолчанию

[[blocks]]
id = "verify"
title = "Gates"
kind = "metrics"
source = "script"
command = ["scripts/verify.sh", "--status"]
priority = 10
ttl = 900

[[blocks]]
id = "next"
title = "What next"
kind = "markdown"
source = "skill"
skill = "project-dashboard"
priority = 50
ttl = 21600
```

Поля блока:

| Поле | Обязательно | Значение |
|---|---|---|
| `id` | да | `[a-z0-9_-]{1,32}`, уникален; при дубле побеждает меньший `priority`, при равенстве `script` > `builtin` > `skill` |
| `title` | нет | по умолчанию `id` |
| `kind` | нет | `metrics` (default) \| `table` \| `list` \| `text` \| `markdown` |
| `source` | да | `script` \| `builtin` \| `skill` |
| `command` | для `script` | argv-массив строк; первый элемент — относительный путь внутри папки проекта (или `builtin`, см. §4) |
| `skill` | для `skill` | имя скилла, который заполняет блок |
| `priority` | нет | int, default 100; меньше — выше на странице; решает конфликт `id` |
| `ttl` | нет | сек; default из `[refresh].ttl` |
| `timeout` | нет | сек; default из `[refresh].timeout`; потолок 120 |

Неизвестные поля игнорируются с warning в ответе (`warnings[]`), битый TOML — `ok:false,
code:"bad_manifest"`, дашборд не рисуется (builtin-блоки тоже: манифест битый — это ошибка
автора, её надо видеть).

## 3. Конверт блока (stdout скрипта и payload агента)

Один JSON-объект в stdout (последняя непустая строка или весь stdout; лишние строки лога до
него игнорируются, если конверт — последняя строка):

```json
{
  "v": 1,
  "title": "Gates",
  "kind": "metrics",
  "data": {"items": [{"label": "verify", "value": "EXIT=0", "tone": "ok", "hint": "507 passed"}]},
  "updated_at": "2026-12-24T13:54:00+03:00",
  "source_url": "artifacts/audit-2026-12-24/REMAINING-2026-12-24.html"
}
```

Ограничения: конверт ≤ 256 KiB; `title` ≤ 80; `source_url` — относительный путь или https-URL.

`data` по `kind`:

| kind | Форма `data` |
|---|---|
| `metrics` | `{"items":[{"label","value","tone?","hint?"}]}`, ≤ 24 items; `tone` ∈ `ok|warn|bad|neutral` |
| `table` | `{"columns":["..."],"rows":[["..."]],"empty?":"..."}`, ≤ 8 колонок × 200 строк |
| `list` | `{"items":[{"text","hint?","tone?"}]}` (или строки), ≤ 50 |
| `text` | `{"text":"..."}`, ≤ 16 KiB |
| `markdown` | `{"markdown":"..."}`, ≤ 32 KiB |

## 4. Builtin-блоки (без манифеста и без входных данных)

Всегда доступны, `priority` по умолчанию 100, `id` фиксированные — манифест может их
переопределить (`[[blocks]] id="git"` с меньшим `priority` побеждает).

| id | title | kind | Входные данные | Если данных нет |
|---|---|---|---|---|
| `git` | Git | `metrics` | существующий `/repo`-слой: ветка, HEAD (short), dirty counts, ahead/behind | блок не строится |
| `gates` | Gates | `metrics` | `.hermes/gates.json` в папке проекта (пишет `verify`-скрипт или агент): `{"verify": {"status":"ok\|fail","exit_code":0,"summary":"507 passed","at":"..."},"migrations":{...}}` | блок не строится |

## 5. Хранение (кеш)

`<hermes home>/plugin-data/project-command-center/dashboard/<project_id>.json`, запись атомарная
(temp + `os.replace`), чтение под тем же pid-lock; схема:

```json
{
  "version": 1,
  "project_id": "p_...",
  "path": "/abs/folder",
  "manifest": {"path": "/abs/folder/.hermes/dashboard.toml", "mtime": 1796..., "sha": "..."},
  "blocks": {
    "git": {"id":"git","title":"Git","kind":"metrics","source":"builtin","priority":100,
            "status":"ok","result":{...},"updated_at":"...","duration_ms":12,"error":null,
            "input_hash":"sha1(head+mtime)"},
    "next": {"id":"next","status":"missing","source":"skill","skill":"project-dashboard"}
  },
  "runs": [{"id":"verify","at":"...","duration_ms":120,"exit_code":0}]  // последние 50
}
```

`status` ∈ `ok | error | stale | missing`. `stale` вычисляется на чтении (см. §6) и в файл не
пишется. `error` хранит `error` (строка ≤ 500, хвост stderr) и не перетирает прошлый `ok`-
результат: `result` и `error` живут вместе, UI показывает и то и другое.

## 6. Триггеры и свежесть

`input_hash` блока = sha1 от: HEAD коммита папки проекта, mtime манифеста, mtime файла скрипта
(для `script`). Блок `stale`, если:

- `now - updated_at > ttl`, или
- `input_hash` не совпадает с сохранённым, или
- манифест перечитывался после обновления блока.

Триггеры пересчёта:

- **cron** (Hermes cron + скилл): `GET /dashboard/due` → пересчёт `due` через `POST /dashboard/refresh`;
- **открытие страницы**: блок помечается `stale` в ответе, авто-запуска не делает (кроме
  скриптов, у которых `ttl` истёк и `auto = true` в `[refresh]` — по умолчанию выключено);
- **кнопка «Обновить»** в блоке или секции: `POST /dashboard/refresh {project_id, block_id?}`;
- **изменение файлов в проекте** (сдвинулся HEAD или mtime) — только помечает `stale`;
  физический пересчёт — по cron или кнопке.

## 7. HTTP-роуты (namespace плагина)

| Роут | Тело | Ответ |
|---|---|---|
| `GET /dashboard?project_id=p_…` | — | `{ok, project_id, path, manifest:{exists,path,mtime,warnings[]}, blocks:[…sorted by priority…], fetched_at}` |
| `POST /dashboard/refresh` | `{project_id, block_id?}` | `{ok, blocks:[…], ran:[ids], errors:{id:msg}}`; синхронно, бюджет `timeout` на блок |
| `POST /dashboard/block` | `{project_id, block_id, payload:{v,title,kind,data,updated_at?,source_url?}}` | `{ok, block_id, updated_at}` — принимает только блок с `source="skill"` из манифеста |
| `GET /dashboard/due?project_id=…` | — | `{ok, due:[{id, reason:"ttl"\|"input"\|"never"}]}` |
| `GET /dashboard/manifest?path=<abs>` | — | `{ok, exists, manifest:{…}, warnings[]}` |

Коды отказов (HTTP 200, `ok:false`): `folder_missing`, `not_a_project`, `bad_manifest`,
`unknown_block`, `not_a_skill_block`, `bad_payload`, `timeout`, `script_failed`, `bad_path`.
Относительный путь / не абсолютный `project_id` — 400 как у соседних роутов.

## 8. UI (страница проекта)

Секция **Dashboard** на `ProjectDetailPage` — после Folders, до GitHub. Блоки рисуются по
`kind`: `metrics` — сетка чипов «label / value / tone»; `table` — таблица; `list` — список с
подсказками; `text` — абзац; `markdown` — через существующий markdown-компонент файла
(`MessageTextContent`), фолбэк — preformatted. Карточка блока: заголовок, бейдж источника
(`script`/`builtin`/`skill`), `priority`-порядок, тело, футер: возраст `updated_at`, бейдж
`stale`, кнопка «Обновить» на блок, ошибка текстом, если `error`. Секции нет, если нет ни одного
блока с данными (не показываем пустой заглушки) — только строка-подсказка «Add
`.hermes/dashboard.toml` to add blocks» в пустом состоянии страницы проекта, если манифеста нет.

Данные: `GET /dashboard?project_id=…` с queryKey `[QUERY_ROOT,'dashboard',projectId]`,
`staleTime: 15000`, `refetchInterval: 60000`. После `refresh` — инвалидация ключа.

## 9. Агентские блоки и cron

- Манифест объявляет `source="skill"`, `skill="<имя>"`. Плагин такой блок не считает — только
  принимает payload через `POST /dashboard/block` и рисует.
- Скилл (например `project-dashboard`) описывает, что агент читает и что кладёт в блок; запуск —
  Hermes cron-задачей (отдельный cron-job на проект/период, создаётся по запросу владельца, не
  плагином).
- Пока payload не пришёл — блок `missing`, в UI не рисуется.

## 10. Критерии приёмки (общие)

- AC-1: проект без манифеста показывает секцию из builtin-блоков `git` (если есть git) и `gates`
  (если есть `.hermes/gates.json`); проект без данных — не показывает секцию вовсе.
- AC-2: манифест с `[[blocks]]` script-блоками рисует их в порядке `priority`; `kind`-рендеры
  соответствуют §3; битый конверт даёт блок-ошибку и не ломает соседей.
- AC-3: `command` из HTTP-тела не выполняется никогда; относительный путь вне папки проекта
  отклоняется (`bad_path`); таймаут блока возвращает `timeout` и не блокирует остальные.
- AC-4: `POST /dashboard/block` принимает только `source="skill"` и только для объявленного
  `block_id`; payload валидируется по §3.
- AC-5: `GET /dashboard/due` возвращает блоки с истёкшим TTL или сменившимся `input_hash`, и
  ничего после пересчёта.
- AC-6: кеш пишется атомарно в `plugin-data/dashboard/`, в папке проекта ничего не создаётся
  (кроме артефактов, которые автор блока сам пишет скриптом).
- AC-7: тесты: python-сьют на манифест/конверт/кеш/роуты/запуск скриптов с таймаутом и путями;
  node-сьют на source-level контракт секции UI (как `provider_line.test.mjs`); `hermes plugins
  validate .` зелёный; `node --check desktop/plugin.js`.
