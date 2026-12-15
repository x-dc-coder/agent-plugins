#!/usr/bin/env node
/**
 * Antigravity thin adapter for diagram-drawing hooks (R25/R26/R28).
 *
 * Always exits with code 0 and writes exactly one camelCase protojson object
 * to stdout. Policy-level deny decisions are never overwritten by fallbacks.
 */

import fs from 'node:fs';
import process from 'node:process';

import { detectEventHint, normalizeInput } from '../core/normalize.mjs';
import { evaluatePolicy } from '../core/policy.mjs';

const DIAGNOSTIC_PREFIX = 'Hook diagnostic: ';
let emittedDeny = false;

function emit(payload) {
  process.stdout.write(`${JSON.stringify(payload)}\n`);
}

function emitDiagnostic(detail, event) {
  const message = `${DIAGNOSTIC_PREFIX}${detail}`;
  if (event === 'SessionStart') {
    emit({ injectSteps: [{ systemMessage: { systemMessage: message } }] });
  } else {
    emit({ decision: 'continue', reason: message });
  }
}

function emitDecision(decision, event) {
  if (!decision || typeof decision !== 'object' || typeof decision.action !== 'string') {
    emitDiagnostic('invalid core decision.', event);
    return;
  }
  const message = typeof decision.message === 'string' ? decision.message : '';
  if (decision.action === 'deny') {
    emittedDeny = true;
    emit({ decision: 'deny', reason: message || 'Blocked by diagram-drawing hook policy.' });
    return;
  }
  if (decision.action === 'continue') {
    const reason = message || 'Diagram hook requests continuation.';
    if (event === 'SessionStart') {
      emit({ injectSteps: [{ systemMessage: { systemMessage: reason } }] });
    } else {
      emit({ decision: 'continue', reason });
    }
    return;
  }
  if (decision.action === 'allow') {
    emit(event === 'PreToolUse' ? { decision: 'allow' } : {});
    return;
  }
  emitDiagnostic('unexpected core decision action.', event);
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
    // Non-whitelist events are ignored and mapped to the allow envelope.
    emit({});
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
  if (!emittedDeny) {
    try {
      emitDiagnostic('unexpected hook adapter error.', null);
    } catch {
      // Nothing else can be reported on stdout; keep exit code 0 (R26).
    }
  }
} finally {
  process.exitCode = 0;
}
