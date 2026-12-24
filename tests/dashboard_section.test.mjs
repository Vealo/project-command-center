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

  assert.match(card, /block\.result && block\.result\.data/, 'metrics come from the block result data')
  assert.match(card, /Array\.isArray\(data\.items\)/, 'items are the metrics list')
  assert.match(card, /S\.dashMetrics/, 'metrics lay out as a grid')
  assert.match(card, /item\.label/, 'each chip has a label')
  assert.match(card, /item\.value/, 'each chip has a value')
  assert.match(card, /item\.hint/, 'each chip has an optional hint')
  assert.match(card, /toneStyle\(item\.tone\)/, 'the value colour is driven by the tone')
  assert.match(card, /tone === 'ok'/, 'ok has its own tone')
  assert.match(card, /tone === 'bad'/, 'bad has its own tone')
  assert.match(card, /tone === 'warn'/, 'warn has its own tone')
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

  assert.doesNotMatch(section, /(?:^|[^.\w])fetch\(/, 'the section never fetches for itself')
  assert.doesNotMatch(card, /(?:^|[^.\w])fetch\(/, 'the card never fetches for itself')
  assert.doesNotMatch(section, /\/api\//, 'no direct gateway API path')
  assert.doesNotMatch(card, /\/api\//, 'no direct gateway API path')

  const specifiers = [...source.matchAll(/from '([^']+)'/g)].map(match => match[1])
  const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

  for (const specifier of specifiers) assert.ok(allowed.has(specifier), `${specifier} is not allowed`)
  assert.doesNotMatch(section, /ConfirmDialog|DropdownMenuSeparator/, 'no component this build lacks')
  assert.doesNotMatch(card, /ConfirmDialog|DropdownMenuSeparator/, 'no component this build lacks')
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
