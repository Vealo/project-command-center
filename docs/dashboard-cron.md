# Дашборд проекта: cron-обвязка

Плагин не запускает таймеров (SDK не даёт планировщика). Расписание живёт в Hermes cron:
задача будит агента, тот обновляет script-блоки через роут плагина, а skill-блоки — через
скилл `project-dashboard` и `POST /dashboard/block`.

## Расписание

- По умолчанию — раз в 60 минут (`0 * * * *`).
- Если у проекта в `.hermes/dashboard.toml` задан `[refresh].ttl` (сек), разумно поставить
  период не реже этого TTL: например `ttl = 1800` → `every 30m`; `ttl = 21600` → `0 */6 * * *`.
  Отдельного поля расписания в манифесте нет; `interval_minutes` не объявлен — используй TTL.
- Один cron-job на проект (рекомендуется) или один общий job, который перебирает проекты из
  `pcc_board` и обновляет только те, где в манифесте есть блоки `source = "skill"` или
  просроченные script-блоки.

## Что делает задача (алгоритм для проекта `<project_id>`)

1. Прочитать дашборд:
   `GET http://127.0.0.1:9119/api/plugins/project-command-center/dashboard?project_id=<project_id>`
   (заголовок `Authorization: Bearer <dashboard session token>`; токен из
   `<hermes home>/dashboard_session_token`, не печатать).
2. Script-блоки: `GET .../dashboard/due?project_id=<project_id>` → `due[]` с `id` и
   `reason` (`never | ttl | input`). Для каждого `id` (или одним запросом без `block_id`):
   `POST .../dashboard/refresh` с телом `{"project_id": "<project_id>", "block_id": "<id>"}`.
   `due` перечисляет только `source = "script"`; skill-блоков там нет.
3. Skill-блоки: взять из `blocks[]` ответа шага 1 (или из `GET .../dashboard/manifest?path=<папка>`)
   блоки `source == "skill"`; для `status == "missing"` / `"stale"` (или истёкшем `ttl`)
   выполнить скилл `project-dashboard`: прочитать источники проекта, собрать конверт §3 и
   отправить `POST .../dashboard/block` с `{project_id, block_id, payload}`.
4. Если для skill-блока нет данных — не пушить; блок останется `missing` и не отрисуется.
5. Не перезаписывать `script`/`builtin` блоки и чужие `block_id`; при `ok: false` (`bad_payload`,
   `unknown_block`, `not_a_skill_block`) не ретраить то же тело — прочитать `error`.

Роуты и коды отказа: `docs/backend.md`. Формат конверта: `docs/dashboard-spec.md` §3.

## Готовая команда Hermes cron

```bash
hermes cron create "0 * * * *" \
  "Обнови дашборд проекта <project_id>: GET /dashboard?project_id=<project_id>; для script-блоков из GET /dashboard/due сделай POST /dashboard/refresh; для skill-блоков выполни скилл project-dashboard и отправь payload через POST /dashboard/block. Если данных для skill-блока нет — не пуши." \
  --name pcc-dashboard-<project_id> \
  --skill project-dashboard \
  --workdir "<абсолютный путь к папке проекта>" \
  --deliver local
```

Через инструмент `cronjob_manage` — то же самое: расписание `0 * * * *` (или `every 1h`),
привязать скилл `project-dashboard`, промпт выше, доставка `local`.

Без агента (только script-блоки) можно ограничиться `curl`-скриптом в `~/.hermes/scripts/`:

```bash
curl -sS -X POST "http://127.0.0.1:9119/api/plugins/project-command-center/dashboard/refresh" \
  -H "Authorization: Bearer $(cat "${HERMES_HOME:-$HOME/.hermes}/dashboard_session_token")" \
  -H "Content-Type: application/json" \
  -d '{"project_id": "<project_id>"}'
```

## Включить / выключить

- Создание: команда выше (или `cronjob_manage` по запросу владельца).
- Список: `hermes cron list`.
- Пауза: `hermes cron pause pcc-dashboard-<project_id>`.
- Возобновить: `hermes cron resume pcc-dashboard-<project_id>`.
- Удалить: `hermes cron remove pcc-dashboard-<project_id>`.
- Разовый запуск: `hermes cron run pcc-dashboard-<project_id>`.

Плагин сам cron-задачи не создаёт и не меняет: это действие владельца или агента по его запросу.
