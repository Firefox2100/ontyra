/**
 * Anchors name the machine.
 *
 * A shared daemon that fills in `file:` hosts itself cannot tell two devices apart, so the plugin
 * says which one it is: this machine's name goes into every path anchor, and into anchors the model
 * writes by hand. These cases pin the rewriting, including the Windows two-slash form where the
 * drive letter looks like a host.
 */

import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  fileUri,
  hostOf,
  qualifyFileUri,
  qualifyOps,
  recallContext,
  workspaceRoot,
} from '../lib/context.js'

const HOST = hostOf()

test('the host is a URI-safe name, never empty', () => {
  assert.match(HOST, /^[a-z0-9.-]+$/)
})

test('a Windows path becomes a file URI on this host', () => {
  assert.equal(fileUri('D:\\GitHub\\ontyra'), `file://${HOST}/D:/GitHub/ontyra`)
})

test('a POSIX path becomes a file URI on this host', () => {
  assert.equal(fileUri('/home/me/repo/'), `file://${HOST}/home/me/repo`)
})

test('a trailing separator does not leave a trailing slash', () => {
  assert.ok(!fileUri('/tmp/').endsWith('/'))
})

test('a host-less URI gets this machine', () => {
  assert.equal(qualifyFileUri('file:///D:/repo'), `file://${HOST}/D:/repo`)
})

test('the two-slash Windows form keeps its drive letter', () => {
  // `file://D:/repo` parses as host `d`: the drive letter must go back into the path.
  assert.equal(qualifyFileUri('file://D:/repo'), `file://${HOST}/D:/repo`)
})

test('localhost is replaced: it is what the daemon would have written', () => {
  assert.equal(qualifyFileUri('file://localhost/D:/repo'), `file://${HOST}/D:/repo`)
})

test('another machine name is replaced too: this process is the one that knows', () => {
  // A model that copied `ai-pc` out of a Tailscale device name, or out of some other memory,
  // would otherwise anchor the memory to a machine that never wrote it — silently dead.
  assert.equal(qualifyFileUri('file://otherbox/D:/repo'), `file://${HOST}/D:/repo`)
  assert.equal(qualifyFileUri('file://ai-pc/home/x/workspace'), `file://${HOST}/home/x/workspace`)
})

test('non-file URIs and non-strings pass through untouched', () => {
  assert.equal(qualifyFileUri('https://example.com/a'), 'https://example.com/a')
  assert.equal(qualifyFileUri('doi:10.1000/xyz'), 'doi:10.1000/xyz')
  assert.equal(qualifyFileUri(undefined), undefined)
})

test('the recall context carries the qualified cwd', () => {
  const context = recallContext({ cwd: 'D:\\GitHub\\ontyra', session: 's1' })
  assert.deepEqual(context.uris, [`file://${HOST}/D:/GitHub/ontyra`])
  assert.equal(context.session, 's1')
  assert.equal(context.workspace, `file://${HOST}/D:/GitHub/ontyra`)
})

test('the workspace is the git root across repository subdirectories', () => {
  const root = mkdtempSync(join(tmpdir(), 'ontyra-dsh-context-'))
  try {
    execFileSync('git', ['init', '-q', root])
    const nested = join(root, 'src', 'nested')
    mkdirSync(nested, { recursive: true })
    assert.equal(workspaceRoot(nested), root)
    const context = recallContext({ cwd: nested, session: 's1' })
    assert.equal(context.workspace, fileUri(root))
    assert.deepEqual(context.uris, [fileUri(nested), fileUri(root)])
    assert.ok(context.signals.some((signal) => signal.concept === 'git'))
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('outside git the workspace falls back to cwd', () => {
  const dir = mkdtempSync(join(tmpdir(), 'ontyra-dsh-no-git-'))
  try {
    assert.equal(workspaceRoot(dir), dir)
    assert.equal(recallContext({ cwd: dir, session: 's1' }).workspace, fileUri(dir))
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('anchors a model wrote are qualified, and the argument is not mutated', () => {
  const ops = [
    { op: 'add', kind: 'lesson', fields: { text: 'x', anchors: [{ uri: 'file:///D:/repo', match: 'subtree' }] } },
    { op: 'revise', memory: 'memory:abc', fields: { anchors: [{ uri: 'file://localhost/D:/repo' }] } },
    { op: 'add', kind: 'fact', fields: { text: 'no anchors here' } },
    { op: 'retract', memory: 'memory:abc' },
  ]
  const out = qualifyOps(ops)
  assert.equal(out[0].fields.anchors[0].uri, `file://${HOST}/D:/repo`)
  assert.equal(out[1].fields.anchors[0].uri, `file://${HOST}/D:/repo`)
  assert.equal(ops[0].fields.anchors[0].uri, 'file:///D:/repo')
  assert.equal(out[2].fields, ops[2].fields)
  assert.equal(out[3], ops[3])
})

test('a session on another machine reports no local paths or signals', () => {
  const context = recallContext({ cwd: null, session: 's1' })
  assert.deepEqual(context.uris, [])
  assert.deepEqual(context.signals, [])
  assert.equal(context.session, 's1')
})
