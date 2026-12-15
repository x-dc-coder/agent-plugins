#!/usr/bin/env node
/**
 * Node built-in tests for exp-contract cross-platform hooks (R31).
 *
 * Spawns both thin adapters across all four universal events and the four
 * behavior paths: allow, deny, continue context injection, and malformed JSON
 * fail-open diagnostics.
 */

import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { UNIVERSAL_EVENTS, normalizeInput } from '../hooks/core/normalize.mjs';
import { evaluatePolicy, SECRET_PATTERNS } from '../hooks/core/policy.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, '..');
const AGY_ADAPTER = path.join(PLUGIN_ROOT, 'hooks', 'adapters', 'agy.mjs');
const CLAUDE_ADAPTER = path.join(PLUGIN_ROOT, 'hooks', 'adapters', 'claude.mjs');

const EVENTS = [...UNIVERSAL_EVENTS];
const ADAPTERS = [
  { name: 'agy', kind: 'agy', file: AGY_ADAPTER },
  { name: 'claude', kind: 'claude', file: CLAUDE_ADAPTER },
];

const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'exp-contract-hooks-'));
const plainWorkspace = path.join(tempRoot, 'plain');
const expWorkspace = path.join(tempRoot, 'exp-repo');
const pendingWorkspace = path.join(tempRoot, 'pending-sync');
const activeRunWorkspace = path.join(tempRoot, 'active-run');
for (const dir of [plainWorkspace, expWorkspace, pendingWorkspace, activeRunWorkspace]) {
  fs.mkdirSync(dir, { recursive: true });
}

// Experiment workspace fixture.
fs.writeFileSync(path.join(expWorkspace, '.exp-contract.yaml'), 'schema_version: 1\nproject: paper-x\n', 'utf8');
const frozenDir = path.join(expWorkspace, 'prereg', 'sft', 'v1');
fs.mkdirSync(frozenDir, { recursive: true });
fs.writeFileSync(path.join(frozenDir, 'prereg.json'), '{"schema_version":1,"exp_slug":"sft","prereg_version":"v1"}\n', 'utf8');
fs.writeFileSync(path.join(frozenDir, 'prereg.frozen.json'), '{"schema_version":1,"prereg_sha256":"0"}\n', 'utf8');
const validPreregDir = path.join(expWorkspace, 'prereg', 'sft', 'v9');
fs.mkdirSync(validPreregDir, { recursive: true });
fs.writeFileSync(path.join(validPreregDir, 'prereg.json'), '{"schema_version":1}\n', 'utf8');
const malformedPreregDir = path.join(expWorkspace, 'prereg', 'sft', 'v8');
fs.mkdirSync(malformedPreregDir, { recursive: true });
fs.writeFileSync(path.join(malformedPreregDir, 'prereg.json'), '{"schema_version":1, broken\n', 'utf8');

const canonicalDir = path.join(expWorkspace, 'canonical');
const snapshotsDir = path.join(canonicalDir, 'snapshots');
fs.mkdirSync(snapshotsDir, { recursive: true });
const snapshotObj = { schema_version: 1, version: 'v1-submission', stage: 'submission', entries: [], bindings: [] };
const snapshotBytes = Buffer.from(JSON.stringify(snapshotObj), 'utf8');
fs.writeFileSync(path.join(snapshotsDir, 'v1-submission.json'), snapshotBytes);
const snapshotSha = crypto.createHash('sha256').update(snapshotBytes).digest('hex');
fs.writeFileSync(
  path.join(canonicalDir, 'CANONICAL.json'),
  JSON.stringify({
    schema_version: 1,
    current_version: 'v1-submission',
    snapshot_path: 'snapshots/v1-submission.json',
    snapshot_sha256: snapshotSha,
  }) + '\n',
  'utf8'
);
const brokenCanonicalDir = path.join(expWorkspace, 'canonical-broken');
fs.mkdirSync(path.join(brokenCanonicalDir, 'snapshots'), { recursive: true });
fs.writeFileSync(path.join(brokenCanonicalDir, 'snapshots', 'v1-submission.json'), '{}\n', 'utf8');
fs.writeFileSync(
  path.join(brokenCanonicalDir, 'CANONICAL.json'),
  JSON.stringify({
    schema_version: 1,
    current_version: 'v1-submission',
    snapshot_path: 'snapshots/v1-submission.json',
    snapshot_sha256: 'f'.repeat(64),
  }) + '\n',
  'utf8'
);
const driftDir = path.join(expWorkspace, 'prereg', 'sft', 'v7');
fs.mkdirSync(driftDir, { recursive: true });
fs.writeFileSync(path.join(driftDir, 'prereg.json'), '{"schema_version":1}\n', 'utf8');
fs.writeFileSync(
  path.join(driftDir, 'prereg.frozen.json'),
  JSON.stringify({ schema_version: 1, prereg_sha256: 'a'.repeat(64) }) + '\n',
  'utf8'
);

// Pending sync plan workspace.
fs.writeFileSync(path.join(pendingWorkspace, '.exp-contract.yaml'), 'schema_version: 1\n', 'utf8');
const plansDir = path.join(pendingWorkspace, 'sync', 'plans');
fs.mkdirSync(plansDir, { recursive: true });
fs.writeFileSync(
  path.join(plansDir, 'syncplan-20261215T100000Z-1a2b3c4d.json'),
  JSON.stringify({
    schema_version: 1,
    plan_id: 'syncplan-20261215T100000Z-1a2b3c4d',
    expires_at_utc: '2026-12-16T10:00:00Z',
    runs: [],
  }) + '\n',
  'utf8'
);

// Active run workspace.
fs.writeFileSync(path.join(activeRunWorkspace, '.exp-contract.yaml'), 'schema_version: 1\n', 'utf8');
fs.mkdirSync(path.join(activeRunWorkspace, 'runs'), { recursive: true });
fs.writeFileSync(
  path.join(activeRunWorkspace, 'runs', 'index.jsonl'),
  JSON.stringify({
    schema_version: 1,
    event_id: 'evt-20261215T093012Z-gpu03-1a2b3c4d',
    event_type: 'run_created',
    ts_utc: '2026-12-15T09:30:12Z',
    run_id: '20261215T093012Z-gpu03-sft-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
    node_id: 'gpu03',
    status: 'running',
  }) + '\n',
  'utf8'
);

after(() => {
  fs.rmSync(tempRoot, { recursive: true, force: true });
});

function makeEnv(extra = {}) {
  const env = { PATH: process.env.PATH || '' };
  for (const key of [
    'SystemRoot',
    'ComSpec',
    'PATHEXT',
    'windir',
    'HOME',
    'USERPROFILE',
    'TEMP',
    'TMP',
  ]) {
    if (process.env[key] !== undefined) env[key] = process.env[key];
  }
  return Object.assign(env, extra);
}

function runAdapter(adapter, input, env = null) {
  const result = spawnSync(process.execPath, [adapter.file], {
    input: typeof input === 'string' ? input : JSON.stringify(input),
    encoding: 'utf8',
    env: env ?? makeEnv(),
    timeout: 15000,
    windowsHide: true,
  });
  assert.equal(
    result.error,
    undefined,
    `${adapter.name} failed to spawn: ${result.error && result.error.message}`
  );
  return result;
}

function parseSingleJsonObject(adapter, stdout) {
  const trimmed = stdout.trim();
  assert.notEqual(trimmed, '', `${adapter.name} expected one JSON object on stdout`);
  assert.equal(trimmed.split('\n').length, 1, `${adapter.name} stdout must be a single JSON object`);
  const parsed = JSON.parse(trimmed);
  assert.ok(parsed && typeof parsed === 'object' && !Array.isArray(parsed));
  return parsed;
}

function assertContains(text, expected) {
  assert.equal(typeof text, 'string', `expected string, got ${typeof text}`);
  if (expected instanceof RegExp) {
    assert.match(text, expected);
  } else {
    assert.ok(text.includes(expected), `expected ${JSON.stringify(text)} to include ${expected}`);
  }
}

function assertAllow(adapter, result, event = null) {
  assert.equal(result.status, 0, `${adapter.name} allow exit code: ${result.stderr}`);
  if (adapter.kind === 'agy') {
    const parsed = parseSingleJsonObject(adapter, result.stdout);
    assert.deepEqual(parsed, event === 'PreToolUse' ? { decision: 'allow' } : {});
  } else {
    assert.equal(result.stdout.trim(), '', `${adapter.name} allow must not write stdout`);
    assert.equal(result.stderr.trim(), '', `${adapter.name} allow must not write stderr`);
  }
}

function assertDeny(adapter, result, expectedMessage = null) {
  if (adapter.kind === 'agy') {
    assert.equal(result.status, 0, 'Antigravity adapter must always exit 0');
    const parsed = parseSingleJsonObject(adapter, result.stdout);
    assert.deepEqual(Object.keys(parsed).sort(), ['decision', 'reason']);
    assert.equal(parsed.decision, 'deny');
    assert.equal(typeof parsed.reason, 'string');
    assert.ok(parsed.reason.length > 0);
    if (expectedMessage) assertContains(parsed.reason, expectedMessage);
  } else {
    assert.equal(result.status, 2, 'Claude Code deny must exit 2');
    assert.equal(result.stdout.trim(), '', 'Claude Code deny must not write stdout');
    assert.ok(result.stderr.trim().length > 0, 'Claude Code deny must write stderr');
    if (expectedMessage) assertContains(result.stderr, expectedMessage);
  }
}

function assertContinue(adapter, result, event, expectedMessage) {
  assert.equal(result.status, 0, `${adapter.name} continue exit code: ${result.stderr}`);
  const parsed = parseSingleJsonObject(adapter, result.stdout);
  if (adapter.kind === 'agy') {
    if (event === 'SessionStart') {
      assert.deepEqual(Object.keys(parsed), ['injectSteps']);
      assert.ok(Array.isArray(parsed.injectSteps) && parsed.injectSteps.length > 0);
      const step = parsed.injectSteps[0];
      assert.deepEqual(Object.keys(step), ['systemMessage']);
      const systemMessage =
        step.systemMessage && typeof step.systemMessage === 'object'
          ? step.systemMessage.systemMessage
          : step.systemMessage;
      assertContains(systemMessage, expectedMessage);
    } else {
      assert.deepEqual(Object.keys(parsed).sort(), ['decision', 'reason']);
      assert.equal(parsed.decision, 'continue');
      assertContains(parsed.reason, expectedMessage);
    }
  } else {
    assert.deepEqual(Object.keys(parsed), ['hookSpecificOutput']);
    const output = parsed.hookSpecificOutput;
    assert.deepEqual(Object.keys(output).sort(), ['additionalContext', 'hookEventName']);
    assert.equal(output.hookEventName, event);
    assertContains(output.additionalContext, expectedMessage);
  }
}

function makePayload(kind, event, config = {}) {
  const {
    toolName,
    toolArgs = {},
    filePath,
    content,
    command,
    cwd = plainWorkspace,
    flags = {},
  } = config;
  if (kind === 'agy') {
    const payload = {
      hookEventName: event,
      cwd,
      workspacePaths: [cwd],
      conversationId: 'test-conversation',
    };
    if (toolName) {
      payload.toolCall = { id: 'toolu_test', name: toolName, args: {} };
      if (filePath) payload.toolCall.args.TargetFile = filePath;
      if (content !== undefined) payload.toolCall.args.CodeContent = content;
      if (command !== undefined) payload.toolCall.args.CommandLine = command;
      Object.assign(payload.toolCall.args, toolArgs);
    }
    Object.assign(payload, flags);
    return payload;
  }

  const payload = {
    hook_event_name: event,
    cwd,
    session_id: 'test-session',
  };
  if (toolName) {
    payload.tool_name = toolName;
    payload.tool_input = {};
    if (filePath) payload.tool_input.file_path = filePath;
    if (content !== undefined) payload.tool_input.content = content;
    if (command !== undefined) payload.tool_input.command = command;
    Object.assign(payload.tool_input, toolArgs);
  }
  Object.assign(payload, flags);
  return payload;
}

function malformedInput(kind, event) {
  const eventKey = kind === 'agy' ? 'hookEventName' : 'hook_event_name';
  return `{"${eventKey}":"${event}", "broken": [1, 2`;
}

function runtimeSecret() {
  return ['s', 'k', '-', ...Array(24).fill('a')].join('');
}

function runtimeTokenKeyword() {
  return ['tok', 'en'].join('');
}

test('hook configs declare only universal events and minimal tool matchers', () => {
  const agyConfig = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks.json'), 'utf8'));
  const agyEvents = new Set();
  let agyPreMatcher = '';
  let agyPostMatcher = '';
  for (const [hookName, hookDef] of Object.entries(agyConfig)) {
    assert.ok(hookName.startsWith('exp-contract-'), `Antigravity hook name prefix: ${hookName}`);
    assert.ok(hookDef && typeof hookDef === 'object', `invalid Antigravity hook ${hookName}`);
    for (const [key, value] of Object.entries(hookDef)) {
      if (key === 'enabled') continue;
      assert.ok(EVENTS.includes(key), `non-whitelist Antigravity event: ${key}`);
      agyEvents.add(key);
      if (key === 'SessionStart' || key === 'Stop') {
        assert.ok(Array.isArray(value) && value[0] && typeof value[0].command === 'string');
      }
      if (key === 'PreToolUse') agyPreMatcher = value[0].matcher;
      if (key === 'PostToolUse') agyPostMatcher = value[0].matcher;
    }
  }
  assert.deepEqual([...agyEvents].sort(), [...EVENTS].sort());
  assert.equal(agyPreMatcher, 'write_file|edit_file|search_replace|apply_patch|run_command');
  assert.equal(agyPostMatcher, 'write_file|edit_file|search_replace|apply_patch|run_command');
  assert.ok(JSON.stringify(agyConfig).includes('hooks/adapters/agy.mjs'));

  const claudeConfig = JSON.parse(
    fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks', 'hooks.json'), 'utf8')
  );
  assert.deepEqual(Object.keys(claudeConfig), ['hooks']);
  assert.deepEqual(Object.keys(claudeConfig.hooks).sort(), [...EVENTS].sort());
  assert.equal(
    claudeConfig.hooks.PreToolUse[0].matcher,
    'write_file|edit_file|search_replace|apply_patch|run_command'
  );
  assert.equal(
    claudeConfig.hooks.PostToolUse[0].matcher,
    'write_file|edit_file|search_replace|apply_patch|run_command'
  );
  assert.ok(JSON.stringify(claudeConfig).includes('hooks/adapters/claude.mjs'));
  assert.ok(JSON.stringify(claudeConfig).includes('${CLAUDE_PLUGIN_ROOT}'));
});

test('core normalization rejects non-whitelist events and maps minimal tools', () => {
  for (const event of ['PreInvocation', 'PostInvocation', 'PreCompact', 'SubagentStop', 'Unknown']) {
    assert.equal(normalizeInput({ hookEventName: event }), null);
  }
  const normalized = normalizeInput({
    hook_event_name: 'PreToolUse',
    tool_name: 'Write',
    tool_input: { file_path: 'notes.txt' },
    cwd: plainWorkspace,
  });
  assert.deepEqual(normalized, {
    event: 'PreToolUse',
    tool_name: 'write_file',
    tool_args: { file_path: 'notes.txt' },
    file_path: 'notes.txt',
    workspace_root: plainWorkspace,
  });
  const searchReplace = normalizeInput({
    hook_event_name: 'PreToolUse',
    tool_name: 'search_replace',
    tool_input: { file_path: 'canonical/CANONICAL.json' },
    cwd: expWorkspace,
  });
  assert.equal(searchReplace.tool_name, 'search_replace');
  const applyPatch = normalizeInput({
    hookEventName: 'PreToolUse',
    toolCall: { name: 'apply_patch', args: { patch: '*** Update File: x.json' } },
    cwd: plainWorkspace,
  });
  assert.equal(applyPatch.tool_name, 'apply_patch');
  assert.equal(applyPatch.file_path, '');
  assert.equal(SECRET_PATTERNS.length, 7);
});

test('policy SessionStart probes EXP_NODE_ID and workspace context', () => {
  const base = {
    event: 'SessionStart',
    tool_name: '',
    tool_args: {},
    file_path: '',
    workspace_root: plainWorkspace,
  };
  assert.deepEqual(evaluatePolicy(base, { env: {} }), { action: 'allow' });
  const withNode = evaluatePolicy(base, { env: { EXP_NODE_ID: 'gpu03' } });
  assert.equal(withNode.action, 'continue');
  assertContains(withNode.message, 'gpu03');
  assertContains(withNode.message, 'exp-contract');
  const withMarker = evaluatePolicy(
    { ...base, workspace_root: expWorkspace },
    { env: {} }
  );
  assert.equal(withMarker.action, 'continue');
  assertContains(withMarker.message, 'marker=present');
  const invalid = evaluatePolicy(null, {});
  assert.equal(invalid.action, 'continue');
});

test('policy PreToolUse blocks secrets, protected paths and dangerous commands', () => {
  const secret = runtimeSecret();
  const keyword = runtimeTokenKeyword();

  const safeWrite = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'write_file',
    tool_args: { path: 'notes.txt', content: 'hello' },
    file_path: 'notes.txt',
    workspace_root: plainWorkspace,
  });
  assert.deepEqual(safeWrite, { action: 'allow' });

  const secretWrite = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'write_file',
    tool_args: { path: 'notes.txt', content: `${keyword} = "${secret}"` },
    file_path: 'notes.txt',
    workspace_root: plainWorkspace,
  });
  assert.equal(secretWrite.action, 'deny');
  assertContains(secretWrite.message, /secret/i);
  assert.ok(!secretWrite.message.includes(secret));

  const frozenPrereg = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'write_file',
    tool_args: { path: 'prereg/sft/v1/prereg.json', content: '{}' },
    file_path: 'prereg/sft/v1/prereg.json',
    workspace_root: expWorkspace,
  });
  assert.equal(frozenPrereg.action, 'deny');
  assertContains(frozenPrereg.message, 'prereg');

  const frozenDirect = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'edit_file',
    tool_args: { path: 'prereg/sft/v2/prereg.frozen.json', content: '{}' },
    file_path: 'prereg/sft/v2/prereg.frozen.json',
    workspace_root: plainWorkspace,
  });
  assert.equal(frozenDirect.action, 'deny');
  assertContains(frozenDirect.message, 'prereg.frozen.json');

  for (const target of [
    'canonical/CANONICAL.json',
    'canonical/snapshots/v1-submission.json',
  ]) {
    const blocked = evaluatePolicy({
      event: 'PreToolUse',
      tool_name: 'search_replace',
      tool_args: { path: target, new_string: '{}' },
      file_path: target,
      workspace_root: expWorkspace,
    });
    assert.equal(blocked.action, 'deny');
    assertContains(blocked.message, 'canonical promote');
  }

  const applyPatchBlocked = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'apply_patch',
    tool_args: {
      patch:
        '*** Begin Patch\n*** Update File: canonical/snapshots/v2-revision.json\n@@\n{}\n*** End Patch',
    },
    file_path: '',
    workspace_root: expWorkspace,
  });
  assert.equal(applyPatchBlocked.action, 'deny');
  assertContains(applyPatchBlocked.message, 'canonical promote');

  const swanlab = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'run_command',
    tool_args: { command: 'swanlab sync outputs/official/run/swanlab_offline' },
    file_path: '',
    workspace_root: expWorkspace,
  });
  assert.equal(swanlab.action, 'deny');
  assertContains(swanlab.message, 'swanlab sync');

  const approve = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'run_command',
    tool_args: { command: 'uv run python -m run_ctx sync approve syncplan-1 -x' },
    file_path: '',
    workspace_root: expWorkspace,
  });
  assert.equal(approve.action, 'deny');
  assertContains(approve.message, 'sync approve');

  const execute = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'run_command',
    tool_args: { command: 'uv run python -m run_ctx sync execute syncplan-1' },
    file_path: '',
    workspace_root: expWorkspace,
  });
  assert.deepEqual(execute, { action: 'allow' });

  const redirect = evaluatePolicy({
    event: 'PreToolUse',
    tool_name: 'run_command',
    tool_args: { command: 'echo {} > runs/index.jsonl' },
    file_path: '',
    workspace_root: expWorkspace,
  });
  assert.equal(redirect.action, 'deny');
  assertContains(redirect.message, /ledger|runs/);
});

test('policy PostToolUse validates contract JSON and reports drift', () => {
  const valid = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'write_file',
    tool_args: {},
    file_path: path.join(validPreregDir, 'prereg.json'),
    workspace_root: expWorkspace,
  });
  assert.deepEqual(valid, { action: 'allow' });

  const malformed = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'write_file',
    tool_args: {},
    file_path: path.join(malformedPreregDir, 'prereg.json'),
    workspace_root: expWorkspace,
  });
  assert.equal(malformed.action, 'continue');
  assertContains(malformed.message, 'prereg.json');

  const drift = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'write_file',
    tool_args: {},
    file_path: path.join(driftDir, 'prereg.frozen.json'),
    workspace_root: expWorkspace,
  });
  assert.equal(drift.action, 'continue');
  assertContains(drift.message, 'drift');

  const canonicalOk = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'write_file',
    tool_args: {},
    file_path: path.join(canonicalDir, 'CANONICAL.json'),
    workspace_root: expWorkspace,
  });
  assert.deepEqual(canonicalOk, { action: 'allow' });

  const brokenCanonical = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'write_file',
    tool_args: {},
    file_path: path.join(brokenCanonicalDir, 'CANONICAL.json'),
    workspace_root: expWorkspace,
  });
  assert.equal(brokenCanonical.action, 'continue');
  assertContains(brokenCanonical.message, 'snapshot_sha256');

  const schemaPath = path.join(plainWorkspace, 'env.schema.yaml');
  fs.writeFileSync(schemaPath, 'variables: []\n', 'utf8');
  const badSchema = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'write_file',
    tool_args: {},
    file_path: schemaPath,
    workspace_root: plainWorkspace,
  });
  assert.equal(badSchema.action, 'continue');
  assertContains(badSchema.message, 'schema_version');

  const indexDir = path.join(plainWorkspace, 'runs');
  fs.mkdirSync(indexDir, { recursive: true });
  const indexPath = path.join(indexDir, 'index.jsonl');
  fs.writeFileSync(indexPath, '{"event_type":"run_created"\n', 'utf8');
  const badIndex = evaluatePolicy({
    event: 'PostToolUse',
    tool_name: 'run_command',
    tool_args: {},
    file_path: indexPath,
    workspace_root: plainWorkspace,
  });
  assert.equal(badIndex.action, 'continue');
  assertContains(badIndex.message, 'index.jsonl');
});

test('policy Stop reports unfinished sync plans and active runs', () => {
  const clean = evaluatePolicy({
    event: 'Stop',
    tool_name: '',
    tool_args: {},
    file_path: '',
    workspace_root: plainWorkspace,
  });
  assert.deepEqual(clean, { action: 'allow' });

  const pending = evaluatePolicy({
    event: 'Stop',
    tool_name: '',
    tool_args: {},
    file_path: '',
    workspace_root: pendingWorkspace,
  });
  assert.equal(pending.action, 'continue');
  assertContains(pending.message, 'approval');

  const active = evaluatePolicy({
    event: 'Stop',
    tool_name: '',
    tool_args: {},
    file_path: '',
    workspace_root: activeRunWorkspace,
  });
  assert.equal(active.action, 'continue');
  assertContains(active.message, '20261215T093012Z-gpu03-sft-');

  const flagged = evaluatePolicy({
    event: 'Stop',
    tool_name: '',
    tool_args: { check_requested: true },
    file_path: '',
    workspace_root: plainWorkspace,
  });
  assert.equal(flagged.action, 'continue');
});

for (const adapter of ADAPTERS) {
  test(`${adapter.name} SessionStart allow path exits cleanly`, () => {
    const payload = makePayload(adapter.kind, 'SessionStart', { cwd: plainWorkspace });
    const result = runAdapter(adapter, payload, makeEnv());
    assertAllow(adapter, result);
  });

  test(`${adapter.name} SessionStart continue path injects experiment context`, () => {
    const payload = makePayload(adapter.kind, 'SessionStart', { cwd: expWorkspace });
    const result = runAdapter(adapter, payload, makeEnv({ EXP_NODE_ID: 'gpu03' }));
    assertContinue(adapter, result, 'SessionStart', /gpu03/);
  });

  test(`${adapter.name} PreToolUse allow path accepts safe writes and sync execute`, () => {
    const writePayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'notes.txt',
      content: 'plain note\n',
    });
    assertAllow(adapter, runAdapter(adapter, writePayload), 'PreToolUse');

    const executePayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'run_command' : 'Bash',
      command: 'uv run python -m run_ctx sync execute syncplan-20261215T100000Z-1a2b3c4d',
    });
    assertAllow(adapter, runAdapter(adapter, executePayload), 'PreToolUse');
  });

  test(`${adapter.name} PreToolUse deny path blocks plaintext secrets without leaking`, () => {
    const secret = runtimeSecret();
    const keyword = runtimeTokenKeyword();
    const payload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'notes.txt',
      content: `${keyword} = "${secret}"\n`,
    });
    const result = runAdapter(adapter, payload);
    assertDeny(adapter, result, /secret/i);
    assert.ok(!result.stdout.includes(secret), 'deny output must not leak the secret value');
    assert.ok(!result.stderr.includes(secret), 'deny stderr must not leak the secret value');
  });

  test(`${adapter.name} PreToolUse deny path blocks frozen prereg and canonical edits`, () => {
    const preregPayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'prereg/sft/v1/prereg.json',
      content: '{}',
      cwd: expWorkspace,
    });
    assertDeny(adapter, runAdapter(adapter, preregPayload), /prereg/);

    const canonicalPayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'edit_file' : 'Edit',
      filePath: 'canonical/CANONICAL.json',
      content: '{}',
      cwd: expWorkspace,
    });
    assertDeny(adapter, runAdapter(adapter, canonicalPayload), /canonical promote/);

    const snapshotPayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'search_replace' : 'search_replace',
      filePath: 'canonical/snapshots/v1-submission.json',
      content: '{}',
      cwd: expWorkspace,
    });
    assertDeny(adapter, runAdapter(adapter, snapshotPayload), /canonical promote/);
  });

  test(`${adapter.name} PreToolUse deny path blocks swanlab sync and sync approve`, () => {
    const swanlabPayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'run_command' : 'Bash',
      command: 'swanlab sync outputs/official/run/swanlab_offline',
    });
    assertDeny(adapter, runAdapter(adapter, swanlabPayload), /swanlab sync/);

    const approvePayload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'run_command' : 'Bash',
      command: 'run_ctx sync approve syncplan-20261215T100000Z-1a2b3c4d --approver x-dc',
    });
    assertDeny(adapter, runAdapter(adapter, approvePayload), /approve/);
  });

  test(`${adapter.name} PostToolUse allow and continue paths check contract JSON`, () => {
    const validPayload = makePayload(adapter.kind, 'PostToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: path.join(validPreregDir, 'prereg.json'),
      cwd: expWorkspace,
    });
    assertAllow(adapter, runAdapter(adapter, validPayload));

    const malformedPayload = makePayload(adapter.kind, 'PostToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: path.join(malformedPreregDir, 'prereg.json'),
      cwd: expWorkspace,
    });
    assertContinue(adapter, runAdapter(adapter, malformedPayload), 'PostToolUse', /prereg\.json/);
  });

  test(`${adapter.name} Stop allow and continue paths report unfinished state`, () => {
    const allowPayload = makePayload(adapter.kind, 'Stop', { cwd: plainWorkspace });
    assertAllow(adapter, runAdapter(adapter, allowPayload));

    const continuePayload = makePayload(adapter.kind, 'Stop', { cwd: pendingWorkspace });
    const result = runAdapter(adapter, continuePayload);
    assertContinue(adapter, result, 'Stop', /approval|unfinished/);
  });

  for (const event of EVENTS) {
    test(`${adapter.name} malformed JSON fails open on ${event}`, () => {
      const result = runAdapter(adapter, malformedInput(adapter.kind, event));
      assertContinue(adapter, result, event, /Hook diagnostic:/);
    });
  }

  test(`${adapter.name} ignores non-whitelist events`, () => {
    for (const event of ['PreInvocation', 'PostInvocation', 'PreCompact', 'SubagentStop']) {
      const payload = makePayload(adapter.kind, event);
      const result = runAdapter(adapter, payload);
      assert.equal(result.status, 0);
      if (adapter.kind === 'agy') {
        assert.deepEqual(parseSingleJsonObject(adapter, result.stdout), {});
      } else {
        assert.equal(result.stdout.trim(), '');
      }
    }
  });
}
