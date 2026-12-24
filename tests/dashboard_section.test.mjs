// The Dashboard section on the project page, pinned at the source level like the provider line.
//
// What can silently break here is behavioural, not numeric:
//   * the section reads GET /dashboard?project_id= once, keyed by the project, with the spec's
//     15 s stale time and 60 s poll;
//   * it draws no section when the answer has no blocks (no git and no gates file): no empty
//     placeholder, no spinner, no error banner;
//   * the refresh button POSTs /dashboard/refresh with the project id and invalidates the same
//     query key — never fetches a host API directly;
//   * metrics render as a grid of label / value / tone / hint chips, with colours only through
//     theme tokens (var(--ui-*), var(--dt-*)) and never a hex or rgb literal;
//   * it sits between Folders and GitHub in ProjectDetailPage.
//
// Run with:
//   node --test tests/dashboard_section.test.mjs

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const PLUGIN = join(resolve(HERE, '..'), 'desktop', 'plugin.js')
const source = readFileSync(PLUGIN, 'utf8')

function body(name) {
  const start = source.indexOf(`function ${name}(`)

  assert.ok(start >= 0, `${name} missing from desktop/plugin.js`)

  const end = source.indexOf('\n}\n', start)

  assert.ok(end > start, `${name} has no closing brace`)

  return source.slice(start, end + 3)
}

function dashStyles() {
  const start = source.indexOf('  dashSection: {')

  assert.ok(start >= 0, 'dashSection style missing from desktop/plugin.js')

  const end = source.indexOf('  // The GitHub surface', start)

  assert.ok(end > start, 'dash styles have no end')

  return source.slice(start, end)
}

test('the section reads /dashboard once keyed by the project, 15 s stale and 60 s poll', () => {
  const section = body('DashboardSection')

  assert.match(section, /enabled: Boolean\(projectId\)/, 'no read without a project id')
  assert.match(section, /queryKey: \[QUERY_ROOT, 'dashboard', projectId\]/, 'one key, naming the project')
  assert.match(section, /queryFn: \(\) => boardRest\(`\/dashboard\?project_id=\$\{encodeURIComponent\(projectId \|\| ''\)\}`\)/,
    'one encoded project id, through the plugin REST door')
  assert.match(section, /refetchInterval: 60000/, 'the page polls once a minute')
  assert.match(section, /staleTime: 15000/, 'the cache stays fresh for 15 s')
  assert.match(section, /retry: false/, 'a refused read is not retried')
  assert.equal((section.match(/\/dashboard\?project_id=/g) || []).length, 1,
    'exactly one /dashboard read')
  assert.equal((section.match(/'dashboard'/g) || []).length, 2,
    'one query key and one invalidation, nothing else')
})

test('an empty block list renders nothing at all', () => {
  const section = body('DashboardSection')

  assert.match(section, /dashboardQuery\.data && Array\.isArray\(dashboardQuery\.data\.blocks\)/,
    'blocks come only from the answer')
  assert.match(section, /if \(!blocks\.length\) return null/, 'no blocks means no section')
  assert.doesNotMatch(section, /No blocks|No dashboard|empty dashboard/i,
    'no placeholder for an empty dashboard')
  assert.doesNotMatch(section, /dashboardQuery\.isError|dashboardQuery\.isLoading|dashboardQuery\.error/,
    'a pending or refused read is silence, not an error state')
})

test('the header says Dashboard and refresh POSTs /dashboard/refresh, then invalidates', () => {
  const section = body('DashboardSection')

  assert.match(section, /children: 'Dashboard'/, 'the section header is Dashboard')
  assert.match(section, /children: 'Обновить'/, 'the refresh button is labelled Обновить')
  assert.match(section, /boardRest\('\/dashboard\/refresh', \{ method: 'POST', body: \{ project_id: projectId \} \}\)/,
    'refresh is one POST through boardRest')
  assert.match(section, /queryClient\.invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'dashboard', projectId\] \}\)/,
    'a refresh invalidates the same query key')
  assert.match(section, /'aria-label': 'Dashboard'/, 'the section is labelled for assistive tech')
})

test('metrics render label / value / tone / hint as chips', () => {
  const card = body('DashboardBlockCard')
  const renderer = body('DashboardBlockBody')

  assert.match(card, /block\.result && block\.result\.data/, 'metrics come from the block result data')
  assert.match(renderer, /Array\.isArray\(data\.items\)/, 'items are the metrics list')
  assert.match(renderer, /S\.dashMetrics/, 'metrics lay out as a grid')
  assert.match(renderer, /item\.label/, 'each chip has a label')
  assert.match(renderer, /item\.value/, 'each chip has a value')
  assert.match(renderer, /item\.hint/, 'each chip has an optional hint')
  assert.match(renderer, /toneStyle\(item\.tone\)/, 'the value colour is driven by the tone')
  assert.match(renderer, /tone === 'ok'/, 'ok has its own tone')
  assert.match(renderer, /tone === 'bad'/, 'bad has its own tone')
  assert.match(renderer, /tone === 'warn'/, 'warn has its own tone')
  assert.match(source, /jsx\(Badge, \{ size: 'xs', variant: 'muted', children: String\(block\.source \|\| 'builtin'\) \}\)/,
    'the card carries the block source badge')
})

test('the section mounts between Folders and GitHub on the project page', () => {
  const folders = source.indexOf('jsx(ProjectFoldersPanel, { project, projectId: project.id })')
  const dashboard = source.indexOf('jsx(DashboardSection, { folder: path, projectId: project.id })')
  const github = source.indexOf('path ? jsx(GithubSection,')

  assert.ok(folders > 0, 'ProjectFoldersPanel is mounted')
  assert.ok(dashboard > folders, 'DashboardSection follows ProjectFoldersPanel')
  assert.ok(github > dashboard, 'DashboardSection precedes GithubSection')
})

test('the section is text built through boardRest: no fetch, no other API path, no new import', () => {
  const section = body('DashboardSection')
  const card = body('DashboardBlockCard')
  const renderer = body('DashboardBlockBody')

  assert.doesNotMatch(section, /(?:^|[^.\w])fetch\(/, 'the section never fetches for itself')
  assert.doesNotMatch(card, /(?:^|[^.\w])fetch\(/, 'the card never fetches for itself')
  assert.doesNotMatch(renderer, /(?:^|[^.\w])fetch\(/, 'the block renderers never fetch for themselves')
  assert.doesNotMatch(section, /\/api\//, 'no direct gateway API path')
  assert.doesNotMatch(card, /\/api\//, 'no direct gateway API path')
  assert.doesNotMatch(renderer, /\/api\//, 'no direct gateway API path')

  const specifiers = [...source.matchAll(/from '([^']+)'/g)].map(match => match[1])
  const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

  for (const specifier of specifiers) assert.ok(allowed.has(specifier), `${specifier} is not allowed`)
  assert.doesNotMatch(section, /ConfirmDialog|DropdownMenuSeparator/, 'no component this build lacks')
  assert.doesNotMatch(card, /ConfirmDialog|DropdownMenuSeparator/, 'no component this build lacks')
  assert.doesNotMatch(renderer, /ConfirmDialog|DropdownMenuSeparator/, 'no component this build lacks')
})

test('no hardcoded colour: every tone and panel uses theme tokens', () => {
  const section = body('DashboardSection')
  const card = body('DashboardBlockCard')
  const styles = dashStyles()

  assert.doesNotMatch(section, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the section')
  assert.doesNotMatch(card, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the card')
  assert.doesNotMatch(styles, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the dashboard styles')
  assert.doesNotMatch(styles, /rgb\(|rgba\(|hsl\(|hsla\(/, 'no raw colour function')
  assert.match(styles, /var\(--ui-green\)/, 'ok uses the theme green')
  assert.match(styles, /var\(--ui-orange\)/, 'warn uses the theme orange')
  assert.match(styles, /var\(--dt-destructive\)/, 'bad and errors use the destructive token')
  assert.match(styles, /var\(--ui-text-secondary\)/, 'neutral uses a text token')
  assert.match(styles, /var\(--ui-bg-elevated\)/, 'the panel sits on the elevated background token')
})

test('every block kind has its own branch and an unknown kind falls back to text', () => {
  const renderer = body('DashboardBlockBody')

  assert.match(source, /const DASH_KINDS = \['metrics', 'table', 'list', 'text', 'markdown'\]/)
  for (const kind of ['metrics', 'table', 'list', 'text', 'markdown']) {
    assert.match(renderer, new RegExp(`which === '${kind}'`), `the ${kind} branch renders`)
  }
  assert.match(renderer, /DASH_KINDS\.indexOf\(kind\) >= 0/, 'only a declared kind takes a typed branch')
  assert.match(renderer, /which === 'unknown'/, 'an unknown or missing kind has a fallback')
  assert.match(renderer, /Unknown block kind:/, 'the fallback says what the kind was')
  const fallback = renderer.slice(renderer.indexOf("which === 'unknown'"), renderer.indexOf("which === 'metrics'"))

  assert.match(fallback, /style: S\.dashText,[\s\S]*Unknown block kind/, 'the fallback draws as text')
})

test('table draws headers and rows, clamps to 8 columns and 200 rows, says No rows', () => {
  const renderer = body('DashboardBlockBody')
  const table = renderer.slice(renderer.indexOf("which === 'table'"), renderer.indexOf("which === 'list'"))

  assert.match(source, /const DASH_TABLE_COLUMNS = 8/, 'at most 8 columns')
  assert.match(source, /const DASH_TABLE_ROWS = 200/, 'at most 200 rows')
  assert.match(table, /Array\.isArray\(data\.columns\)/, 'columns come from data.columns')
  assert.match(table, /columns\.slice\(0, DASH_TABLE_COLUMNS\)/, 'extra columns are dropped')
  assert.match(table, /Array\.isArray\(data\.rows\)/, 'rows come from data.rows')
  assert.match(table, /allRows\.slice\(0, DASH_TABLE_ROWS\)/, 'rows are capped at 200')
  assert.match(table, /const hidden = allRows\.length - rows\.length/, 'the dropped row count is kept')
  assert.match(table, /jsx\('thead'/, 'a header row')
  assert.match(table, /jsx\('tbody'/, 'a body')
  assert.match(table, /S\.dashTableHead/, 'headers use the table head style')
  assert.match(table, /S\.dashTableCell/, 'cells use the table cell style')
  assert.match(table, /S\.dashTableMore/, 'the truncation note has its own style')
  assert.match(table, /`…\$\{hidden\} more`/, 'the note counts dropped rows as …N more')
  assert.match(table, /data\.empty\) \|\| 'No rows'/, 'an empty table falls back to data.empty or No rows')
  assert.match(table, /hidden > 0/, 'the note is shown only when rows were dropped')
})

test('list draws text with hint and tone; text keeps line breaks; markdown uses MessageTextContent', () => {
  const renderer = body('DashboardBlockBody')
  const list = renderer.slice(renderer.indexOf("which === 'list'"), renderer.indexOf("which === 'text'"))
  const text = renderer.slice(renderer.indexOf("which === 'text'"), renderer.indexOf("const markdown"))
  const markdown = renderer.slice(renderer.indexOf('const markdown'))
  const styles = dashStyles()

  assert.match(source, /const DASH_LIST_ITEMS = 50/, 'at most 50 list items')
  assert.match(list, /items\.slice\(0, DASH_LIST_ITEMS\)/, 'list items are capped')
  assert.match(list, /jsx\('ul'/, 'a list is a ul')
  assert.match(list, /jsxs\(\s*'li'/, 'each point is an li')
  assert.match(list, /typeof item === 'object' \? item : \{ text: item \}/, 'a bare string becomes a text item')
  assert.match(list, /S\.dashListText/, 'item text uses its style')
  assert.match(list, /S\.dashListHint/, 'hints use their style')
  assert.match(list, /entry\.text/, 'text comes from the item')
  assert.match(list, /entry\.hint/, 'hint is optional')
  assert.match(list, /toneStyle\(entry\.tone\)/, 'the item tone drives its colour')

  assert.match(text, /typeof data\.text === 'string'/, 'text comes from data.text')
  assert.match(text, /S\.dashText/, 'text uses its own style')
  assert.match(styles, /dashText: \{[^}]*whiteSpace: 'pre-wrap'/, 'text preserves line breaks')

  assert.match(markdown, /typeof data\.markdown === 'string'/, 'markdown comes from data.markdown')
  assert.match(markdown, /S\.dashMarkdown/, 'markdown uses its own wrapper style')
  assert.match(markdown, /jsx\(MessageTextContent, \{ media: false, text: markdown \}\)/,
    'markdown renders through MessageTextContent')
  assert.match(markdown, /: jsx\('div', \{ style: S\.dashText, children: markdown \}\)/,
    'the preformatted fallback stays when MessageTextContent is absent')
  assert.match(source, /^\s*MessageTextContent,$/m, 'MessageTextContent is already imported from the SDK')
})

test('the card heads the block with title and source, shows the error, hides missing', () => {
  const card = body('DashboardBlockCard')

  assert.match(card, /block\.title \|\| block\.id \|\| 'Block'/, 'the card title is the block title')
  assert.match(card, /block\.source \|\| 'builtin'/, 'the source badge defaults to builtin')
  assert.match(card, /status === 'missing' && !block\.result/, 'a missing block without a result is skipped')
  assert.match(card, /return null/, 'that block draws nothing')
  assert.match(card, /status === 'error'/, 'an error status is called out')
  assert.match(card, /role: 'alert'/, 'the error is announced')
  assert.match(card, /style: S\.dashError/, 'the error uses the error style')
  assert.match(card, /block\.error/, 'the error text is the block error')
  assert.match(card, /jsx\(DashboardBlockBody, \{/, 'the body is delegated to DashboardBlockBody')
  assert.match(card, /kind: block\.kind \|\| \(block\.result && block\.result\.kind\) \|\| 'metrics'/,
    'the envelope kind is the fallback, metrics the default')
})

test('the table, list, text and markdown styles exist and use theme tokens only', () => {
  const styles = dashStyles()
  const added = styles.slice(styles.indexOf('  dashEmpty:'), styles.indexOf('  // The GitHub surface'))

  for (const key of [
    'dashEmpty:',
    'dashTableWrap:',
    'dashTable:',
    'dashTableHead:',
    'dashTableCell:',
    'dashTableMore:',
    'dashList:',
    'dashListItem:',
    'dashListText:',
    'dashListHint:',
    'dashText:',
    'dashMarkdown:'
  ]) {
    assert.ok(added.includes(`  ${key}`), `${key} style missing from the dashboard styles`)
  }

  assert.doesNotMatch(added, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the new dashboard styles')
  assert.doesNotMatch(added, /rgb\(|rgba\(|hsl\(|hsla\(/, 'no raw colour function in the new dashboard styles')
  assert.match(added, /dashTableHead: \{[\s\S]*?var\(--ui-text-quaternary\)/, 'table heads use a text token')
  assert.match(added, /dashTableCell: \{[\s\S]*?var\(--ui-stroke-secondary\)/, 'table cells use a stroke token')
  assert.match(added, /dashListText: \{[^}]*var\(--ui-text-secondary\)/, 'list text uses a text token')
  assert.match(added, /dashListHint: \{[^}]*var\(--ui-text-quaternary\)/, 'list hints use a text token')
  assert.match(added, /dashText: \{[^}]*var\(--ui-text-secondary\)/, 'text uses a text token')
  assert.match(added, /dashMarkdown: \{[^}]*var\(--ui-text-secondary\)/, 'markdown uses a text token')
})

test('a stale block carries the stale badge and its updated_at age in the footer', () => {
  const card = body('DashboardBlockCard')
  const styles = dashStyles()

  assert.match(source, /function dashAgeText\(value, now = Date\.now\(\)\)/, 'one compact age helper')
  assert.match(source, /return `\$\{minutes\}m ago`/, 'minutes read 5m ago')
  assert.match(source, /return `\$\{hours\}h ago`/, 'hours read 2h ago')
  assert.match(card, /const age = dashAgeText\(block\.updated_at\)/, 'the age comes from updated_at')
  assert.match(card, /age \? jsx\('span', \{ style: S\.dashCardAge, children: age \}\) : null/,
    'the age is rendered only when updated_at is known')
  assert.match(card, /status === 'stale'/, 'stale has its own branch')
  assert.match(card, /variant: 'warn', children: 'stale'/, 'the stale badge reads stale')
  assert.match(card, /style: S\.dashCardFoot/, 'the footer is a separate row')
  assert.match(styles, /dashCardFoot: \{/, 'the footer style exists')
  assert.match(styles, /dashCardAge: \{[^}]*var\(--ui-text-quaternary\)/, 'the age uses a text token')
  assert.doesNotMatch(styles, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the dashboard styles')
  assert.doesNotMatch(styles, /rgb\(|rgba\(|hsl\(|hsla\(/, 'no raw colour function')
})

test('a script block refreshes itself with block_id through boardRest, then invalidates', () => {
  const card = body('DashboardBlockCard')
  const section = body('DashboardSection')

  assert.match(card, /const refreshBlock = \(\) => \{/, 'the card owns its refresh handler')
  assert.match(card,
    /boardRest\('\/dashboard\/refresh', \{ method: 'POST', body: \{ project_id: projectId, block_id: block\.id \} \}\)/,
    'the block refresh posts project_id and block_id through boardRest')
  assert.match(card, /queryClient\.invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'dashboard', projectId\] \}\)/,
    'a block refresh invalidates the same dashboard query key')
  assert.match(card, /children: 'Обновить'/, 'the block button is labelled Обновить')
  assert.match(card, /block\.source === 'script'/, 'only a script block can be recalculated')
  assert.match(section, /jsx\(DashboardBlockCard, \{ block, projectId, key: block\.id \|\| block\.title \}\)/,
    'the section hands the project id to each card')
  assert.doesNotMatch(card, /(?:^|[^.\w])fetch\(/, 'the card never fetches for itself')
  assert.doesNotMatch(card, /\/api\//, 'no direct gateway API path')
})

test('a skill block shows its source badge, the skill name and the age; missing draws nothing', () => {
  const card = body('DashboardBlockCard')
  const styles = dashStyles()

  assert.match(card, /String\(block\.source \|\| 'builtin'\)/, 'the source badge names skill')
  assert.match(card, /block\.source === 'skill' && block\.skill/,
    'the skill name is shown only for a skill block that names one')
  assert.match(card, /style: S\.dashCardSkill, children: String\(block\.skill\)/,
    'the skill name renders in its own span')
  assert.match(card, /dashAgeText\(block\.updated_at\)/, 'the age comes from updated_at')
  assert.match(card, /status === 'missing' && !block\.result/, 'a missing block without result is skipped')
  const missingAt = card.indexOf("status === 'missing' && !block.result")
  const skillAt = card.indexOf("block.source === 'skill'")

  assert.ok(missingAt > 0 && skillAt > missingAt, 'the missing guard returns before any skill badge is drawn')
  assert.ok(card.indexOf('return null') > 0 && card.indexOf('return null') < card.indexOf('return jsxs'),
    'the missing block returns null instead of a card')
  assert.match(styles, /dashCardSkill: \{[^}]*var\(--ui-text-tertiary\)/,
    'the skill name uses a theme text token')
  assert.doesNotMatch(styles, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the dashboard styles')
})

test('source_url draws one link: https direct, relative through the plugin file route', () => {
  const card = body('DashboardBlockCard')
  const helper = body('dashSourceHref')
  const styles = dashStyles()

  assert.match(source, /const DASH_FILE_ROUTE = '\/api\/plugins\/project-command-center\/dashboard\/file'/,
    'the plugin file route is one constant outside the card')
  assert.match(card, /const sourceHref = dashSourceHref\(block, projectId\)/,
    'the card asks the helper for the link')
  assert.match(card, /jsx\('a', \{/, 'the card draws an anchor')
  assert.match(card, /href: sourceHref/, 'the anchor href is the resolved source')
  assert.match(card, /target: '_blank'/, 'the source opens beside the app')
  assert.match(card, /rel: 'noreferrer'/, 'no referrer leaks to the artifact or the web')
  assert.match(card, /style: S\.dashCardLink,/, 'the link uses its own style')
  assert.match(card, /sourceHref\s*\n\s*\? jsx\('a'/, 'no anchor is drawn without a source')
  assert.doesNotMatch(card, /result\.source_url/, 'a dropped result source_url is not resurrected')
  assert.doesNotMatch(card, /(?:^|[^.\w])fetch\(/, 'the card never fetches for itself')
  assert.doesNotMatch(card, /\/api\//, 'the route string is not in the card source')

  assert.match(helper, /block && typeof block\.source_url === 'string' \? block\.source_url : ''/,
    'only a string source_url counts and it comes from the filtered top-level field')
  assert.doesNotMatch(helper, /result\.source_url/, 'a dropped result source_url is not resurrected')
  assert.match(helper, /\/\^https\?:\\\/\\\/\/i\.test\(text\)/, 'an http(s) URL is accepted')
  assert.match(helper, /return text/, 'an http(s) URL opens directly')
  assert.match(helper, /text\.startsWith\('\/'\)/, 'an absolute path is refused')
  assert.match(helper, /text\.split\(\/\[\\\\\/\]\/\)\.includes\('\.\.'\)/, 'a parent segment is refused')
  assert.ok(helper.includes("return `${DASH_FILE_ROUTE}?project_id=${encodeURIComponent(projectId)}&path=${encodeURIComponent(text)}`"),
    'a relative path opens through the plugin file route with encoded id and path')

  assert.match(styles, /dashCardLink: \{[^}]*var\(--ui-text-tertiary\)/,
    'the source link uses a theme text token')
  assert.doesNotMatch(styles, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the dashboard styles')
  assert.doesNotMatch(styles, /rgb\(|rgba\(|hsl\(|hsla\(/, 'no raw colour function')
})

// IMP-109 (AC-109-4): the cron form in the section header. What can silently break:
//   * the header carries the «Расписание» button, beside «Обновить», and the form
//     reads GET /dashboard/cron keyed by the project — never a host API directly;
//   * it offers the enabled checkbox, the four period presets with a free expression
//     field, the agent skill checkbox, the job state line and the error text;
//   * Сохранить, Запустить сейчас and Удалить POST the three cron routes and
//     invalidate both the dashboard and the cron query.
function cronStyles() {
  const start = source.indexOf('  dashCronPop: {')

  assert.ok(start >= 0, 'dashCronPop style missing from desktop/plugin.js')

  const end = source.indexOf('  // The GitHub surface', start)

  assert.ok(end > start, 'the cron styles have no end')

  return source.slice(start, end)
}

test('the header carries a Расписание popover that reads /dashboard/cron keyed by the project', () => {
  const section = body('DashboardSection')
  const cron = body('DashboardCronPopover')

  assert.match(section, /jsx\(DashboardCronPopover, \{ projectId \}\)/,
    'the section header mounts the cron form')
  assert.ok(section.indexOf('jsx(DashboardCronPopover, { projectId })') < section.indexOf("children: 'Обновить'"),
    'the cron button sits beside the refresh button')
  assert.match(cron, /queryKey: \[QUERY_ROOT, 'dashboard-cron', projectId\]/,
    'one cron key, naming the project')
  assert.match(cron,
    /queryFn: \(\) => boardRest\(`\/dashboard\/cron\?project_id=\$\{encodeURIComponent\(projectId \|\| ''\)\}`\)/,
    'one encoded project id, through the plugin REST door')
  assert.match(cron, /enabled: Boolean\(projectId\)/, 'no read without a project id')
  assert.match(cron, /staleTime: 10000/, 'the cron state stays fresh for 10 s')
  assert.match(cron, /retry: false/, 'a refused read is not retried')
  assert.equal((cron.match(/\/dashboard\/cron\?project_id=/g) || []).length, 1,
    'exactly one /dashboard/cron read')
})

test('the cron form offers the enabled and skill checkboxes, the presets and a free expression', () => {
  const cron = body('DashboardCronPopover')

  assert.match(source, /const DASH_CRON_PRESETS = \[/, 'the four fallback presets exist')
  for (const value of ['30m', '1h', '6h', '0 9 * * *']) {
    assert.ok(source.includes(`value: '${value}'`), `${value} is one of the presets`)
  }
  assert.match(cron, /children: \[jsx\(Codicon, \{ name: 'clock', size: '0\.75rem' \}\), 'Расписание'\]/,
    'the trigger is a Расписание button with a glyph')
  assert.match(cron, /'aria-label': 'Расписание'/, 'the trigger is labelled for assistive tech')
  assert.match(cron, /children: 'Автообновление'/, 'the enabled checkbox is labelled Автообновление')
  assert.match(cron, /setEnabled\(Boolean\(event\.target\.checked\)\)/, 'the enabled checkbox owns its state')
  assert.match(cron, /presets\.map\(preset => \{/, 'the presets come from the answer')
  assert.match(cron, /answer\.presets/, 'the backend list is used when it sends one')
  assert.match(cron, /onClick: \(\) => setSchedule\(value\)/, 'a preset fills the schedule field')
  assert.match(cron, /'aria-pressed': on/, 'the chosen period is marked')
  assert.match(cron, /style: on \? \{ \.\.\.S\.dashCronChip, \.\.\.S\.dashCronChipOn \} : S\.dashCronChip/,
    'the chosen period takes the highlighted style')
  assert.match(cron, /'aria-label': 'Своё выражение расписания'/, 'the free expression field is labelled')
  assert.match(cron, /onChange: event => setSchedule\(event\.target\.value\)/, 'the field feeds the schedule')
  assert.match(cron, /children: 'Skill-блоки агентом'/, 'the agent skill checkbox is labelled')
  assert.match(cron, /setAgentBlocks\(Boolean\(event\.target\.checked\)\)/, 'the skill checkbox owns its state')
  assert.match(cron, /typeof stored\.enabled === 'boolean'/, 'the form starts from the stored settings')
  assert.match(cron, /answer\.defaults/, 'the defaults fill a project with no settings yet')
})

test('the cron state line names the state, next and last run, the error and the job id', () => {
  const cron = body('DashboardCronPopover')

  assert.match(cron, /const job = answer && answer\.job \? answer\.job : null/, 'the job comes from the answer')
  assert.match(cron, /'Задача не создана'/, 'no job reads as not created')
  assert.match(cron, /job\.enabled === false \? 'на паузе' : 'включена'/, 'the state covers paused and enabled')
  assert.match(cron, /job\.state/, 'the backend state word is shown')
  assert.match(cron, /job\.next_run_at/, 'the next run is read from the job')
  assert.match(cron, /job\.last_run_at/, 'the last run is read from the job')
  assert.match(cron, /job\.last_status/, 'the last status sits beside it')
  assert.match(cron, /job\.last_error/, 'the last error is shown')
  assert.match(cron, /job\.id/, 'the job id is shown')
  assert.match(cron, /Следующий запуск:/, 'the next run has its label')
  assert.match(cron, /Последний запуск:/, 'the last run has its label')
  assert.match(cron, /'hermes CLI не найден'/, 'a missing CLI is called out')
  assert.match(cron, /available\.cli === false/, 'only an explicit false blocks the form')
})

test('Сохранить, Запустить сейчас and Удалить POST the cron routes and refresh both queries', () => {
  const cron = body('DashboardCronPopover')

  assert.match(cron, /children: 'Сохранить'/, 'the save button is labelled Сохранить')
  assert.match(cron, /children: 'Запустить сейчас'/, 'the run button is labelled Запустить сейчас')
  assert.match(cron, /children: 'Удалить'/, 'the remove button is labelled Удалить')
  assert.match(cron, /'\/dashboard\/cron',\n\s*\{ project_id: projectId, enabled, schedule: text, agent_blocks: agentBlocks \}/,
    'save posts project_id, enabled, the schedule and the skill flag to /dashboard/cron')
  assert.match(cron, /post\('\/dashboard\/cron\/run', \{ project_id: projectId \}/,
    'run now posts the project id to /dashboard/cron/run')
  assert.match(cron, /post\('\/dashboard\/cron\/remove', \{ project_id: projectId \}/,
    'remove posts the project id to /dashboard/cron/remove')
  assert.match(cron, /boardRest\(path, \{ method: 'POST', body \}\)/, 'every write is one POST through boardRest')
  assert.equal((cron.match(/disabled: cliMissing \|\| busy \|\| !job/g) || []).length, 2,
    'run and remove are disabled while there is no job')
  assert.match(cron, /disabled: cliMissing \|\| busy,/g, 'save is enabled with no job yet')
  assert.match(cron, /queryClient\.invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'dashboard', projectId\] \}\)/,
    'a write invalidates the dashboard query')
  assert.match(cron, /queryClient\.invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'dashboard-cron', projectId\] \}\)/,
    'a write invalidates the cron query')
  assert.match(cron, /role: 'alert'/, 'an error is announced as text in the form')
  assert.match(cron, /res\.ok === false/, 'an ok:false answer is treated as a failure')
})

test('the cron form never fetches, keeps to theme tokens and adds no import', () => {
  const cron = body('DashboardCronPopover')
  const styles = cronStyles()
  const specifiers = [...source.matchAll(/from '([^']+)'/g)].map(match => match[1])
  const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

  assert.doesNotMatch(cron, /(?:^|[^.\w])fetch\(/, 'the form never fetches for itself')
  assert.doesNotMatch(cron, /\/api\//, 'no direct gateway API path')
  assert.doesNotMatch(cron, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the form')
  assert.doesNotMatch(cron, /rgb\(|rgba\(|hsl\(|hsla\(/, 'no raw colour function in the form')
  assert.doesNotMatch(styles, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the cron styles')
  assert.doesNotMatch(styles, /rgb\(|rgba\(|hsl\(|hsla\(/, 'no raw colour function in the cron styles')
  assert.match(styles, /dashCronPop: \{[^}]*flexDirection: 'column'/, 'the form lays out as a column')
  assert.match(styles, /dashCronChipOn: \{[\s\S]*?var\(--ui-accent\)/, 'the chosen period uses the accent token')
  assert.match(styles, /dashCronError: \{[^}]*var\(--dt-destructive\)/, 'the error uses the destructive token')
  assert.match(styles, /dashCronWarn: \{[^}]*var\(--ui-orange\)/, 'the CLI warning uses the orange token')
  for (const specifier of specifiers) assert.ok(allowed.has(specifier), `${specifier} is not allowed`)
  assert.match(source, /^\s*Popover,$/m, 'Popover is already imported from the SDK')
  assert.match(source, /^\s*PopoverTrigger,$/m, 'PopoverTrigger is already imported from the SDK')
  assert.match(source, /^\s*PopoverContent,$/m, 'PopoverContent is already imported from the SDK')
})
