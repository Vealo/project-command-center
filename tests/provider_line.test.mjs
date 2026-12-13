// The provider line above the GitHub tabs, pinned at the source level like the other UI suites.
//
// What can silently break here is behavioural, not numeric:
//   * the line is one read (GET /provider?path=) and one query key — a second read, or a key without
//     the folder, would either double the git call or show another project's host;
//   * it is drawn ONLY when the route named a provider: a folder outside git, a repository with no
//     remote and an older gateway with no /provider have nothing to say, and a failed read must be
//     silence rather than an error inside the section;
//   * `supported === false` adds exactly one quiet sentence, and each reason has its own words —
//     "needs an API token for <host>" is the honest state of this machine today;
//   * the whole thing is text: no fetch to a hosting API, no new import, no hex colour, colours only
//     through the theme tokens.
//
// Run with:
//   node --test tests/provider_line.test.mjs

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

// The provider lines of the section, isolated: the query, the derivation and the render block.
function providerQuery(section) {
  const start = section.indexOf('const providerQuery = useQuery({')

  assert.ok(start >= 0, 'GithubSection does not read /provider')

  const end = section.indexOf('})', start)

  return section.slice(start, end + 2)
}

function providerBlock(section) {
  const start = section.indexOf('const provider = (providerQuery.data')

  assert.ok(start >= 0, 'the section does not derive a provider from the read')

  const end = section.indexOf('// Scroll the requested issue', start)

  assert.ok(end > start, 'the provider block has no end')

  return section.slice(start, end)
}

test('the section asks /provider once, keyed by the folder, 60 s stale and never retried', () => {
  const section = body('GithubSection')
  const query = providerQuery(section)

  assert.match(query, /enabled: Boolean\(folder\)/, 'no read without a folder')
  assert.match(query, /queryKey: \[QUERY_ROOT, 'provider', folder\]/, 'one key, naming the folder')
  assert.match(query, /queryFn: \(\) => boardRest\(`\/provider\?path=\$\{encodeURIComponent\(folder \|\| ''\)\}`\)/,
    'one encoded folder, through the plugin REST door')
  assert.match(query, /retry: false/, 'a refused read is not retried')
  assert.match(query, /staleTime: 60000/, 'the host does not change without the remote')
  assert.equal((section.match(/\/provider\?path=/g) || []).length, 1, 'exactly one /provider read')
  assert.equal((section.match(/'provider'/g) || []).length, 1, 'exactly one provider query key')
})

test('the line is drawn only when a provider was named', () => {
  const section = body('GithubSection')
  const block = providerBlock(section)

  assert.match(block, /const provider = \(providerQuery\.data && providerQuery\.data\.provider\) \|\| null/,
    'a provider comes from the answer, nothing else')
  assert.match(block, /const providerName = provider\s*\?/, 'a name is derived only from that provider')
  assert.match(section, /providerName\s*\n\s*\? jsxs\('div', \{\s*\n\s*style: S\.ghProvider/, 'the line is gated on the name')
  assert.match(section, /: null,\s*\n\s*jsxs\('div', \{\s*\n\s*style: S\.ghToolbar/, 'and renders nothing instead')
  // Loading and failure are both "no provider": no spinner, no retry banner, no alert.
  assert.doesNotMatch(section, /providerQuery\.isError|providerQuery\.isLoading|providerQuery\.error/,
    'a pending or refused read is silence, not a state')
})

test('only supported === false earns the quiet sentence, one per reason', () => {
  const section = body('GithubSection')
  const block = providerBlock(section)

  assert.match(block, /provider && provider\.supported === false/, 'the sentence is for unsupported hosts')
  assert.match(block, /provider\.reason === 'anonymous'/, 'an anonymous read is named, not an error')
  assert.match(block, /provider\.reason === 'no_api_token'/, 'the missing token is a named reason')
  assert.match(block, /`Issues and merge requests need an API token for \$\{provider\.host\}\.`/,
    'the token sentence names the host')
  assert.match(block, /provider\.reason === 'unsupported_provider'/, 'an unknown host is a named reason')
  assert.match(block, /'This host is not supported yet\.'/, 'and has its own sentence')
  assert.match(section, /providerNote \? jsx\('span', \{ style: S\.ghProviderNote, children: providerNote \}\) : null/,
    'the sentence rides beside the name, once')
  assert.match(block, /: ''\s*\n\s*\n/, 'an unknown reason says nothing rather than inventing words')
})

test('the line sits above the tabs and below the section header', () => {
  const section = body('GithubSection')
  const head = section.indexOf("children: 'On GitHub'")
  const line = section.indexOf("providerName\n        ? jsxs('div'")
  const tabs = section.indexOf('jsx(SegmentedControl')

  assert.ok(head > 0, 'the section header is there')
  assert.ok(line > head, 'the provider line follows the header')
  assert.ok(tabs > line, 'and precedes the tab strip')
})

test('the line is text: no request of its own, no hosting API, no new import', () => {
  const section = body('GithubSection')
  const block = providerBlock(section)

  assert.doesNotMatch(block, /(?:^|[^.\w])fetch\(/, 'the renderer never fetches for itself')
  assert.doesNotMatch(source, /api\.github\.com/, 'the UI never talks to a hosting API directly')
  assert.doesNotMatch(source, /gitlab\.com\/api|api\/v4/, 'and never builds a provider URL')

  const specifiers = [...source.matchAll(/from '([^']+)'/g)].map(match => match[1])
  const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

  for (const specifier of specifiers) assert.ok(allowed.has(specifier), `${specifier} is not allowed`)
  // The components ConfirmDialog and DropdownMenuSeparator are absent from this build: importing one
  // is what stopped the plugin loading.
  assert.doesNotMatch(section, /ConfirmDialog|DropdownMenuSeparator/, 'no component this build lacks')
})

test('no hardcoded colour, theme tokens only', () => {
  const section = body('GithubSection')
  const block = providerBlock(section)
  const styles = source.slice(source.indexOf('  ghProvider: {'), source.indexOf('  ghToolbar:'))
  const render = section.slice(section.indexOf("providerName\n        ? jsxs('div'"),
    section.indexOf("jsxs('div', {\n        style: S.ghToolbar"))

  assert.doesNotMatch(block, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the provider block')
  assert.doesNotMatch(render, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the rendered line')
  assert.doesNotMatch(styles, /#[0-9a-fA-F]{3,8}\b/, 'no hex colour in the provider styles')
  assert.doesNotMatch(styles, /rgb\(|rgba\(|hsl\(/, 'no raw colour function')
  assert.match(styles, /var\(--ui-text-tertiary\)/, 'the name is a muted token')
  assert.match(styles, /var\(--ui-text-quaternary\)/, 'the sentence is quieter still')
  assert.doesNotMatch(render, /style: \{[^}]*\b(?:background|color|border)\b/, 'the line takes its layout from the table')
})
