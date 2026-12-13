// The project page's folder block, pinned at the source level like the other UI suites.
//
// What can silently break here is structural, not numeric:
//   * a folder write must be the gateway's own JSON-RPC (projects.get / add_folder / remove_folder /
//     set_primary) — never a /api route and never a direct projects.db read, which boundary_lint
//     rejects and which would answer a different store than the tree does;
//   * a project must never lose its last folder: `remove_folder` in the core happily empties a
//     project (and clears primary_path), and a folderless project groups no chats at all, so the
//     guard is both on the button and inside the write;
//   * a folder write changes which project a cwd resolves to, so the tree, this project's rows and
//     the board are all stale the moment it lands;
//   * an empty path must not reach the store: 'folder path must not be empty' as a toast is a bug,
//     a disabled button is the fix.
//
// Run with:
//   node --test tests/project_folders.test.mjs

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

test('the panel is mounted on the project page, after the stats and before GitHub', () => {
  const page = body('ProjectDetailPage')

  assert.match(page, /jsx\(ProjectFoldersPanel, \{ project, projectId: project\.id \}\)/)

  const stats = page.indexOf("jsx(Stat, { label: 'Folders'")
  const panel = page.indexOf('jsx(ProjectFoldersPanel, {')
  const github = page.indexOf('jsx(GithubSection, {')

  assert.ok(stats > 0 && panel > stats, 'the block sits directly under the stat strip')
  assert.ok(github < 0 || panel < github, 'the folders block precedes the GitHub section')
})

test('every folder write is the gateway RPC the architecture doc names', () => {
  const panel = body('ProjectFoldersPanel')

  assert.match(panel, /host\.request\('projects\.get', \{ id: projectId, \.\.\.profileParam\(\) \}\)/,
    'the folders are read from the store, profile-scoped')
  assert.match(panel, /host\.request\('projects\.add_folder', \{ id: projectId, is_primary: asPrimary, path: value, \.\.\.profileParam\(\) \}\)/)
  assert.match(panel, /host\.request\('projects\.remove_folder', \{ id: projectId, path: target, \.\.\.profileParam\(\) \}\)/)
  assert.match(panel, /host\.request\('projects\.set_primary', \{ id: projectId, path: target, \.\.\.profileParam\(\) \}\)/)

  // A write asked without the profile would target whichever store the gateway happens to have
  // active under a multiplexed gateway, i.e. someone else's project.
  assert.equal((panel.match(/\.\.\.profileParam\(\)/g) || []).length, 4, 'all four RPCs carry the profile')
})

test('the block reads one query and never reaches around the gateway', () => {
  const panel = body('ProjectFoldersPanel')

  assert.match(panel, /enabled: Boolean\(projectId\)/, 'no read without a project')
  assert.match(panel, /queryKey: \[QUERY_ROOT, 'project-folders', projectId\]/)
  assert.doesNotMatch(panel, /(?:^|[^.\w])fetch\(/, 'the renderer never fetches for itself')
  assert.doesNotMatch(panel, /\/api\//, 'RPC only: no proxy route')
  assert.doesNotMatch(source, /projects\.db/, 'the plugin never opens the store file')

  const specifiers = [...source.matchAll(/from '([^']+)'/g)].map(match => match[1])
  const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

  for (const specifier of specifiers) assert.ok(allowed.has(specifier), `${specifier} is not allowed`)
})

test('the last folder cannot be removed, in the button and in the write', () => {
  const panel = body('ProjectFoldersPanel')

  assert.match(panel, /const lastFolder = folders\.length === 1/, 'the lone folder is a named state')
  assert.match(panel, /if \(busy \|\| folders\.length <= 1\) return/, 'the write guards itself too')

  const why = panel.indexOf('A project needs at least one folder: chats are grouped by it.')

  assert.ok(why > 0, 'the disabled Remove explains why')
  assert.match(panel.slice(why, why + 400), /disabled: true/, 'the lone folder keeps its Remove disabled')
  assert.match(panel, /jsx\(Tip, \{\s*label: 'A project needs at least one folder/, 'the sentence is a tip')
})

test('a folder write refreshes the folders, the tree, the project rows and the board', () => {
  const refresh = body('refreshAfterFolderWrite')

  assert.match(refresh, /invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'project-folders', projectId\] \}\)/)
  assert.match(refresh, /invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'tree'\] \}\)/)
  assert.match(refresh, /invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'project', projectId\] \}\)/)
  assert.match(refresh, /invalidateQueries\(\{ queryKey: \[QUERY_ROOT, 'board'\] \}\)/)

  const panel = body('ProjectFoldersPanel')

  assert.match(panel, /refreshAfterFolderWrite\(projectId\)/, 'the block runs it after every write')
  assert.equal((panel.match(/refreshAfterFolderWrite\(projectId\)/g) || []).length, 1,
    'one refresh on the write path, not one per verb')
})

test('an empty path never reaches the store', () => {
  const panel = body('ProjectFoldersPanel')

  assert.match(panel, /const path = draft\.trim\(\)/)
  assert.match(panel, /const canAdd = Boolean\(path\) && !busy/)
  assert.match(panel, /disabled: !canAdd/)
  assert.match(panel, /if \(!canAdd\) return/, 'Enter on an empty field is a no-op, not a request')
  // The core answers 'folder path must not be empty' (5063); the button is what keeps it from
  // being asked in the first place, and the value sent is the trimmed one.
  assert.match(panel, /const value = path/)
  assert.match(panel, /projects\.add_folder'[\s\S]{0,80}path: value/, 'the trimmed value is what is sent')
})

test('a refusal is a sentence on the panel, not a thrown code', () => {
  const panel = body('ProjectFoldersPanel')
  const refusal = body('projectFolderRefusal')

  assert.match(panel, /catch\(err => \{\s*setError\(projectFolderErrorText\(err,/, 'the write catches its own failure')
  assert.match(panel, /read\.isError && !read\.data/, 'a failed read says so too')
  assert.match(panel, /role: 'alert'/)

  for (const code of ['5062', '5063']) assert.ok(refusal.includes(code), `${code} is a named refusal`)
  assert.match(refusal, /data\.reason/, 'the structured reason wins when the core names one')
  // `add_folder` reports a missing project as a ValueError, i.e. code 5063 with "no such project":
  // the message has to be read before the code, or a vanished project is blamed on the path.
  assert.ok(refusal.indexOf('no such project') < refusal.indexOf('code === 5063'),
    'the message wins over 5063')

  const states = source.slice(source.indexOf('const PROJECT_FOLDER_STATES'), source.indexOf('const PROJECT_FOLDER_PENDING'))

  for (const reason of ['unknown_project', 'invalid_path', 'duplicate_primary_path']) {
    assert.ok(states.includes(reason), `${reason} is not a named state`)
  }
  assert.match(body('projectFolderErrorText'), /PROJECT_FOLDER_STATES\[reason\]/,
    'the sentence wins over the raw code')
})

test('a pending write disables the buttons and says what it is doing', () => {
  const panel = body('ProjectFoldersPanel')

  assert.match(panel, /const busy = Boolean\(pending\)/)
  assert.match(panel, /setPending\(key\)/)
  assert.match(panel, /\.finally\(\(\) => setPending\(''\)\)/)
  assert.ok((panel.match(/disabled: busy,?\n/g) || []).length >= 3, 'every verb is disabled mid-write')
  assert.match(panel, /PROJECT_FOLDER_PENDING\[pending\]/)
})

test('no hardcoded colour and no scope creep in the block', () => {
  const panel = body('ProjectFoldersPanel')

  assert.doesNotMatch(panel, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour')
  assert.doesNotMatch(panel, /rgb\(|rgba\(|hsl\(/, 'no raw colour function')
  assert.doesNotMatch(panel, /gitlab|provider|webapp/i, 'providers are S3, not this slice')
  assert.match(panel, /style: S\.foldersPanel/, 'layout comes from the one style table')
  assert.doesNotMatch(panel, /style: \{ (?:background|color|border):/, 'no style overrides the theme tokens')
})
