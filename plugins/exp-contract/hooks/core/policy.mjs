/**
 * Pure hook policy for the exp-contract plugin (R22-R25, R29-R30).
 *
 * Input is the normalized schema from normalize.mjs. Output is always one of:
 *   { action: 'allow' }
 *   { action: 'deny', message: string }
 *   { action: 'continue', message: string }
 *
 * Read-only guard rails: never writes files, never prints secret values.
 */

import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export const SECRET_PATTERNS = [
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\bgh[pousr]_[A-Za-z0-9]{20,}\b/,
  /\bgithub_pat_[A-Za-z0-9_]{20,}\b/,
  /\bsk-[A-Za-z0-9_-]{16,}\b/,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}\b/,
  /\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b/,
];

export const ASSIGNMENT_SECRET_PATTERN =
  /\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|auth[_-]?token|client[_-]?secret)\b\s*[:=]\s*(?:"([^"]{8,})"|'([^']{8,})'|([^\s"'#,;]{12,}))/gi;

const GUARDED_TOOLS = new Set([
  'write_file',
  'edit_file',
  'search_replace',
  'apply_patch',
  'run_command',
]);
const WRITE_EDIT_TOOLS = new Set([
  'write_file',
  'edit_file',
  'search_replace',
  'apply_patch',
]);

const PATH_ARG_KEYS = [
  'path',
  'file_path',
  'filePath',
  'FilePath',
  'TargetFile',
  'AbsolutePath',
  'target_file',
  'Path',
  'file',
  'target',
];

const INLINE_CONTENT_KEYS = [
  'content',
  'Content',
  'code_content',
  'CodeContent',
  'contents',
  'text',
  'new_string',
  'newString',
  'ReplacementContent',
  'patch',
  'Patch',
  'diff',
  'Diff',
  'input',
];

const COMMAND_ARG_KEYS = ['CommandLine', 'command', 'cmd', 'Command', 'command_line'];

const STOP_TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'stopped', 'voided']);

const ALLOW = Object.freeze({ action: 'allow' });

function allow() {
  return ALLOW;
}

function deny(message) {
  return { action: 'deny', message };
}

function cont(message) {
  return { action: 'continue', message };
}

function toPosixPath(value) {
  return String(value).replace(/\\/g, '/');
}

function normalizePosix(value) {
  const raw = toPosixPath(value);
  if (/^[A-Za-z]:\//.test(raw)) {
    const drive = raw.slice(0, 2);
    const rest = path.posix.normalize(raw.slice(2)).replace(/^\/+/, '');
    return `${drive}/${rest}`;
  }
  return path.posix.normalize(raw);
}

function baseName(filePath) {
  const parts = toPosixPath(filePath).split('/').filter(Boolean);
  return parts.length ? parts[parts.length - 1] : String(filePath);
}

function extractArgString(toolArgs, keys) {
  if (!toolArgs || typeof toolArgs !== 'object') return '';
  for (const key of keys) {
    const value = toolArgs[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

function collectStrings(value, out = [], depth = 0) {
  if (depth > 6 || out.length > 200) return out;
  if (typeof value === 'string') {
    out.push(value);
    return out;
  }
  if (Array.isArray(value)) {
    for (const item of value) collectStrings(item, out, depth + 1);
    return out;
  }
  if (value && typeof value === 'object') {
    for (const item of Object.values(value)) collectStrings(item, out, depth + 1);
  }
  return out;
}

function looksLikeSecretValue(value) {
  const trimmed = String(value).trim();
  if (trimmed.length < 8) return false;
  if (/^[$<{[]/.test(trimmed)) return false;
  if (/^(?:process\.env|import\.meta\.env|os\.environ|env\.)/i.test(trimmed)) return false;
  if (/^(?:your|example|placeholder|changeme|change_me|redacted|none|null|todo)/i.test(trimmed)) {
    return false;
  }
  if (/^[*xX._-]+$/.test(trimmed)) return false;
  if (/^[A-Z0-9_]*ENV[A-Z0-9_]*$/.test(trimmed)) return false;
  return true;
}

function containsSecret(values) {
  for (const value of values) {
    if (typeof value !== 'string' || !value) continue;
    for (const pattern of SECRET_PATTERNS) {
      pattern.lastIndex = 0;
      if (pattern.test(value)) return true;
    }
    ASSIGNMENT_SECRET_PATTERN.lastIndex = 0;
    let match;
    while ((match = ASSIGNMENT_SECRET_PATTERN.exec(value)) !== null) {
      const candidate = match[1] ?? match[2] ?? match[3] ?? '';
      if (looksLikeSecretValue(candidate)) return true;
    }
  }
  return false;
}

function resolveFilesystemPath(targetPath, workspaceRoot) {
  const raw = String(targetPath);
  if (/^[A-Za-z]:[\\/]/.test(raw) || raw.startsWith('/') || raw.startsWith('\\\\')) {
    return raw;
  }
  if (workspaceRoot) return path.resolve(workspaceRoot, raw);
  return path.resolve(raw);
}

function isCanonicalProtectedPath(candidate) {
  const segments = toPosixPath(candidate).toLowerCase().split('/').filter(Boolean);
  const base = segments[segments.length - 1] || '';
  if (base === 'canonical.json') return true;
  const snapshotsIndex = segments.indexOf('snapshots');
  if (snapshotsIndex >= 0 && snapshotsIndex < segments.length - 1 && base.endsWith('.json')) {
    return true;
  }
  if (segments.includes('canonical') && base === 'events.jsonl') return true;
  return false;
}

function isLedgerProtectedPath(candidate) {
  const segments = toPosixPath(candidate).toLowerCase().split('/').filter(Boolean);
  const base = segments[segments.length - 1] || '';
  if (!segments.includes('runs')) return false;
  if (base === 'index.jsonl') return true;
  return segments.includes('archive') && base.endsWith('.jsonl');
}

function checkProtectedWrite(targetPath, workspaceRoot) {
  if (typeof targetPath !== 'string' || !targetPath.trim()) return null;
  const normalized = normalizePosix(targetPath.trim());
  const base = baseName(normalized).toLowerCase();

  if (isCanonicalProtectedPath(normalized)) {
    return 'PreToolUse: blocked direct edit of CANONICAL.json or snapshots/*.json; use `run_ctx canonical promote` instead.';
  }
  if (isLedgerProtectedPath(normalized)) {
    return 'PreToolUse: blocked direct edit of runs ledger or archive files; use `run_ctx` controlled commands instead.';
  }
  if (base === 'prereg.frozen.json') {
    return 'PreToolUse: blocked direct write of prereg.frozen.json; use `run_ctx prereg freeze` instead.';
  }
  if (/^prereg.*\.json$/i.test(base)) {
    const absolute = resolveFilesystemPath(targetPath.trim(), workspaceRoot);
    const siblingFrozen = path.join(path.dirname(absolute), 'prereg.frozen.json');
    try {
      if (fs.existsSync(siblingFrozen)) {
        return 'PreToolUse: blocked write to prereg*.json after prereg.frozen.json exists; create a new version with `run_ctx prereg upgrade` and freeze via CLI.';
      }
    } catch {
      // Read-only probe failed; fall through to allow (fail-open).
    }
  }
  return null;
}

function extractPatchTargets(toolArgs) {
  const targets = [];
  const patchText = extractArgString(toolArgs, INLINE_CONTENT_KEYS);
  if (!patchText) return targets;
  const patterns = [
    /^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s*(.+?)\s*$/gm,
    /^\+\+\+\s+(?:b\/)?(.+?)\s*$/gm,
    /^diff\s+--git\s+a\/.+?\s+b\/(.+?)\s*$/gm,
  ];
  for (const pattern of patterns) {
    let match;
    while ((match = pattern.exec(patchText)) !== null) {
      const value = (match[1] || '').trim();
      if (value && value !== '/dev/null' && !targets.includes(value)) targets.push(value);
    }
  }
  return targets;
}

function isMutatingCommand(command) {
  return /(?:>>?|\bsed\s+-i\b|\btee\b|\bcp\b|\bmv\b|\brm\b|\bdel\b|\bRemove-Item\b|\bSet-Content\b|\bOut-File\b|\bCopy-Item\b|\bMove-Item\b)/i.test(
    command
  );
}

function extractCommandPathCandidates(command) {
  const candidates = [];
  const patterns = [
    /(?:^|\s)(?:cp|mv|rm|del|tee|sed\s+-i\S*|Copy-Item|Move-Item|Remove-Item|Set-Content|Out-File)\b[^;&|\n]*?((?:[A-Za-z0-9_.-]+[\\/])*[A-Za-z0-9_.-]+\.(?:json|jsonl|ya?ml))/gi,
    /(?:^|\s)\d?>>?\s*["']?([^\s"'|;&]+)/g,
  ];
  for (const pattern of patterns) {
    let match;
    while ((match = pattern.exec(command)) !== null) {
      const value = (match[1] || '').trim();
      if (value && !candidates.includes(value)) candidates.push(value);
    }
  }
  const tokenPattern = /(?:[A-Za-z0-9_.-]+[\\/])*[A-Za-z0-9_.-]+\.(?:json|jsonl|ya?ml)/g;
  let token;
  while ((token = tokenPattern.exec(command)) !== null) {
    const value = token[0];
    if (value && !candidates.includes(value)) candidates.push(value);
  }
  return candidates;
}

function sandboxEnv(options) {
  if (options && options.env && typeof options.env === 'object') return options.env;
  return process.env;
}

function readJsonFileSafe(filePath) {
  try {
    if (!fs.existsSync(filePath)) return { exists: false, value: null };
    const text = fs.readFileSync(filePath, 'utf8');
    return { exists: true, value: JSON.parse(text) };
  } catch {
    return { exists: true, value: undefined };
  }
}

function listPendingSyncPlans(workspaceRoot) {
  if (!workspaceRoot) return 0;
  try {
    const plansDir = path.join(workspaceRoot, 'sync', 'plans');
    if (!fs.existsSync(plansDir)) return 0;
    const approvalsDir = path.join(workspaceRoot, 'sync', 'approvals');
    let count = 0;
    for (const name of fs.readdirSync(plansDir)) {
      if (!/^syncplan-.*\.json$/.test(name)) continue;
      if (!fs.existsSync(path.join(approvalsDir, name))) count += 1;
    }
    return count;
  } catch {
    return 0;
  }
}

function listActiveRuns(workspaceRoot) {
  if (!workspaceRoot) return [];
  const indexPath = path.join(workspaceRoot, 'runs', 'index.jsonl');
  if (!fs.existsSync(indexPath)) return [];
  const latest = new Map();
  try {
    const text = fs.readFileSync(indexPath, 'utf8');
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) continue;
      let event;
      try {
        event = JSON.parse(line);
      } catch {
        continue;
      }
      if (!event || typeof event !== 'object') continue;
      const runId = typeof event.run_id === 'string' ? event.run_id : '';
      if (!runId) continue;
      const status =
        typeof event.status === 'string' && event.status
          ? event.status
          : latest.get(runId)?.status || '';
      latest.set(runId, {
        status,
        eventType: typeof event.event_type === 'string' ? event.event_type : '',
        ts: typeof event.ts_utc === 'string' ? event.ts_utc : '',
      });
    }
  } catch {
    return [];
  }
  const active = [];
  for (const [runId, state] of latest) {
    if (state.status === 'created' || state.status === 'running') {
      if (!STOP_TERMINAL_STATUSES.has(state.status)) active.push(runId);
    }
  }
  return active.sort();
}

function evaluateSessionStart(input, options) {
  const workspaceRoot = typeof input.workspace_root === 'string' ? input.workspace_root : '';
  const env = sandboxEnv(options);
  const rawNodeValue =
    options && Object.prototype.hasOwnProperty.call(options, 'nodeId')
      ? options.nodeId
      : env && env.EXP_NODE_ID;
  let nodeId = typeof rawNodeValue === 'string' ? rawNodeValue.trim().toLowerCase() : '';
  if (nodeId && containsSecret([nodeId])) nodeId = '<redacted>';

  let hasMarker = false;
  let hasPrereg = false;
  let canonicalVersion = null;
  let pendingPlans = 0;
  let hasCanonical = false;

  if (workspaceRoot) {
    try {
      hasMarker = fs.existsSync(path.join(workspaceRoot, '.exp-contract.yaml'));
      hasPrereg = fs.existsSync(path.join(workspaceRoot, 'prereg'));
      hasCanonical = fs.existsSync(path.join(workspaceRoot, 'canonical'));
      const pointer = readJsonFileSafe(path.join(workspaceRoot, 'canonical', 'CANONICAL.json'));
      if (pointer.exists && pointer.value && typeof pointer.value === 'object') {
        const version = pointer.value.current_version;
        if (typeof version === 'string' && version) canonicalVersion = version;
      }
      pendingPlans = listPendingSyncPlans(workspaceRoot);
    } catch {
      // Read-only probe failures stay silent (fail-open).
    }
  }

  if (!hasMarker && !hasPrereg && !hasCanonical && pendingPlans === 0 && !nodeId) {
    return allow();
  }

  const parts = [];
  parts.push(nodeId ? `node_id=${nodeId} (EXP_NODE_ID)` : 'node_id=unset (EXP_NODE_ID)');
  parts.push(`marker=${hasMarker ? 'present' : 'absent'}`);
  parts.push(`prereg=${hasPrereg ? 'present' : 'absent'}`);
  if (canonicalVersion) parts.push(`canonical=${canonicalVersion}`);
  else parts.push(`canonical=${hasCanonical ? 'present' : 'absent'}`);
  parts.push(`pending_sync_plans=${pendingPlans}`);
  return cont(`SessionStart: exp-contract workspace context (${parts.join(', ')}).`);
}

function evaluatePreToolUse(input, options) {
  const toolName = typeof input.tool_name === 'string' ? input.tool_name : '';
  if (!GUARDED_TOOLS.has(toolName)) return allow();

  const toolArgs = input.tool_args && typeof input.tool_args === 'object' ? input.tool_args : {};
  const workspaceRoot = typeof input.workspace_root === 'string' ? input.workspace_root : '';
  const textValues = collectStrings(toolArgs);
  if (typeof input.file_path === 'string' && input.file_path) textValues.push(input.file_path);

  if (containsSecret(textValues)) {
    return deny('PreToolUse: blocked plaintext secret or token in tool arguments.');
  }

  if (WRITE_EDIT_TOOLS.has(toolName)) {
    const targetPath = input.file_path || extractArgString(toolArgs, PATH_ARG_KEYS);
    const targets = targetPath ? [targetPath] : [];
    if (toolName === 'apply_patch') {
      for (const extra of extractPatchTargets(toolArgs)) {
        if (!targets.includes(extra)) targets.push(extra);
      }
    }
    for (const target of targets) {
      const blocked = checkProtectedWrite(target, workspaceRoot);
      if (blocked) return deny(blocked);
    }
    return allow();
  }

  if (toolName === 'run_command') {
    const command = extractArgString(toolArgs, COMMAND_ARG_KEYS);
    if (!command) return allow();

    if (/\bswanlab\b[\s\S]*?\bsync\b/i.test(command)) {
      return deny(
        'PreToolUse: blocked bare `swanlab sync`; use `run_ctx sync prepare`, manual human `sync approve`, then `run_ctx sync execute`.'
      );
    }
    if (/\b(?:run[_-]?ctx|exp[-_]contract)\b[\s\S]*?\bsync\s+approve\b/i.test(command)) {
      return deny(
        'PreToolUse: blocked `run_ctx sync approve`; approval must be executed manually by the user in a local terminal.'
      );
    }

    if (isMutatingCommand(command)) {
      for (const candidate of extractCommandPathCandidates(command)) {
        const blocked = checkProtectedWrite(candidate, workspaceRoot);
        if (blocked) return deny(blocked);
      }
    }
    return allow();
  }

  return allow();
}

function sortKeysDeep(value) {
  if (Array.isArray(value)) return value.map(sortKeysDeep);
  if (value && typeof value === 'object') {
    const sorted = {};
    for (const key of Object.keys(value).sort()) {
      sorted[key] = sortKeysDeep(value[key]);
    }
    return sorted;
  }
  return value;
}

function canonicalJsonHash(value) {
  const text = JSON.stringify(sortKeysDeep(value));
  return crypto.createHash('sha256').update(text, 'utf8').digest('hex');
}

function fileSha256(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex');
}

function resolvePostTarget(filePath, toolArgs, workspaceRoot) {
  const target = filePath || extractArgString(toolArgs, PATH_ARG_KEYS);
  if (!target) return { target: '', absPath: '', base: '' };
  const absPath = resolveFilesystemPath(target, workspaceRoot);
  return { target, absPath, base: baseName(target).toLowerCase() };
}

function readPostContent(absPath, toolArgs) {
  try {
    if (absPath && fs.existsSync(absPath) && fs.statSync(absPath).isFile()) {
      return fs.readFileSync(absPath, 'utf8');
    }
  } catch {
    // Fall back to inline content.
  }
  return extractArgString(toolArgs, INLINE_CONTENT_KEYS);
}

function isContractPostTarget(target, base) {
  if (!target) return false;
  const normalized = toPosixPath(target).toLowerCase();
  if (/^prereg.*\.json$/.test(base)) return true;
  if (base === 'canonical.json') return true;
  if (base === 'events.jsonl' && normalized.includes('canonical')) return true;
  if (normalized.includes('canonical/snapshots/') && base.endsWith('.json')) return true;
  if (normalized.includes('runs/index.jsonl') || base === 'index.jsonl') return true;
  if (base === 'env.schema.yaml' || base === 'env.schema.yml') return true;
  if (normalized.includes('sync/plans/') && base.endsWith('.json')) return true;
  return false;
}

function evaluatePostToolUse(input) {
  const toolName = typeof input.tool_name === 'string' ? input.tool_name : '';
  if (toolName && !GUARDED_TOOLS.has(toolName)) return allow();
  const toolArgs = input.tool_args && typeof input.tool_args === 'object' ? input.tool_args : {};
  const workspaceRoot = typeof input.workspace_root === 'string' ? input.workspace_root : '';
  const { target, absPath, base } = resolvePostTarget(input.file_path, toolArgs, workspaceRoot);
  if (!target || !isContractPostTarget(target, base)) return allow();

  const content = readPostContent(absPath, toolArgs);
  if (typeof content !== 'string' || !content.trim()) {
    return cont(`PostToolUse: unable to read contract file ${base || 'file'}; structural check skipped.`);
  }

  if (base === 'env.schema.yaml' || base === 'env.schema.yml') {
    if (!/schema_version\s*:\s*1\b/.test(content)) {
      return cont(`PostToolUse: ${base} missing schema_version: 1.`);
    }
    return allow();
  }

  if (base === 'index.jsonl') {
    for (let i = 0; i < content.split(/\r?\n/).length; i += 1) {
      const line = content.split(/\r?\n/)[i].trim();
      if (!line) continue;
      try {
        const parsed = JSON.parse(line);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          return cont(`PostToolUse: ${base} has non-object JSON line ${i + 1}.`);
        }
      } catch {
        return cont(`PostToolUse: ${base} has invalid JSON line ${i + 1}.`);
      }
    }
    return allow();
  }

  let parsed;
  try {
    parsed = JSON.parse(content);
  } catch {
    return cont(`PostToolUse: ${base} is not valid JSON.`);
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return cont(`PostToolUse: ${base} top-level JSON must be an object.`);
  }

  if (base === 'prereg.frozen.json') {
    const sibling = path.join(path.dirname(absPath), 'prereg.json');
    const prereg = readJsonFileSafe(sibling);
    if (!prereg.exists) {
      return cont('PostToolUse: prereg.frozen.json has no sibling prereg.json to compare.');
    }
    if (prereg.value === undefined || !prereg.value || typeof prereg.value !== 'object') {
      return cont('PostToolUse: sibling prereg.json is not valid JSON.');
    }
    const expected = typeof parsed.prereg_sha256 === 'string' ? parsed.prereg_sha256.toLowerCase() : '';
    if (!expected || canonicalJsonHash(prereg.value) !== expected) {
      return cont('PostToolUse: prereg.frozen.json hash drift against sibling prereg.json.');
    }
    return allow();
  }

  if (base === 'canonical.json') {
    const snapshotPath = parsed.snapshot_path;
    const declared = typeof parsed.snapshot_sha256 === 'string' ? parsed.snapshot_sha256.toLowerCase() : '';
    if (typeof snapshotPath === 'string' && snapshotPath.trim()) {
      const canonicalRoot = path.dirname(absPath);
      const resolved = path.resolve(canonicalRoot, snapshotPath);
      try {
        if (!fs.existsSync(resolved)) {
          return cont('PostToolUse: CANONICAL.json points to a missing snapshot file.');
        }
        if (!declared || fileSha256(resolved) !== declared) {
          return cont('PostToolUse: CANONICAL.json snapshot_sha256 does not match snapshot file.');
        }
      } catch {
        return cont('PostToolUse: unable to verify CANONICAL.json snapshot hash.');
      }
    }
    return allow();
  }

  if (/^syncplan-.*\.json$/.test(base)) {
    if (typeof parsed.plan_sha256 === 'string') {
      const payload = { ...parsed };
      delete payload.plan_sha256;
      if (canonicalJsonHash(payload) !== parsed.plan_sha256.toLowerCase()) {
        return cont(`PostToolUse: ${base} plan_sha256 does not match plan contents.`);
      }
    }
  }

  return allow();
}

function isFlagTrue(value) {
  if (value === true) return true;
  if (typeof value === 'number') return value > 0;
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase();
    return normalized !== '' && normalized !== 'false' && normalized !== '0' && normalized !== 'no';
  }
  if (Array.isArray(value)) return value.length > 0;
  return false;
}

function evaluateStop(input, options) {
  const workspaceRoot = typeof input.workspace_root === 'string' ? input.workspace_root : '';
  const toolArgs = input.tool_args && typeof input.tool_args === 'object' ? input.tool_args : {};
  const incomplete =
    toolArgs.incomplete ??
    toolArgs.incomplete_artifact ??
    toolArgs.incompleteArtifact ??
    toolArgs.incompleteArtifacts ??
    toolArgs.incomplete_artifacts;
  const checkRequested =
    toolArgs.check_requested ??
    toolArgs.checkRequested ??
    toolArgs.requires_check ??
    toolArgs.requiresCheck ??
    toolArgs.check;

  const issues = [];
  if (isFlagTrue(incomplete)) issues.push('incomplete experiment artifact flagged');
  if (isFlagTrue(checkRequested) || (options && options.checkRequested === true)) {
    issues.push('validation requested before stopping');
  }

  if (workspaceRoot) {
    const pendingPlans = listPendingSyncPlans(workspaceRoot);
    if (pendingPlans > 0) {
      issues.push(`${pendingPlans} sync plan(s) awaiting manual approval`);
    }
    const activeRuns = listActiveRuns(workspaceRoot);
    if (activeRuns.length > 0) {
      issues.push(`unfinished run(s): ${activeRuns.slice(0, 3).join(', ')}`);
    }
  }

  if (issues.length > 0) {
    return cont(
      `Stop: exp-contract has unfinished items (${issues.join('; ')}); complete run_ctx verify/approval or fixes before stopping.`
    );
  }
  return allow();
}

/**
 * Evaluate the unified policy for one normalized hook input.
 *
 * @param {{ event: string, tool_name?: string, tool_args?: object, file_path?: string, workspace_root?: string }} input
 * @param {{ env?: object, nodeId?: string, checkRequested?: boolean }} [options]
 * @returns {{ action: 'allow' | 'deny' | 'continue', message?: string }}
 */
export function evaluatePolicy(input, options = {}) {
  try {
    if (!input || typeof input !== 'object' || Array.isArray(input)) {
      return cont('exp-contract hook policy: invalid normalized input; failing open.');
    }
    switch (input.event) {
      case 'SessionStart':
        return evaluateSessionStart(input, options);
      case 'PreToolUse':
        return evaluatePreToolUse(input, options);
      case 'PostToolUse':
        return evaluatePostToolUse(input, options);
      case 'Stop':
        return evaluateStop(input, options);
      default:
        return allow();
    }
  } catch {
    return cont('exp-contract hook policy: evaluation error; failing open.');
  }
}

export default evaluatePolicy;
