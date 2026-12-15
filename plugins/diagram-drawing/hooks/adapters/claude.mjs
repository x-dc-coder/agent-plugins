#!/usr/bin/env node
/**
 * Claude Code thin adapter for diagram-drawing hooks (R25/R27/R28).
 *
 * allow    -> exit 0, no stdout
 * deny     -> exit 2, reason on stderr
 * continue -> exit 0, hookSpecificOutput JSON on stdout
 *
 * Fail-open diagnostics always exit 0 and never overwrite a policy deny.
 */

import fs from 'node:fs';
import process from 'node:process';

import { detectEventHint, normalizeInput } from '../core/normalize.mjs';
import { evaluatePolicy } from '../core/policy.mjs';

const DIAGNOSTIC_PREFIX = 'Hook diagnostic: ';
let denied = false;

function emitContext(eventName, message) {
  const payload = {
    hookSpecificOutput: {
      hookEventName: eventName,
      additionalContext: message,
    },
  };
  process.stdout.write(`${JSON.stringify(payload)}\n`);
}

function emitDiagnostic(detail, eventName) {
  const safeEvent = typeof eventName === 'string' && eventName ? eventName : 'SessionStart';
  emitContext(safeEvent, `${DIAGNOSTIC_PREFIX}${detail}`);
}

function emitDecision(decision, eventName) {
  if (!decision || typeof decision !== 'object' || typeof decision.action !== 'string') {
    emitDiagnostic('invalid core decision.', eventName);
    return;
  }
  const message = typeof decision.message === 'string' ? decision.message : '';
  if (decision.action === 'deny') {
    denied = true;
    process.stderr.write(`${message || 'Blocked by diagram-drawing hook policy.'}\n`);
    process.exitCode = 2;
    return;
  }
  if (decision.action === 'continue') {
    emitContext(eventName, message || 'Diagram hook requests continuation.');
    return;
  }
  if (decision.action === 'allow') return;
  emitDiagnostic('unexpected core decision action.', eventName);
}

function readStdin() {
  try {
    return fs.readFileSync(0, 'utf8');
  } catch {
    return '';
  }
}

function main() {
  const rawText = readStdin();
  let raw;
  try {
    raw = JSON.parse(rawText);
  } catch {
    emitDiagnostic('invalid JSON input.', detectEventHint(rawText));
    return;
  }

  let normalized;
  try {
    normalized = normalizeInput(raw);
  } catch {
    emitDiagnostic('input normalization failed.', detectEventHint(rawText));
    return;
  }
  if (!normalized) {
    // Non-whitelist events are ignored without blocking the host flow.
    return;
  }

  let decision;
  try {
    decision = evaluatePolicy(normalized);
  } catch {
    emitDiagnostic('core policy evaluation failed.', normalized.event);
    return;
  }
  emitDecision(decision, normalized.event);
}

try {
  main();
} catch {
  if (!denied) {
    try {
      emitDiagnostic('unexpected hook adapter error.', null);
    } catch {
      // Ignore secondary failures; keep fail-open exit code 0.
    }
  }
} finally {
  if (!denied) process.exitCode = 0;
}
