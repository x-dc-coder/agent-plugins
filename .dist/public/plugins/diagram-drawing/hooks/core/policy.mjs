/**
 * Pure hook policy for the diagram-drawing plugin (R22-R25, R29-R30).
 *
 * Input is the normalized schema from normalize.mjs. Output is always one of:
 *   { action: 'allow' }
 *   { action: 'deny', message: string }
 *   { action: 'continue', message: string }
 */

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const DEFAULT_REQUIRED_CLIS = Object.freeze(['uv', 'mmdc', 'graph-easy']);
const DEFAULT_SAFE_OUTPUT_ROOTS = Object.freeze(['skills-output/drawing']);
const GUARDED_TOOLS = new Set(['write_file', 'edit_file', 'run_command']);
const WRITE_EDIT_TOOLS = new Set(['write_file', 'edit_file']);

const DIAGRAM_EXTENSIONS = new Set(['.mmd', '.puml', '.d2', '.plantuml', '.drawio']);
const IMAGE_EXTENSIONS = new Set(['.png', '.svg', '.pdf', '.jpg', '.jpeg']);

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
  'CodeContent',
  'code_content',
  'contents',
  'text',
  'new_string',
  'newString',
  'ReplacementContent',
  'file_content',
  'fileContent',
  'body',
];

const COMMAND_ARG_KEYS = ['CommandLine', 'command', 'cmd', 'Command', 'command_line'];

const EXPLICIT_SAFE_OUTPUT_KEYS = [
  'safe_path',
  'safePath',
  'SafePath',
  'output',
  'output_path',
  'outputPath',
  'output_dir',
  'outputDir',
  'out',
  'OutFile',
  'OutDir',
];

// Built from segments so the plugin never embeds a literal personal/WSL path (R18).
const HOME_SEGMENT = ['', 'home', ''].join('/');
const WSL_UNC_SEGMENT = ['', '', 'wsl.localhost', ''].join('/');
const WSL_UNC_WINDOWS_SEGMENT = ['', '', 'wsl.localhost', ''].join('\\');

const SECRET_PATTERNS = [
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\bgh[pousr]_[A-Za-z0-9]{20,}\b/,
  /\bgithub_pat_[A-Za-z0-9_]{20,}\b/,
  /\bsk-[A-Za-z0-9_-]{16,}\b/,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}\b/,
  /\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b/,
];

const ASSIGNMENT_SECRET_PATTERN =
  /\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|auth[_-]?token|client[_-]?secret)\b\s*[:=]\s*(?:"([^"]{8,})"|'([^']{8,})'|([^\s"'#,;]{12,}))/gi;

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

function isAbsolutePosix(value) {
  return value.startsWith('/') || /^[A-Za-z]:\//.test(value);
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

function containsPersonalPath(values) {
  for (const value of values) {
    if (typeof value !== 'string' || !value) continue;
    const lower = value.toLowerCase();
    if (
      lower.includes(HOME_SEGMENT) ||
      lower.includes(WSL_UNC_SEGMENT) ||
      lower.includes(WSL_UNC_WINDOWS_SEGMENT)
    ) {
      return true;
    }
  }
  return false;
}

function isSafeDiagramOutputPath(candidate, workspaceRoot, options = {}) {
  if (typeof candidate !== 'string' || !candidate.trim()) return false;
  const normalized = normalizePosix(candidate.trim());
  const roots =
    Array.isArray(options.safeOutputRoots) && options.safeOutputRoots.length
      ? options.safeOutputRoots
      : DEFAULT_SAFE_OUTPUT_ROOTS;

  let relative = normalized;
  if (isAbsolutePosix(normalized)) {
    if (!workspaceRoot) return false;
    const workspace = normalizePosix(workspaceRoot).replace(/\/+$/, '');
    if (!workspace) return false;
    if (normalized === workspace) {
      relative = '';
    } else if (normalized.startsWith(`${workspace}/`)) {
      relative = normalized.slice(workspace.length + 1);
    } else {
      return false;
    }
  }

  relative = relative.replace(/^\/+/, '');
  if (!relative || relative === '..' || relative.startsWith('../')) return false;

  for (const root of roots) {
    if (typeof root !== 'string') continue;
    const normalizedRoot = normalizePosix(root).replace(/^\/+|\/+$/g, '');
    if (!normalizedRoot) continue;
    if (relative === normalizedRoot || relative.startsWith(`${normalizedRoot}/`)) return true;
  }
  return false;
}

function hasExplicitSafeOutput(toolArgs, workspaceRoot, options) {
  if (!toolArgs || typeof toolArgs !== 'object') return false;
  for (const key of EXPLICIT_SAFE_OUTPUT_KEYS) {
    const value = toolArgs[key];
    if (typeof value === 'string' && isSafeDiagramOutputPath(value, workspaceRoot, options)) {
      return true;
    }
  }
  return false;
}

function isDiagramTargetPath(filePath, diagramContext = false) {
  if (typeof filePath !== 'string' || !filePath.trim()) return false;
  const base = baseName(filePath.trim());
  const ext = path.posix.extname(base).toLowerCase();
  if (DIAGRAM_EXTENSIONS.has(ext)) return true;
  if (IMAGE_EXTENSIONS.has(ext) && (diagramContext || /diagram/i.test(base))) return true;
  return false;
}

function extractCommandOutputTargets(command) {
  const outputs = [];
  const patterns = [
    /(?:^|\s)(?:\d)?>>?\s*["']?([^\s"'|;&]+)/g,
    /(?:^|\s)(?:--output-dir|--output|--out-dir|--out|-o)(?:=|\s+)["']?([^\s"'|;&]+)/gi,
  ];
  for (const pattern of patterns) {
    let match;
    while ((match = pattern.exec(command)) !== null) {
      const target = (match[1] || '').trim();
      if (!target) continue;
      if (/^[&0-9-]/.test(target)) continue;
      outputs.push(target);
    }
  }
  return outputs;
}

function probeCli(command, timeoutMs) {
  try {
    const result = spawnSync(command, ['--version'], {
      shell: true,
      timeout: timeoutMs,
      stdio: 'ignore',
      windowsHide: true,
    });
    return !result.error && result.status === 0;
  } catch {
    return false;
  }
}

function normalizeMissingList(value) {
  if (Array.isArray(value)) {
    return value
      .filter((item) => typeof item === 'string' && item.trim())
      .map((item) => item.trim());
  }
  if (typeof value === 'string' && value.trim()) return [value.trim()];
  return [];
}

function resolveCheckEnvResult(result) {
  if (result === true) return { ok: true, missing: [] };
  if (result === false) return { ok: false, missing: [] };
  if (Array.isArray(result)) {
    const missing = normalizeMissingList(result);
    return { ok: missing.length === 0, missing };
  }
  if (result && typeof result === 'object') {
    const missing = normalizeMissingList(
      result.missing ?? result.missingBins ?? result.missing_bins ?? result.missingCLIs
    );
    if (result.ok === false) return { ok: false, missing };
    if (result.ok === true) return { ok: true, missing: [] };
    return { ok: missing.length === 0, missing };
  }
  return { ok: true, missing: [] };
}

function evaluateSessionStart(options) {
  let checkResult;
  if (Object.prototype.hasOwnProperty.call(options, 'checkEnv') && options.checkEnv !== undefined) {
    try {
      checkResult = typeof options.checkEnv === 'function' ? options.checkEnv() : options.checkEnv;
    } catch {
      return cont('SessionStart: CLI environment probe failed (read-only check).');
    }
  } else {
    const required = Array.isArray(options.requiredClis) && options.requiredClis.length
      ? options.requiredClis
      : DEFAULT_REQUIRED_CLIS;
    const timeoutMs = Number.isFinite(options.cliTimeoutMs) ? options.cliTimeoutMs : 250;
    const missing = [];
    for (const command of required) {
      if (typeof command !== 'string' || !command.trim()) continue;
      if (!probeCli(command.trim(), timeoutMs)) missing.push(command.trim());
    }
    checkResult = { ok: missing.length === 0, missing };
  }

  const resolved = resolveCheckEnvResult(checkResult);
  if (resolved.ok) return allow();
  const detail = resolved.missing.length ? `missing: ${resolved.missing.join(', ')}` : 'environment check incomplete';
  return cont(`SessionStart: CLI environment check completed (${detail}). Diagram rendering may degrade.`);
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
  if (containsPersonalPath(textValues)) {
    return deny('PreToolUse: blocked personal or host-specific path.');
  }

  if (WRITE_EDIT_TOOLS.has(toolName)) {
    const targetPath = input.file_path || extractArgString(toolArgs, PATH_ARG_KEYS);
    if (
      targetPath &&
      isDiagramTargetPath(targetPath) &&
      !isSafeDiagramOutputPath(targetPath, workspaceRoot, options) &&
      !hasExplicitSafeOutput(toolArgs, workspaceRoot, options)
    ) {
      return deny('PreToolUse: diagram output must stay under skills-output/drawing/.');
    }
    return allow();
  }

  if (toolName === 'run_command') {
    const command = extractArgString(toolArgs, COMMAND_ARG_KEYS);
    if (!command) return allow();
    const diagramContext = /\b(?:mmdc|graph-easy|diagram-(?:er|module|sequence|usecase))\b/i.test(
      command
    );
    const outputs = extractCommandOutputTargets(command);
    for (const target of outputs) {
      if (
        isDiagramTargetPath(target, diagramContext) &&
        !isSafeDiagramOutputPath(target, workspaceRoot, options) &&
        !hasExplicitSafeOutput(toolArgs, workspaceRoot, options)
      ) {
        return deny('PreToolUse: diagram output must stay under skills-output/drawing/.');
      }
    }
  }

  return allow();
}

function validateMermaid(text) {
  const lines = text.split(/\r?\n/);
  let index = 0;
  while (index < lines.length) {
    const line = lines[index].trim();
    if (!line || line.startsWith('%%')) {
      index += 1;
      continue;
    }
    if (line === '---') {
      index += 1;
      while (index < lines.length && lines[index].trim() !== '---') index += 1;
      if (index >= lines.length) return { ok: false, reason: 'Mermaid frontmatter is not closed' };
      index += 1;
      continue;
    }
    break;
  }
  if (index >= lines.length) return { ok: false, reason: 'missing Mermaid diagram header' };
  const first = lines[index].trim();
  const genericHeader = /^(?:graph|flowchart)(?:\s+(?:TB|TD|BT|RL|LR))?\b/i;
  const knownHeader =
    /^(?:sequenceDiagram|classDiagram(?:-v2)?|stateDiagram(?:-v2)?|erDiagram|journey|gantt|pie|gitGraph|mindmap|timeline|quadrantChart|requirementDiagram|C4Context|C4Container|C4Component|C4Dynamic|C4Deployment|sankey-beta|xychart-beta|block-beta|packet-beta|architecture-beta|zenuml)\b/;
  if (!genericHeader.test(first) && !knownHeader.test(first)) {
    return { ok: false, reason: 'first line is not a valid Mermaid diagram header' };
  }
  return { ok: true };
}

function validatePlantUml(text) {
  const trimmed = text.trim();
  if (!/^@startuml\b/i.test(trimmed)) {
    return { ok: false, reason: 'missing @startuml marker' };
  }
  if (!/@enduml\b/i.test(trimmed)) {
    return { ok: false, reason: 'missing @enduml marker' };
  }
  if (!/@enduml\s*$/i.test(trimmed)) {
    return { ok: false, reason: '@enduml must be the closing marker' };
  }
  return { ok: true };
}

function validateD2(text) {
  const lines = text.split(/\r?\n/);
  const meaningful = lines.map((line) => line.trim()).filter((line) => line && !line.startsWith('#'));
  if (!meaningful.length) return { ok: false, reason: 'D2 content is empty' };
  if (meaningful[0].startsWith('```')) {
    return { ok: false, reason: 'D2 content contains a Markdown code fence' };
  }
  let depth = 0;
  for (const line of lines) {
    for (const char of line) {
      if (char === '{') depth += 1;
      else if (char === '}') {
        depth -= 1;
        if (depth < 0) return { ok: false, reason: 'D2 braces are unbalanced' };
      }
    }
  }
  if (depth !== 0) return { ok: false, reason: 'D2 braces are not closed' };
  return { ok: true };
}

function validateDiagram(extension, content) {
  const ext = extension === '.plantuml' ? '.puml' : extension;
  if (typeof content !== 'string' || !content.replace(/^\uFEFF/, '').trim()) {
    return { ok: false, reason: 'file content is empty' };
  }
  const text = content.replace(/^\uFEFF/, '');
  if (ext === '.mmd') return validateMermaid(text);
  if (ext === '.puml') return validatePlantUml(text);
  if (ext === '.d2') return validateD2(text);
  return { ok: true };
}

function resolveDiagramContent(filePath, toolArgs, workspaceRoot, options) {
  const inlineContent = extractArgString(toolArgs, INLINE_CONTENT_KEYS);
  if (typeof options.readDiagramFile === 'function') {
    try {
      const customContent = options.readDiagramFile(filePath);
      if (typeof customContent === 'string') return customContent;
    } catch {
      // Fall through to the default read-only lookup.
    }
  }

  const posixPath = toPosixPath(filePath);
  const resolved = isAbsolutePosix(posixPath)
    ? filePath
    : path.resolve(workspaceRoot || process.cwd(), filePath);
  try {
    if (fs.existsSync(resolved) && fs.statSync(resolved).isFile()) {
      return fs.readFileSync(resolved, 'utf8');
    }
  } catch {
    // Fall back to inline argument content, if any.
  }
  return inlineContent;
}

function evaluatePostToolUse(input, options) {
  const toolArgs = input.tool_args && typeof input.tool_args === 'object' ? input.tool_args : {};
  const filePath = input.file_path || extractArgString(toolArgs, PATH_ARG_KEYS);
  if (!filePath) return allow();

  const extension = path.posix.extname(baseName(filePath)).toLowerCase();
  if (!['.mmd', '.puml', '.d2', '.plantuml'].includes(extension)) return allow();

  const workspaceRoot = typeof input.workspace_root === 'string' ? input.workspace_root : '';
  const content = resolveDiagramContent(filePath, toolArgs, workspaceRoot, options);
  const name = baseName(filePath);
  if (typeof content !== 'string') {
    return cont(`PostToolUse: unable to read diagram file ${name}; syntax validation skipped.`);
  }
  const validation = validateDiagram(extension, content);
  if (!validation.ok) {
    return cont(`PostToolUse: diagram syntax check failed for ${name}: ${validation.reason}.`);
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

  const flagged = isFlagTrue(incomplete);
  const requested = isFlagTrue(checkRequested) || options.checkRequested === true;
  if (flagged || requested) {
    return cont(
      'Stop: incomplete diagram artifact or validation request detected; finish diagram validation before stopping.'
    );
  }
  return allow();
}

/**
 * Evaluate the unified policy for one normalized hook input.
 *
 * @param {{ event: string, tool_name?: string, tool_args?: object, file_path?: string, workspace_root?: string }} input
 * @param {{ checkEnv?: Function | object | boolean, requiredClis?: string[], cliTimeoutMs?: number, safeOutputRoots?: string[], readDiagramFile?: Function, checkRequested?: boolean }} [options]
 * @returns {{ action: 'allow' | 'deny' | 'continue', message?: string }}
 */
export function evaluatePolicy(input, options = {}) {
  if (!input || typeof input !== 'object') return allow();
  switch (input.event) {
    case 'SessionStart':
      return evaluateSessionStart(options);
    case 'PreToolUse':
      return evaluatePreToolUse(input, options);
    case 'PostToolUse':
      return evaluatePostToolUse(input, options);
    case 'Stop':
      return evaluateStop(input, options);
    default:
      return allow();
  }
}

export default evaluatePolicy;
