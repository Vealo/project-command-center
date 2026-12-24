---
name: project-dashboard
description: "Use when updating project dashboard skill blocks via POST."
---

# Дашборд проекта: skill-блоки

Смысловые блоки дашборда проекта (`source = "skill"` в `.hermes/dashboard.toml`) заполняет
агент: читает проект, кладёт JSON-конверт в `POST /dashboard/block`. Скриптовые блоки
(`source = "script"`) и встроенные (`git`, `gates`) плагин считает сам — их не трогай.

## Когда применять

- Hermes cron-задача для проекта, где в `.hermes/dashboard.toml` есть блоки `source = "skill"`.
- Явная просьба владельца: «обнови дашборд проекта», «заполни блок What next».
- Блок в `GET /dashboard` имеет `status: "missing"`, `"stale"` или его `updated_at` старше `ttl`.

## Что прочитать перед сборкой данных

1. Скилл проекта, если он есть (`skills/*/SKILL.md`, `.hermes/skills/*/SKILL.md` в папке проекта).
2. `docs/plans/BACKLOG.md` — что в работе и что дальше.
3. `docs/plans/imp/*.md` — планы IMP: статусы фаз, `progress`, `status`, что закрыто.
4. `artifacts/*/OVERVIEW-*.html` — готовые обзоры/аудиты, если есть (путь можно указать в `source_url`).
5. `git log -n 20 --oneline` и `git status --short` в папке проекта — что реально изменилось.
6. `docs/dashboard-roadmap.md` — если есть, для контекста волн.

Читай только существующие файлы. Не выдумывай факты, цифры, статусы и ссылки: всё, что
попадает в блок, должно быть видно в этих источниках или в ответах роутов.

## Найти проект и его skill-блоки

- `GET http://127.0.0.1:9119/api/plugins/project-command-center/dashboard?project_id=<id>`
  → `blocks[]`: бери только `source == "skill"` (и с `skill == "project-dashboard"`, если
  указан). `status: "missing"` без `result` — блока ещё нет; `"stale"` — результат устарел;
  `"ok"` — свежий.
- `GET .../dashboard/manifest?path=<abs folder>` → `manifest.blocks` с `kind`, `source`, `skill`;
  бери `kind` блока из манифеста.
- `GET .../dashboard/due?project_id=<id>` перечисляет **только script-блоки** для
  `POST /dashboard/refresh`. Skill-блоков в `due` нет — не путай.

## Форма payload (JSON-конверт, `docs/dashboard-spec.md` §3)

```json
{
  "v": 1,
  "title": "What next",
  "kind": "markdown",
  "data": { "markdown": "## Сейчас\n- ..." },
  "updated_at": "2026-12-24T15:00:00+03:00",
  "source_url": "artifacts/audit-2026-12-24/OVERVIEW.html"
}
```

- `v` = 1, `kind` ∈ `metrics | table | list | text | markdown`, `data` — объект по `kind`.
- `title` ≤ 80 символов; `source_url` — относительный путь от папки проекта (без `..`) или `https://`-URL.
- Конверт ≤ 256 KiB. Лимиты `data`:

| kind | data | Лимит |
|---|---|---|
| `metrics` | `{"items":[{"label","value","tone?","hint?"}]}` | ≤ 24; `tone` ∈ `ok\|warn\|bad\|neutral` |
| `table` | `{"columns":["..."],"rows":[["..."]],"empty?":"..."}` | ≤ 8 колонок × 200 строк |
| `list` | `{"items":[{"text","hint?","tone?"}]}` (или строки) | ≤ 50 |
| `text` | `{"text":"..."}` | ≤ 16 KiB |
| `markdown` | `{"markdown":"..."}` | ≤ 32 KiB |

## Как отправить

Роут: `POST http://127.0.0.1:9119/api/plugins/project-command-center/dashboard/block`
(локальный gateway Hermes; если gateway настроен на другой адрес/порт — используй его).
Авторизация — та же, что у gateway: заголовок `Authorization: Bearer <dashboard session token>`
(файл `<hermes home>/dashboard_session_token`, обычно `~/.hermes/dashboard_session_token`).
Токен не печатай и не клади в файлы проекта.

```bash
TOKEN="$(cat "${HERMES_HOME:-$HOME/.hermes}/dashboard_session_token")"
curl -sS -X POST "http://127.0.0.1:9119/api/plugins/project-command-center/dashboard/block" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "project_id": "p_...",
    "block_id": "next",
    "payload": {
      "v": 1, "title": "What next", "kind": "markdown",
      "data": {"markdown": "## Сейчас\n- ..."},
      "source_url": "docs/plans/BACKLOG.md"
    }
  }'
```

Успех: `{"ok": true, "block_id": "next", "updated_at": "..."}`. Отказы (HTTP 200, `ok: false`):
`unknown_block` (блок не объявлен), `not_a_skill_block` (это script/builtin), `bad_payload`
(конверт не прошёл §3), `bad_manifest`; кривой `project_id` — HTTP 400.

## Жёсткие правила

- Пушить только объявленные в манифесте блоки этого проекта с `source = "skill"`; один POST — один блок.
- Никаких выдуманных цифр и статусов: нет данных для блока — не пуши; блок останется `missing`
  и не отрисуется (это нормально).
- Не перезаписывай чужие блоки и блоки с `source = "script"`/`"builtin"`.
- `kind` в payload согласуй с `kind` блока в манифесте.
- Ничего не пиши в папку проекта и в `state.db`; результат живёт только в кеше плагина.
- Проверяй ответ: при `ok: false` не повторяй с тем же телом, прочитай `error`/`code`.

## Запуск по расписанию

Планировщик плагином не встроен: cron-задача Hermes запускает агента с этим скиллом
(см. `docs/dashboard-cron.md` в репо плагина):

```bash
hermes cron create "0 * * * *" "Обнови skill-блоки дашборда проекта <id> по скиллу project-dashboard" \
  --name pcc-dashboard-<id> --skill project-dashboard --workdir <папка проекта> --deliver local
```
