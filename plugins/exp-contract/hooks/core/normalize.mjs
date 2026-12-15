/**
 * Normalize Antigravity and Claude Code hook stdin payloads into the unified
 * Core schema: { event, tool_name, tool_args, file_path, workspace_root }.
 *
 * Only the four cross-platform lifecycle events are accepted (R22/R23).
 */

export const UNIVERSAL_EVENTS = Object.freeze([
  'SessionStart',
  'PreToolUse',
  'PostToolUse',
  'Stop',
]);

const EVENT_SET = new Set(UNIVERSAL_EVENTS);

const TOOL_ALIASES = new Map([
  ['write_file', 'write_file'],
  ['write', 'write_file'],
  ['Write', 'write_file'],
  ['file.write', 'write_file'],
  ['apply_patch', 'apply_patch'],
  ['ApplyPatch', 'apply_patch'],
  ['edit_file', 'edit_file'],
  ['edit', 'edit_file'],
  ['Edit', 'edit_file'],
  ['MultiEdit', 'edit_file'],
  ['replace_file_content', 'edit_file'],
  ['search_replace', 'search_replace'],
  ['SearchReplace', 'search_replace'],
  ['run_command', 'run_command'],
  ['bash', 'run_command'],
  ['Bash', 'run_command'],
  ['shell', 'run_command'],
  ['execute', 'run_command'],
]);

const PATH_KEYS = [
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

const STOP_FLAG_KEYS = [
  'incomplete',
  'incomplete_artifact',
  'incompleteArtifact',
  'incompleteArtifacts',
  'incomplete_artifacts',
  'check_requested',
  'checkRequested',
  'requires_check',
  'requiresCheck',
  'check',
];

function asPlainObject(value) {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return { ...value };
  }
  if (typeof value === 'string' && value.trim()) {
    return { input: value };
  }
  return {};
}

function firstNonEmptyString(...values) {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) {
      return value.trim();
    }
  }
  return '';
}

function firstStringFromArray(value) {
  if (!Array.isArray(value)) return '';
  for (const item of value) {
    if (typeof item === 'string' && item.trim()) return item.trim();
  }
  return '';
}

export function extractFilePath(toolArgs) {
  if (!toolArgs || typeof toolArgs !== 'object') return '';
  for (const key of PATH_KEYS) {
    const value = toolArgs[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

function detectEvent(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const event = raw.hookEventName ?? raw.hook_event_name ?? raw.event;
  return typeof event === 'string' && EVENT_SET.has(event) ? event : null;
}

/**
 * Best-effort event extraction from malformed JSON text, used only to pick the
 * fail-open diagnostic envelope shape (R25).
 */
export function detectEventHint(text) {
  if (typeof text !== 'string') return null;
  const pattern = /"(?:hookEventName|hook_event_name|event)"\s*:\s*"([^"]+)"/g;
  let match;
  while ((match = pattern.exec(text)) !== null) {
    if (EVENT_SET.has(match[1])) return match[1];
  }
  return null;
}

/**
 * @param {unknown} raw Parsed stdin JSON from either host.
 * @returns {null | { event: string, tool_name: string, tool_args: object, file_path: string, workspace_root: string }}
 * Returns null for non-whitelist events or non-object payloads so callers ignore them.
 */
export function normalizeInput(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const event = detectEvent(raw);
  if (!event) return null;

  const toolCall =
    raw.toolCall && typeof raw.toolCall === 'object' && !Array.isArray(raw.toolCall)
      ? raw.toolCall
      : null;

  const rawToolName = firstNonEmptyString(
    toolCall && toolCall.name,
    raw.tool_name,
    raw.toolName,
    raw.tool && raw.tool.name
  );
  const toolName = rawToolName ? TOOL_ALIASES.get(rawToolName) ?? rawToolName : '';

  const toolArgs = asPlainObject(
    toolCall && toolCall.args !== undefined
      ? toolCall.args
      : raw.tool_input ?? raw.toolInput ?? raw.tool_args ?? raw.toolArgs ?? raw.args
  );

  if (event === 'Stop') {
    for (const key of STOP_FLAG_KEYS) {
      if (!Object.prototype.hasOwnProperty.call(toolArgs, key) && raw[key] !== undefined) {
        toolArgs[key] = raw[key];
      }
    }
  }

  const filePath = firstNonEmptyString(
    raw.file_path,
    raw.filePath,
    extractFilePath(toolArgs)
  );

  const workspaceRoot = firstNonEmptyString(
    raw.workspace_root,
    raw.workspaceRoot,
    raw.cwd,
    raw.project_dir,
    raw.projectDir,
    firstStringFromArray(raw.workspacePaths),
    firstStringFromArray(raw.workspace_paths)
  );

  return {
    event,
    tool_name: toolName,
    tool_args: toolArgs,
    file_path: filePath,
    workspace_root: workspaceRoot,
  };
}

export default normalizeInput;
