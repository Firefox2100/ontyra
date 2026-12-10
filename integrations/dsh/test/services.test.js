// What a Host half may touch: Cordis refuses a read of a service the plugin did not declare with
// `cannot get property "sessionProjections" without inject`, and the throw only surfaces as a
// warning in the Host log — the tools keep working, so nothing else notices the loss. These two
// checks make that class of breakage loud here instead: every `ctx.<service>` read must be
// declared, and every import must resolve inside the harness.

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

/** The context API itself rather than a service: reading these needs no declaration. */
const API = new Set([
  'on', 'once', 'off', 'effect', 'inject', 'logger', 'fiber', 'get', 'reflect', 'events', 'set',
])

const LIB = [
  'client.js', 'context.js', 'http.js', 'index.js', 'inject-core.js', 'inject.js', 'ontyra.js',
  'outbox.js', 'review.js', 'settings.js', 'skill.js', 'tools.js',
]

/** @param {string} file @returns {string} */
function source(file) {
  return readFileSync(new URL(`../lib/${file}`, import.meta.url), 'utf8')
}

/**
 * The same source without its comments: prose mentions `ctx.webServer` to explain the route, and a
 * read inside a comment is not a read.
 *
 * @param {string} file
 * @returns {string}
 */
function code(file) {
  return source(file)
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^\s*\/\/.*$/gm, '')
}

test('the Host half declares every service it reads', () => {
  const host = source('index.js')
  const declared = /export const inject = \[([^\]]*)\]/.exec(host)?.[1] ?? ''
  const names = new Set(
    declared.split(',').map((name) => name.trim().replace(/['"]/g, '')).filter(Boolean),
  )
  assert.ok(names.has('tools'), 'the tools are the one thing the plugin cannot do without')
  assert.ok(names.has('sessionProjections'), 'injection reads it on every step')

  const used = new Set()
  for (const file of LIB.filter((name) => name !== 'client.js')) {
    for (const match of code(file).matchAll(/\bctx\.([A-Za-z][A-Za-z0-9]*)/g)) used.add(match[1])
  }
  const undeclared = [...used].filter((name) => !API.has(name) && !names.has(name))
  assert.deepEqual(
    undeclared,
    [],
    `declare these with ctx.inject or in \`inject\`: ${undeclared.join(', ')}`,
  )
})

test('the browser half declares every service it reads', () => {
  const browser = source('client.js')
  const declared = /const inject = \[([^\]]*)\]/.exec(browser)?.[1] ?? ''
  const names = new Set(
    declared.split(',').map((name) => name.trim().replace(/['"]/g, '')).filter(Boolean),
  )
  assert.ok(names.has('slots'), 'both halves register into slots')

  const used = new Set()
  for (const match of code('client.js').matchAll(/\bctx\.([A-Za-z][A-Za-z0-9]*)/g)) used.add(match[1])
  const undeclared = [...used].filter((name) => !API.has(name) && !names.has(name))
  assert.deepEqual(
    undeclared,
    [],
    `declare these in the browser half's \`inject\`: ${undeclared.join(', ')}`,
  )
})

test('the package imports nothing it does not ship or borrow from the harness', () => {
  /** @type {Set<string>} */
  const specifiers = new Set()
  for (const file of LIB.filter((name) => name !== 'client.js')) {
    for (const match of source(file).matchAll(/^import .* from '([^']+)'/gm)) specifiers.add(match[1])
  }
  const foreign = [...specifiers].filter(
    (specifier) =>
      !specifier.startsWith('node:') && !specifier.startsWith('@deepseek-ai/') && !specifier.startsWith('./'),
  )
  assert.deepEqual(foreign, [], `no build step, so these would not resolve: ${foreign.join(', ')}`)
})
