// The board card's session menu, pinned at the source level like the other UI suites.
//
// What can silently break here is structural, not numeric:
//   * a menu button nested inside `RowButton` is a <button> in a <button>, and the click opens the
//     chat instead of the menu — so the two must be SIBLINGS;
//   * every verb must be the gateway's own JSON-RPC (no /api/sessions fetch, no new module);
//   * `session.mutate` must stay revision-fenced and retry-idempotent: one request_id per action,
//     `expected_revision` from the row, one retry on `revision_conflict`;
//   * Delete must stay behind a confirm dialog of the plugin's own (ConfirmDialog is not in this
//     build's SDK surface, so the guard is Dialog + two buttons).
//
// Run with:
//   node --test tests/session_actions.test.mjs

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

test('the card and its menu are siblings, never nested buttons', () => {
  const card = body('SessionCard')

  assert.match(card, /jsxs\('div', \{\s*className: 'pcc-card-row',/, 'the card needs a wrapper element')
  assert.match(card, /jsx\(RowButton, \{/, 'the card is still the row-shaped button')
  assert.match(card, /jsx\(SessionActionsMenu, \{ session \}/, 'the menu is mounted beside the card')

  const open = card.indexOf('jsx(RowButton, {')
  const close = card.indexOf('jsx(SessionActionsMenu')

  assert.ok(close > open, 'the menu must come after the card button, outside it')

  const between = card.slice(open, close)

  assert.doesNotMatch(between, /DropdownMenu/, 'no dropdown inside the row button')
  assert.doesNotMatch(between, /SessionActionsMenu/, 'the trigger is not a child of the card')
  // The wrapper must shrink-wrap: S.card is width:100%, which would push the trigger out of a
  // flex row that let the card keep its own width.
  assert.match(card, /flex: '1 1 auto', width: 'auto'/, 'the card flexes beside the trigger')
})

test('the trigger names its session and keeps the row click guard', () => {
  const menu = body('SessionActionsMenu')

  assert.match(menu, /'aria-label': `Session actions: \$\{title\}`/, 'the trigger is named per session')
  assert.match(menu, /'data-pcc-noclick': 'true'/, 'the trigger is not the row')
  assert.match(menu, /onClick: event => event\.stopPropagation\(\)/, 'its click never reaches the row')
  assert.match(menu, /onPointerDown: event => event\.stopPropagation\(\)/)
})

test('every verb is the gateway RPC the architecture doc names', () => {
  const menu = body('SessionActionsMenu')

  for (const method of ['session.compress', 'session.export', 'session.set_hidden', 'session.archive',
    'session.delete', 'session.mutate']) {
    assert.ok(source.includes(`'${method}'`), `${method} is never called`)
  }
  assert.doesNotMatch(menu, /(?:^|[^.\w])fetch\(/, 'the renderer never fetches for itself')
  assert.doesNotMatch(source, /\/api\/sessions/, 'no sessions fetch: RPC only')
  assert.match(body('sessionRequestId'), /crypto\.randomUUID\(\)/, 'the request_id is a UUID')
})

test('the mute is one call: one id per action, reused by the retry', () => {
  const mutate = body('mutateMembership')

  assert.match(mutate, /expected_revision: expected/, 'the write is revision-fenced')
  assert.match(mutate, /operation: 'sidebar'/)
  assert.match(mutate, /project_membership: \{ state: membership\.state, project_id: membership\.project_id \}/)
  assert.match(mutate, /project_membership: \{ state: membership\.state \}/, 'detached/auto carry no id')
  assert.match(mutate, /sessionRefusal\(err\) !== 'revision_conflict'/, 'only a conflict is retried')
  assert.match(mutate, /readSessionRow\(sessionId\)\.then\(fresh/, 'the retry reads the row again')
  // The retry must be the SAME request: `send` closes over the one requestId, never a second UUID.
  assert.equal((mutate.match(/request_id: requestId/g) || []).length, 1,
    'one request_id for both attempts')
  assert.match(body('sessionRequestId'), /store\.get\(key\)/, 'a repeat of one verb keeps its id')
  assert.match(body('SessionActionsMenu'), /requests\.current\.delete\(key\)/,
    'only a committed write retires the id')
})

test('the fence comes from the plugin read, not from session.list', () => {
  const read = body('readSessionRow')

  assert.match(read, /\/sessions\/labels\?ids=\$\{encodeURIComponent\(sessionId\)\}&refresh=1/,
    'the row is read from the route that owns state.db, cache bypassed')
  assert.match(body('useSessionRowState'), /enabled: Boolean\(sessionId\) && Boolean\(enabled\)/,
    'no read until the menu opens')
  assert.match(body('SessionActionsMenu'), /const fenced = Boolean\(row\) && Number\.isFinite\(row\.revision\)/,
    'a verb that writes needs a revision')
})

test('the project picker reads the tree the way the contract names it', () => {
  const menu = body('SessionActionsMenu')

  assert.match(menu, /host\.request\('projects\.tree', \{ preview_limit: 1, \.\.\.profileParam\(\) \}\)/)
  assert.match(menu, /project\.isNoProject !== true && project\.isAuto !== true/,
    'the Home and auto buckets are not projects')
  assert.match(menu, /project_id: project\.id, state: 'assigned'/)
  assert.match(menu, /state: 'detached'/)
  assert.match(menu, /state: 'auto'/)
})

test('delete is behind the plugin confirm dialog and every write refreshes the board', () => {
  const menu = body('SessionActionsMenu')
  const dialog = body('DeleteSessionDialog')
  const refresh = body('refreshAfterSessionWrite')

  assert.match(menu, /jsx\(\s*DeleteSessionDialog,/, 'delete asks first')
  assert.match(dialog, /variant: 'destructive'/, 'the confirming button is the destructive one')
  assert.match(menu, /setConfirmDelete\(true\)/)
  assert.match(refresh, /invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'board'\] \}\)/)
})

test('the refusal is a state: busy, lock and conflict are reported as sentences', () => {
  const states = source.slice(source.indexOf('const SESSION_ACTION_STATES'), source.indexOf('function sessionRefusal'))

  for (const reason of ['session_busy', 'lock_held', 'revision_conflict']) {
    assert.ok(states.includes(reason), `${reason} is not a named state`)
  }
  assert.match(body('sessionActionText'), /SESSION_ACTION_STATES\[reason\]/,
    'the state sentence wins over the raw code')
  assert.match(body('SessionActionsMenu'), /res\.lock_held === true \|\| res\.compressed === false/,
    'a compression lock is an answer, not an exception')
})

test('the export path reports a clipboard that refused', () => {
  const menu = body('SessionActionsMenu')

  assert.match(menu, /writeClipboardText\(text\)/)
  assert.match(menu, /ok === false[\s\S]{0,120}clipboard refused it/,
    'a false from the clipboard is an error, never a success toast')
})

test('no new module and no hardcoded colour in the card', () => {
  const specifiers = [...source.matchAll(/from '([^']+)'/g)].map(match => match[1])
  const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

  for (const specifier of specifiers) assert.ok(allowed.has(specifier), `${specifier} is not allowed`)

  const card = body('SessionCard')
  const menu = body('SessionActionsMenu')
  const dialog = body('BindProjectDialog')

  for (const block of [card, menu, dialog]) {
    assert.doesNotMatch(block, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour')
    assert.doesNotMatch(block, /rgb\(|rgba\(|hsl\(/, 'no raw colour function')
  }
})
