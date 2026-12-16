#!/usr/bin/env node
/**
 * Node built-in tests for diagram-drawing cross-platform hooks (R31).
 *
 * Spawns both thin adapters across all four universal events and the four
 * behavior paths: allow, deny, continue context injection, and malformed JSON
 * fail-open diagnostics.
 */

import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { UNIVERSAL_EVENTS, normalizeInput } from '../hooks/core/normalize.mjs';
import { evaluatePolicy } from '../hooks/core/policy.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, '..');
const AGY_ADAPTER = path.join(PLUGIN_ROOT, 'hooks', 'adapters', 'agy.mjs');
const CLAUDE_ADAPTER = path.join(PLUGIN_ROOT, 'hooks', 'adapters', 'claude.mjs');

const EVENTS = [...UNIVERSAL_EVENTS];
const ADAPTERS = [
  { name: 'agy', kind: 'agy', file: AGY_ADAPTER },
  { name: 'claude', kind: 'claude', file: CLAUDE_ADAPTER },
];

const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'diagram-hooks-'));
const workspace = path.join(tempRoot, 'workspace');
const fixturesDir = path.join(tempRoot, 'fixtures');
const fakeBinsDir = path.join(tempRoot, 'fake-bins');
const emptyBinsDir = path.join(tempRoot, 'empty-bins');
fs.mkdirSync(workspace, { recursive: true });
fs.mkdirSync(fixturesDir, { recursive: true });
fs.mkdirSync(fakeBinsDir, { recursive: true });
fs.mkdirSync(emptyBinsDir, { recursive: true });

const fixtures = {
  validMmd: path.join(fixturesDir, 'valid.mmd'),
  brokenMmd: path.join(fixturesDir, 'broken.mmd'),
  validPuml: path.join(fixturesDir, 'valid.puml'),
  brokenPuml: path.join(fixturesDir, 'broken.puml'),
  validD2: path.join(fixturesDir, 'valid.d2'),
  brokenD2: path.join(fixturesDir, 'broken.d2'),
};
fs.writeFileSync(fixtures.validMmd, 'flowchart TD\n  A[Start] --> B[End]\n', 'utf8');
fs.writeFileSync(fixtures.brokenMmd, 'this is not a mermaid diagram\nfoo bar\n', 'utf8');
fs.writeFileSync(fixtures.validPuml, '@startuml\nAlice -> Bob: hello\n@enduml\n', 'utf8');
fs.writeFileSync(fixtures.brokenPuml, '@startuml\nAlice -> Bob: hello\n', 'utf8');
fs.writeFileSync(fixtures.validD2, 'direction: right\nalice -> bob: hello\n', 'utf8');
fs.writeFileSync(fixtures.brokenD2, 'group: {\n  alice -> bob\n', 'utf8');

for (const command of ['uv', 'mmdc', 'graph-easy']) {
  if (process.platform === 'win32') {
    fs.writeFileSync(
      path.join(fakeBinsDir, `${command}.cmd`),
      `@echo off\r\necho ${command} 0.0.0\r\nexit /b 0\r\n`,
      'utf8'
    );
  } else {
    const target = path.join(fakeBinsDir, command);
    fs.writeFileSync(target, `#!/bin/sh\necho ${command} 0.0.0\nexit 0\n`, 'utf8');
    fs.chmodSync(target, 0o755);
  }
}

after(() => {
  fs.rmSync(tempRoot, { recursive: true, force: true });
});

function makeMinimalEnv(binDir) {
  const env = { PATH: binDir };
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
  return env;
}

function runAdapter(adapter, input, env = null) {
  const result = spawnSync(process.execPath, [adapter.file], {
    input: typeof input === 'string' ? input : JSON.stringify(input),
    encoding: 'utf8',
    env: env ?? process.env,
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
  const { toolName, toolArgs = {}, filePath, content, cwd = workspace, flags = {} } = config;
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
  return ['s', 'k', '-', 't', 'e', 's', 't', '1', '2', '3', '4', '5', '6', '7', '8', '9', '0', 'a', 'b', 'c', 'd', 'e', 'f'].join('');
}

function runtimePersonalPath() {
  return ['', 'ho' + 'me', 'someone', 'notes.txt'].join('/');
}

function runtimeWslPath() {
  return ['', '', 'wsl.' + 'localhost', 'Ubuntu', 'notes.txt'].join('/');
}

test('hook configs declare only universal events and minimal tool matchers', () => {
  const agyConfig = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks.json'), 'utf8'));
  const agyEvents = new Set();
  let agyPreMatcher = '';
  let agyPostMatcher = '';
  for (const [hookName, hookDef] of Object.entries(agyConfig)) {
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
  assert.equal(agyPreMatcher, 'write_file|edit_file|run_command');
  assert.equal(agyPostMatcher, 'write_file|edit_file|run_command');
  assert.ok(JSON.stringify(agyConfig).includes('hooks/adapters/agy.mjs'));

  const claudeConfig = JSON.parse(
    fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks', 'hooks.json'), 'utf8')
  );
  assert.deepEqual(Object.keys(claudeConfig), ['hooks']);
  assert.deepEqual(Object.keys(claudeConfig.hooks).sort(), [...EVENTS].sort());
  assert.equal(claudeConfig.hooks.PreToolUse[0].matcher, 'write_file|edit_file|run_command');
  assert.equal(claudeConfig.hooks.PostToolUse[0].matcher, 'write_file|edit_file|run_command');
  assert.ok(JSON.stringify(claudeConfig).includes('hooks/adapters/claude.mjs'));
});

test('core normalization rejects non-whitelist events', () => {
  for (const event of ['PreInvocation', 'PostInvocation', 'PreCompact', 'SubagentStop', 'Unknown']) {
    assert.equal(normalizeInput({ hookEventName: event }), null);
  }
  const normalized = normalizeInput({
    hook_event_name: 'PreToolUse',
    tool_name: 'Write',
    tool_input: { file_path: 'skills-output/drawing/example.mmd' },
    cwd: workspace,
  });
  assert.deepEqual(normalized, {
    event: 'PreToolUse',
    tool_name: 'write_file',
    tool_args: { file_path: 'skills-output/drawing/example.mmd' },
    file_path: 'skills-output/drawing/example.mmd',
    workspace_root: workspace,
  });
});

test('policy SessionStart supports checkEnv override', () => {
  const base = { event: 'SessionStart', tool_name: '', tool_args: {}, file_path: '', workspace_root: workspace };
  assert.deepEqual(evaluatePolicy(base, { checkEnv: () => ({ ok: true }) }), { action: 'allow' });
  const missing = evaluatePolicy(base, { checkEnv: () => ({ ok: false, missing: ['mmdc'] }) });
  assert.equal(missing.action, 'continue');
  assert.match(missing.message, /mmdc/);
});

test('policy PreToolUse blocks run_command diagram output outside safe root', () => {
  const input = {
    event: 'PreToolUse',
    tool_name: 'run_command',
    tool_args: { CommandLine: 'mmdc -i in.mmd -o diagrams/out.png' },
    file_path: '',
    workspace_root: workspace,
  };
  assert.equal(evaluatePolicy(input).action, 'deny');
  const safeInput = {
    event: 'PreToolUse',
    tool_name: 'run_command',
    tool_args: { CommandLine: 'mmdc -i in.mmd -o skills-output/drawing/20261215/diagram-sequence/out.png' },
    file_path: '',
    workspace_root: workspace,
  };
  assert.deepEqual(evaluatePolicy(safeInput), { action: 'allow' });
});

for (const adapter of ADAPTERS) {
  test(`${adapter.name} SessionStart allow path exits cleanly`, () => {
    const payload = makePayload(adapter.kind, 'SessionStart');
    const result = runAdapter(adapter, payload, makeMinimalEnv(fakeBinsDir));
    assertAllow(adapter, result);
  });

  test(`${adapter.name} SessionStart continue path injects missing CLI context`, () => {
    const payload = makePayload(adapter.kind, 'SessionStart');
    const result = runAdapter(adapter, payload, makeMinimalEnv(emptyBinsDir));
    assertContinue(adapter, result, 'SessionStart', /mmdc/);
  });

  test(`${adapter.name} PreToolUse allow path accepts safe diagram output`, () => {
    const payload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'skills-output/drawing/20261215/diagram-sequence/example.mmd',
      content: 'flowchart TD\n  A --> B\n',
    });
    const result = runAdapter(adapter, payload);
    assertAllow(adapter, result, 'PreToolUse');
  });

  test(`${adapter.name} PreToolUse deny path blocks diagram output outside safe root`, () => {
    const payload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'diagrams/example.mmd',
      content: 'flowchart TD\n  A --> B\n',
    });
    const result = runAdapter(adapter, payload);
    assertDeny(adapter, result, 'skills-output/drawing');
  });

  test(`${adapter.name} PreToolUse deny path blocks plaintext secrets`, () => {
    const secretValue = runtimeSecret();
    const tokenKeyword = ['tok', 'en'].join('');
    const payload = makePayload(adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'skills-output/drawing/example.mmd',
      content: `${tokenKeyword} = "${secretValue}"\nflowchart TD\n  A --> B\n`,
    });
    const result = runAdapter(adapter, payload);
    assertDeny(adapter, result, 'secret');
    assert.ok(!result.stdout.includes(secretValue), 'deny output must not leak the secret value');
    assert.ok(!result.stderr.includes(secretValue), 'deny stderr must not leak the secret value');
  });

  test(`${adapter.name} PreToolUse deny path blocks personal and WSL paths`, () => {
    for (const p of [runtimePersonalPath(), runtimeWslPath()]) {
      const payload = makePayload(adapter.kind, 'PreToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
        filePath: 'skills-output/drawing/example.mmd',
        content: `notes from ${p}\nflowchart TD\n  A --> B\n`,
      });
      const result = runAdapter(adapter, payload);
      assertDeny(adapter, result, 'path');
    }
  });

  test(`${adapter.name} PostToolUse allow path accepts valid diagram files`, () => {
    for (const filePath of [fixtures.validMmd, fixtures.validPuml, fixtures.validD2]) {
      const payload = makePayload(adapter.kind, 'PostToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
        filePath,
      });
      const result = runAdapter(adapter, payload);
      assertAllow(adapter, result);
    }
  });

  test(`${adapter.name} PostToolUse continue path reports malformed diagram files`, () => {
    for (const filePath of [fixtures.brokenMmd, fixtures.brokenPuml, fixtures.brokenD2]) {
      const payload = makePayload(adapter.kind, 'PostToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
        filePath,
      });
      const result = runAdapter(adapter, payload);
      assertContinue(adapter, result, 'PostToolUse', path.basename(filePath));
    }
  });

  test(`${adapter.name} Stop allow path exits cleanly without flags`, () => {
    const payload = makePayload(adapter.kind, 'Stop');
    const result = runAdapter(adapter, payload);
    assertAllow(adapter, result);
  });

  test(`${adapter.name} Stop continue path reports incomplete diagram check`, () => {
    const flags = adapter.kind === 'agy' ? { checkRequested: true } : { check_requested: true };
    const payload = makePayload(adapter.kind, 'Stop', { flags });
    const result = runAdapter(adapter, payload);
    assertContinue(adapter, result, 'Stop', /diagram/i);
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
