---
name: project-dashboard-init
description: "Use when asked to set up a project dashboard."
---

# Дашборд проекта: скилл авторства

По команде «заведи дашборд проекту X» ты сам составляешь `.hermes/dashboard.toml` из
фактических данных папки проекта, при необходимости — скрипты-блоки, и проверяешь, что блоки
появились в `GET /dashboard`. Плагин сам считает builtin-блоки (`git`, `gates`) и запускает
объявленные script-блоки; смысловые skill-блоки потом заполняет агент по скиллу
`project-dashboard` (см. `skills/project-dashboard/SKILL.md`).

Контракт: манифест — `docs/dashboard-spec.md` §2, конверт блока — §3, skill-блоки — §9,
при спорных решениях главнее `docs/dashboard-decisions.md`.

## Когда применять

- «заведи дашборд проекту X», «сделай дашборд для папки …», «добавь блоки дашборда проекту X».
- Нужно пересмотреть/дописать `.hermes/dashboard.toml` проекта по его новым планам и скриптам.

Не применять для ручного заполнения skill-блока (это `project-dashboard`) и для настройки
расписания cron без отдельной просьбы владельца (`docs/dashboard-cron.md`).

## Шаг 1 — обойти папку проекта (только чтение)

Читай только существующие файлы; отсутствие любого источника — норма, не выдумывай его.

1. **Скилл проекта и правила:** `skills/*/SKILL.md`, `.hermes/skills/*/SKILL.md`, `AGENTS.md`,
   `CLAUDE.md` — конвенции обзора, обязательные гейты, что считается статусом.
2. **`scripts/`** — что уже умеет проект: `verify.sh`, `test.sh`, `verify-migrations.sh`,
   статус-скрипты. Отметь, какие печатают машиночитаемые данные, а какие нет (обычный лог
   нельзя объявлять script-блоком — нужен конверт §3).
3. **`Makefile` / манифесты пакетов** — какие команды verify/test/migrations реально есть;
   они определяют, чем заполнять `.hermes/gates.json`.
4. **Планы и roadmap:** `docs/plans/BACKLOG.md`, `docs/plans/imp/*.md` (frontmatter: `status`,
   `progress`, `phase_statuses`, `finalization_status`, решения владельца в теле плана),
   `docs/architecture/roadmaps/roadmap-*.md` (волны и приоритеты). Если `BACKLOG.md` нет —
   его роль играют `IMP.md`, `TODO.md`, `docs/PLAN.md`.
5. **Артефакты:** `artifacts/*/OVERVIEW-*.html`, `artifacts/*/REMAINING-*.html`,
   `artifacts/plan-audits/*`, `artifacts/plan-analysis/*`, `artifacts/imp-*/` — что уже
   проверено и куда ставить `source_url` смысловых блоков.
6. **Git:** `git log -n 20 --oneline`, `git status --short`, `git branch --show-current`,
   `git rev-parse --short HEAD` — что реально изменилось (для builtin `git` и текста «что дальше»).

## Шаг 2 — выбрать блоки (порядок приоритета выбора)

**1) Сначала builtin — они работают без манифеста.** Это `git` (ветка, short HEAD, dirty
counts, ahead/behind из `/repo`) и `gates` (из `.hermes/gates.json`). В манифесте их объявлять
не нужно: блок строится сам, если есть данные, и не строится, если данных нет. Если данные
для `gates` есть (проект умеет verify), после **реального** прогона запиши
`.hermes/gates.json` (форма ниже); статус не выдумывать.

**2) Затем script-блоки для цифр.** Детерминированные числа и таблицы из файлов проекта:
счётчики планов/статусов, список IMP, результаты проверок, метрики репозитория. Правила:
- `command` — argv-массив без shell: `["scripts/dashboard-status.sh", "--metrics"]`;
- первый элемент — относительный путь **внутри** папки проекта (без `/`, без `..`, не
  симлинк наружу), файл исполняемый (`chmod +x`), с shebang;
- скрипт печатает один JSON-конверт §3 в stdout (лог до него допускается, если конверт —
  последняя непустая строка); `cwd` = папка проекта, таймаут по блоку ≤ 120 с;
- существующие скрипты не переписывай под конверт: если штатный `scripts/verify.sh` не
  печатает §3, сделай отдельный helper (например `scripts/dashboard-status.sh`) или не
  объявляй блок;
- один блок = один вопрос; `kind`: `metrics` (≤24 пунктов), `table` (≤8 колонок × 200 строк),
  `list` (≤50), `text` (≤16 KiB), `markdown` (≤32 KiB);
- не дублируй секции «сессии/борда» и «issues/PR» — они уже есть на странице проекта.

**3) Затем skill-блоки для смысла.** Решения владельца, «что дальше», риски, итоги обзора:
`source = "skill"`, `skill = "project-dashboard"`, `kind` чаще `markdown`/`list`/`text`.
Данные пришлёт агент позже через `POST /dashboard/block`; пока payload не прислан — блок
`missing` и в UI не рисуется (это нормально). Обычно достаточно 1–3 блоков; не заводи
skill-блок, если в проекте нечего читать.

## Формат манифеста (только TOML)

Файл: `<папка проекта>/.hermes/dashboard.toml` (≤ 32 KiB, UTF-8 TOML; **YAML не
поддерживается** — в рантайме плагина нет PyYAML). При нескольких папках проекта берётся
первый найденный манифест (сначала primary, затем остальные). Отсутствие файла — не ошибка:
работают только builtin-блоки. Битый TOML/дубль `id`/неизвестный `kind` или `source` —
`bad_manifest`; неизвестные поля — warning в `warnings[]`.

Поля: `version = 1`; `[refresh]` → `ttl` (сек, default 3600), `timeout` (сек, default 30,
потолок 120), `auto` (bool, default выключен — авто-запуск просроченных скриптов при
открытии страницы); `[[blocks]]` → `id` (`[a-z0-9_-]{1,32}`, уникален среди объявленных),
`title` (≤ 80, default `id`), `kind` (`metrics` default | `table` | `list` | `text` |
`markdown`), `source` (`script` | `builtin` | `skill`), `command` (только `script`,
argv-массив строк, первый элемент — относительный путь), `skill` (только `skill`, имя
скилла), `priority` (int, меньше — выше; default 100), `ttl` (сек), `timeout` (сек).
При совпадении `id` с builtin-блоком (`git`/`gates`) побеждает меньший `priority`; при
равенстве — `script` > `builtin` > `skill`.

### Приоритеты и TTL

| Что | priority | ttl (сек) | timeout |
|---|---|---|---|
| script: ключевые цифры/статусы гейтов | 10–20 | 300–900 | 15–30 |
| script: таблицы планов/задач | 20–39 | 900–3600 | 15–30 |
| skill: смысловые (решения, «что дальше») | 40–79 | 21600 (6 ч) | — |
| builtin (`git`, `gates`) | 100 (default) | из `[refresh].ttl` | — |

Меньше число — выше на странице. TTL script-блока — насколько быстро цифры устаревают;
`input_hash` (HEAD + mtime манифеста + mtime скрипта) всё равно пометит блок `stale` при
новом коммите. TTL skill-блока делай дольше (6–12 ч), его заполняет cron/ручной запуск по
скиллу `project-dashboard`; расписание cron не должно быть реже TTL (см. `docs/dashboard-cron.md`).

### Шаблон `.hermes/dashboard.toml` (три блока: script metrics, script table, skill markdown)

```toml
version = 1

[refresh]
ttl = 3600
timeout = 30

[[blocks]]
id = "repo-metrics"
title = "Repo metrics"
kind = "metrics"
source = "script"
command = ["scripts/dashboard-status.sh", "--metrics"]
priority = 20
ttl = 900
timeout = 15

[[blocks]]
id = "imp-plans"
title = "IMP plans"
kind = "table"
source = "script"
command = ["scripts/dashboard-status.sh", "--table"]
priority = 30
ttl = 900
timeout = 15

[[blocks]]
id = "next"
title = "What next"
kind = "markdown"
source = "skill"
skill = "project-dashboard"
priority = 50
ttl = 21600
```

Полный готовый пример с комментариями — `examples/dashboard.toml`; черновик для Plantixa —
`examples/plantixa-dashboard.toml`.

### Пример скрипта-блока (печатает JSON-конверт §3)

```bash
#!/usr/bin/env bash
set -euo pipefail
mode="${1:---metrics}"
now="$(date +%Y-%m-%dT%H:%M:%S%:z)"
if [[ "$mode" == "--metrics" ]]; then
  head="$(git rev-parse --short HEAD 2>/dev/null || echo no-git)"
  plans="$(find docs/plans/imp -maxdepth 1 -name '*.md' 2>/dev/null | wc -l | tr -d ' ')"
  printf '{"v":1,"title":"Repo metrics","kind":"metrics","data":{"items":['
  printf '{"label":"HEAD","value":"%s","tone":"ok"},' "$head"
  printf '{"label":"IMP plans","value":"%s","tone":"neutral"}' "$plans"
  printf ']},"updated_at":"%s","source_url":"docs/plans/imp"}\n' "$now"
else
  printf '{"v":1,"title":"IMP plans","kind":"table","data":{"columns":["IMP","Status"],"rows":['
  first=1
  for f in docs/plans/imp/*.md; do
    [[ -e "$f" ]] || continue
    status="$(awk -F': *' '/^status:/ {print $2; exit}' "$f" | tr -d '"' || true)"
    (( first )) && first=0 || printf ','
    printf '["%s","%s"]' "$(basename "$f" .md)" "$status"
  done
  printf '],"empty":"No docs/plans/imp/*.md"},"updated_at":"%s"}\n' "$now"
fi
```

Рабочий пример с обеими ветками и всеми полями — `examples/block-script.sh`. Конверт:
`{"v":1,"title":"…","kind":"metrics|table|list|text|markdown","data":{…},"updated_at":"ISO",
"source_url":"относительный путь или https://…"}`; `title` ≤ 80, конверт ≤ 256 KiB, `tone` ∈
`ok|warn|bad|neutral`; форма `data` по `kind` — `docs/dashboard-spec.md` §3.

### Пример `.hermes/gates.json` (builtin `gates`)

```json
{
  "verify": {
    "status": "ok",
    "exit_code": 0,
    "summary": "example: 42 passed; type-check, lint and build ok",
    "at": "2026-12-24T15:10:00+03:00"
  },
  "migrations": {
    "status": "ok",
    "exit_code": 0,
    "summary": "example: fresh upgrade, downgrade and re-upgrade ok",
    "at": "2026-12-24T15:12:00+03:00"
  }
}
```

Пишет его `verify`-скрипт проекта или агент после реального прогона; известные ключи —
`verify` и `migrations`, `status` ∈ `ok|fail`. Без файла builtin `gates` не строится.
Готовый образец — `examples/gates.json`.

## Шаг 3 — записать манифест и скрипты

1. Создай `<папка проекта>/.hermes/dashboard.toml` (только этот файл и, если нужны
   script-блоки, новый helper-скрипт — например `scripts/dashboard-status.sh`; существующие
   чужие файлы проекта не трогай).
2. Скрипты-блоки: `chmod +x`; проверь запуском из папки проекта, что stdout — валидный
   JSON-конверт нужного `kind`.
3. Сохранение манифеста в git: `.hermes/dashboard.toml` — файл проекта, его можно и
   рекомендуется коммитить (владелец может править руками); helper-скрипты коммитятся
   вместе с ним. `.hermes/gates.json` — генерируемый артефакт, его обычно не коммитят.
   Проверь `git check-ignore -v .hermes/dashboard.toml`: если `.hermes/` игнорируется,
   скажи владельцу и предложи точечное исключение только для manifest/helper (не переписывай
   чужие правила `.gitignore` молча). Кеш плагина лежит в `plugin-data`, не в репо.

## Шаг 4 — проверить результат

Базовый URL: `http://127.0.0.1:9119/api/plugins/project-command-center`; токен —
`${HERMES_HOME:-$HOME/.hermes}/dashboard_session_token` (заголовок `Authorization: Bearer
$TOKEN`, не печатать). `project_id` можно взять из `pcc_board`.

1. **Манифест:** `GET /dashboard/manifest?path=<абсолютный путь к папке проекта>` →
   `ok: true`, `exists: true`, `manifest.blocks[]` содержит объявленные блоки, `warnings[]`
   пуст (иначе исправь неизвестные поля/опечатки). Ошибка — `bad_manifest` с текстом.
2. **Блоки проекта:** `GET /dashboard?project_id=<id>` → `blocks[]` в порядке `priority`
   (builtin `git`/`gates` + объявленные). Script-блоки до первого запуска `missing`.
3. **Пересчёт script-блоков:** `POST /dashboard/refresh` с `{"project_id":"<id>"}` (или с
   `block_id`) → `blocks[]`, `ran[]`, `errors{}` пуст; `GET /dashboard/due?project_id=<id>`
   после этого пуст. Ошибка одного блока — `error`/`code` на нём, соседи живы.
4. **Skill-блоки:** если есть данные — выполни скилл `project-dashboard` и отправь payload
   `POST /dashboard/block`; иначе оставь `missing` (в UI не рисуется). Проверь `kind` и
   `source_url`.
5. **UI:** на странице проекта секция Dashboard показывает блоки по `kind`, бейдж источника,
   возраст, `stale`/кнопку «Обновить»; при отсутствии данных секции нет (пустой заглушки
   быть не должно).
6. **Если ты менял репо плагина** (`skills/`, `examples/`, `plugin.yaml`) — гейт
   `hermes plugins validate .` должен быть зелёным. Для конкретного проекта этот гейт не
   заменяет проверку через `GET /dashboard`.

## Как применить черновик к Plantixa

Черновик — `examples/plantixa-dashboard.toml`, составлен по фактическим файлам
`~/Projects/plantixa` на 2026-12-24: ветка `main`, HEAD `25e2d60` (merge
`codex/botanical-album -> main`), дерево чистое; `docs/plans/imp/` — 24 плана
IMP-2026-019..042, все с `finalization_status: closed` (в frontmatter `status: active`);
15 старых планов (001..015) в `docs/plans/imp/archive/`; `docs/plans/BACKLOG.md` — 15
открытых строк `BL-*` с триггерами возврата (BL-025, 026, 061, 062, 065..073, 075, 076);
`docs/architecture/roadmaps/roadmap-2026-001-plantixa.md` — волны W0..W5;
`artifacts/overview-2026-12-23/OVERVIEW-2026-12-23.html` и
`artifacts/audit-2026-12-24/REMAINING-2026-12-24.html` — сделано/осталось (W0 8/10,
W1 100%, W2 ~40%, W4 ~40%, W3 0%, W5 0%; гейты `make verify` 545 backend / 423 frontend,
`make verify-migrations`, `make verify-e2e` — EXIT=0 по аудиту). `~/Projects/plantixa/.hermes`
пока не существует, `.hermes/` в `.gitignore` не указан.

Блоки черновика и почему они выбраны:
- builtin `git` — автоматически (`main`, `25e2d60`, чисто); builtin `gates` — появится
  после реального прогона `make verify` / `make verify-migrations` / `make verify-e2e`
  (нужны Docker compose и `.env`), когда будет записан `.hermes/gates.json`; числа из
  старого аудита в gates.json не копировать — запустить гейт и записать его вывод;
- script `imp` (`metrics`, 10, ttl 900) и `imp-plans` (`table`, 20, ttl 900) — цифры из
  `docs/plans/imp/*.md`: 24 плана, 24 closed, 0 open, таблица `status/progress/finalization`;
- script `backlog` (`table`, 30, ttl 3600) — 15 строк `docs/plans/BACKLOG.md` (ID, раздел,
  проблема); источник — helper `scripts/dashboard-imp.sh` (копия `examples/block-script.sh`,
  умеет `--metrics`, `--table`, `--backlog`);
- skill `next` (`markdown`, 50, ttl 21600) — остаток работ и решения владельца из
  `audit-2026-12-24` (SMTP + почтовый домен, редакционный выпуск статей, юридическое решение
  по W5, удаление DNS legacy-домена; остатки W0: IDEA-36/39);
- skill `roadmap` (`list`, 60, ttl 21600) — готовность волн W0..W5 по roadmap и аудиту.

Применение (в `~/Projects/plantixa` ничего не записывается без просьбы владельца; при
применении — те же шаги):
1. `mkdir -p ~/Projects/plantixa/.hermes`;
2. скопировать `examples/plantixa-dashboard.toml` → `~/Projects/plantixa/.hermes/dashboard.toml`;
3. скопировать `examples/block-script.sh` → `~/Projects/plantixa/scripts/dashboard-imp.sh`,
   `chmod +x`;
4. после реального прогона гейтов записать `.hermes/gates.json` по образцу
   `examples/gates.json` с фактическими summary;
5. проверить `git check-ignore -v .hermes/dashboard.toml`: в Plantixa `.hermes/` не
   игнорируется — решить с владельцем, коммитить ли manifest+helper (`gates.json` не
   коммитить);
6. `GET /dashboard?project_id=<id>` и `POST /dashboard/refresh`; затем выполнить скилл
   `project-dashboard` для `next` и `roadmap` (`POST /dashboard/block`);
7. при желании — cron-задача по `docs/dashboard-cron.md` (например `0 * * * *`; ttl
   script-блоков 900 с).

## Чего НЕ делать

- Не выдумывать цифры, статусы, даты и ссылки: всё из файлов проекта или ответов роутов;
  нет данных для блока — не объявляй его / не пуши payload (блок `missing` — норма).
- Не писать в `state.db` и не трогать чужие файлы проекта: твои файлы — только
  `.hermes/dashboard.toml`, новый helper-скрипт блока и `.hermes/gates.json` после реального
  прогона. Существующие `scripts/verify.sh`, `Makefile`, планы и документацию проекта не правь.
- Команды — только из манифеста: HTTP-тело никогда не задаёт команду; никакого shell
  (`command` — массив argv, первый элемент относительный и внутри папки проекта, без `..`);
  кеш живёт только в `plugin-data`.
- Только TOML (`.hermes/dashboard.toml`), никаких YAML-манифестов.
- Не класть в манифест, скрипты и артефакты токены/секреты; токен читать из
  `~/.hermes/dashboard_session_token` и не печатать.
- Не пушить `POST /dashboard/block` для script/builtin-блоков и чужих `block_id`.
- Не создавать cron-задачу без просьбы владельца и не менять код плагина
  (`dashboard.py`, `dashboard/plugin_api.py`, `desktop/plugin.js`) из этого скилла.
