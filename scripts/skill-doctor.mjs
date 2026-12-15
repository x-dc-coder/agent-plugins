#!/usr/bin/env node
/**
 * skill-doctor.mjs
 * 极速、只读、零资费的 Lean v2 插件技能有效性探测引擎。
 * 纯原生 Node.js (ESM)，零外部 npm 依赖。
 *
 * 枚举 `plugins/<plugin>/skills/<skill>/SKILL.md`，排除图表辅助目录与退役技能。
 */

import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const SKILLS_ROOT = path.resolve(SCRIPT_DIR, '..');
const PLUGINS_ROOT = path.join(SKILLS_ROOT, 'plugins');
const REGISTRATION_ROOTS = [SKILLS_ROOT];
const IGNORED_DIRS = new Set(['_shared', '__pycache__', 'node_modules', '.git']);
const HELPER_DIRS = new Set([
  'diagram-er', 'diagram-module', 'diagram-sequence', 'diagram-usecase',
  'diagram-ers', 'diagram-draft', 'diagram-flow'
]);
const RETIRED_SKILLS = new Set([
  'thesis-writing', 'thesis-ref-check', 'md-to-thesis-latex', 'paper-metrics',
  'paper-reader', 'design-ui', 'design-diagram', 'design-dataviz', 'programming',
  'debugging', 'git-master', 'remove-ai-slops', 'test-guardian', 'codegraph-explore',
  'orca-orchestration', 'unified-search', 'kimi-webbridge', 'vision-workflow',
  'drawio-xml', 'unified-gateway', 'agent-balances', 'db-skill', 'word-extractor',
  'wsl-windows-bridge', 'proxy-ops', 'cloudreve-storage', 'dc-skill-creator'
]);

// Lean v2 活跃技能启发式映射
const HEURISTIC_MAP = {
  'diagram': {
    bins: ['node'],
    soft_bins: ['mmdc', 'graph-easy']
  },
  'agent-infra': {
    bins: ['uv']
  },
  'task-hub': {
    bins: ['python3', 'git']
  },
  'dsh-plugin-troubleshooting': {
    bins: ['dsh']
  },
  'dsh-ui-optimization': {
    bins: ['dsh', 'node']
  }
};

let _pathCache = null;
function getPathDirs() {
  if (!_pathCache) {
    _pathCache = (process.env.PATH || '')
      .split(path.delimiter)
      .filter(Boolean)
      .filter(p => fs.existsSync(p));
  }
  return _pathCache;
}

/** 静态检查命令是否存在且可执行 */
function checkBin(binName) {
  for (const dir of getPathDirs()) {
    const fullPath = path.join(dir, binName);
    try {
      fs.accessSync(fullPath, fs.constants.X_OK);
      return { ok: true, path: fullPath };
    } catch {
      // continue
    }
  }
  return { ok: false, path: null };
}

/** 纯 TCP 握手探针（150ms 强制超时熔断） */
function probePort(host, port, timeoutMs = 150) {
  return new Promise((resolve) => {
    const socket = new net.Socket();
    let settled = false;
    const cleanup = (ok, err = null) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve({ ok, err });
    };
    socket.setTimeout(timeoutMs);
    socket.once('connect', () => cleanup(true));
    socket.once('timeout', () => cleanup(false, 'TIMEOUT'));
    socket.once('error', (err) => cleanup(false, err.code || err.message));
    try {
      socket.connect(port, host);
    } catch (e) {
      cleanup(false, e.message);
    }
  });
}

/** 简单解析 SKILL.md Frontmatter */
function parseFrontmatter(content) {
  const match = content.match(/^---\r?\n([\s\S]*?)\r?\n---/);
  if (!match) return { raw: null, metadata: {} };
  const raw = match[1];
  const metadata = {};
  const requiresBinsMatch = raw.match(/requires-bins:\s*["']?([^"'\r\n]*)/);
  if (requiresBinsMatch) {
    metadata.bins = requiresBinsMatch[1]
      .split(',')
      .map(s => s.trim())
      .filter(Boolean);
  }
  return { raw, metadata };
}

/** 发现 plugins/<plugin>/skills/<skill> 下的活跃技能 */
function discoverPluginSkills() {
  const registrations = new Map();
  const issues = [];
  if (!fs.existsSync(PLUGINS_ROOT)) {
    return { registrations, issues };
  }
  let pluginEntries;
  try {
    pluginEntries = fs.readdirSync(PLUGINS_ROOT, { withFileTypes: true });
  } catch (err) {
    issues.push({ root: PLUGINS_ROOT, issue: 'unreadable-plugins-root', detail: err.message });
    return { registrations, issues };
  }
  for (const pluginEntry of pluginEntries) {
    if (!pluginEntry.isDirectory()) continue;
    const skillsDir = path.join(PLUGINS_ROOT, pluginEntry.name, 'skills');
    if (!fs.existsSync(skillsDir)) continue;
    let entries;
    try {
      entries = fs.readdirSync(skillsDir, { withFileTypes: true });
    } catch (err) {
      issues.push({ root: skillsDir, issue: 'unreadable-skills-root', detail: err.message });
      continue;
    }
    for (const entry of entries) {
      if (!entry.isDirectory() && !entry.isSymbolicLink()) continue;
      if (IGNORED_DIRS.has(entry.name) || HELPER_DIRS.has(entry.name) || RETIRED_SKILLS.has(entry.name)) continue;
      const skillPath = path.join(skillsDir, entry.name);
      let realPath;
      try {
        realPath = fs.realpathSync(skillPath);
      } catch {
        issues.push({ root: skillsDir, skill: entry.name, path: skillPath, issue: 'broken-registration' });
        continue;
      }
      let realStat;
      try { realStat = fs.statSync(realPath); } catch { continue; }
      if (!realStat.isDirectory()) continue;
      const skillMdPath = path.join(realPath, 'SKILL.md');
      if (!fs.existsSync(skillMdPath)) continue;
      if (RETIRED_SKILLS.has(entry.name)) continue;
      const key = realPath;
      const current = registrations.get(key);
      if (current) {
        current.sources.push({ root: skillsDir, name: entry.name, path: skillPath });
      } else {
        registrations.set(key, {
          name: entry.name,
          skillPath: realPath,
          realPath,
          sources: [{ root: skillsDir, name: entry.name, path: skillPath }],
          plugin: pluginEntry.name
        });
      }
    }
  }
  return { registrations, issues };
}

/** 检测单个技能 */
async function inspectSkill(registration) {
  const { name: skillDirName, skillPath, realPath, sources } = registration;
  const skillMdPath = path.join(skillPath, 'SKILL.md');

  const content = fs.readFileSync(skillMdPath, 'utf8');
  const { metadata } = parseFrontmatter(content);
  const heuristic = HEURISTIC_MAP[skillDirName] || {};

  const requiredBins = Array.from(new Set([...(metadata.bins || []), ...(heuristic.bins || [])]));
  const softBins = heuristic.soft_bins || [];
  const requiredDaemons = heuristic.daemons || [];
  const envVars = heuristic.env || [];
  const requiredVenvs = heuristic.venvs || [];

  const checks = [];
  let isDegraded = false;
  let isUnavailable = false;

  for (const bin of requiredBins) {
    const res = checkBin(bin);
    if (!res.ok) {
      isUnavailable = true;
      checks.push({ type: 'bin', name: bin, status: 'missing', critical: true });
    } else {
      checks.push({ type: 'bin', name: bin, status: 'ok', path: res.path });
    }
  }

  for (const bin of softBins) {
    const res = checkBin(bin);
    if (!res.ok) {
      isDegraded = true;
      checks.push({ type: 'soft_bin', name: bin, status: 'missing', critical: false });
    } else {
      checks.push({ type: 'soft_bin', name: bin, status: 'ok', path: res.path });
    }
  }

  for (const d of requiredDaemons) {
    const probe = await probePort(d.host, d.port);
    if (!probe.ok) {
      isUnavailable = true;
      checks.push({ type: 'daemon', name: `${d.name} (${d.host}:${d.port})`, status: 'down', err: probe.err });
    } else {
      checks.push({ type: 'daemon', name: `${d.name} (${d.host}:${d.port})`, status: 'ok' });
    }
  }

  for (const relVenv of requiredVenvs) {
    const venvBin = path.join(skillPath, relVenv, 'bin', 'python');
    if (fs.existsSync(venvBin)) {
      checks.push({ type: 'venv', name: relVenv, status: 'ok' });
    } else {
      isDegraded = true;
      checks.push({ type: 'venv', name: relVenv, status: 'missing', critical: false });
    }
  }

  for (const ev of envVars) {
    const val = process.env[ev];
    if (val && val.length > 5 && !val.includes('YOUR_')) {
      checks.push({ type: 'env', name: ev, status: 'configured' });
    } else {
      checks.push({ type: 'env', name: ev, status: 'unconfigured' });
    }
  }

  let status = 'READY';
  if (isUnavailable) {
    status = 'UNAVAILABLE';
  } else if (isDegraded) {
    status = 'DEGRADED';
  }

  return {
    skill: skillDirName,
    status,
    path: realPath,
    sources,
    plugin: registration.plugin,
    fallback: heuristic.fallback || null,
    checks
  };
}

/** 主流程 */
async function main() {
  const args = process.argv.slice(2);
  const jsonMode = args.includes('--json');
  const targetFilter = args.find(a => !a.startsWith('--'));

  const t0 = performance.now();
  const { registrations, issues: registrationIssues } = discoverPluginSkills();

  const results = [];
  for (const registration of [...registrations.values()].sort((a, b) => a.name.localeCompare(b.name))) {
    if (targetFilter && registration.name !== targetFilter) continue;
    results.push(await inspectSkill(registration));
  }

  const elapsedMs = (performance.now() - t0).toFixed(1);

  if (jsonMode) {
    console.log(JSON.stringify({
      scannedAt: new Date().toISOString(),
      elapsedMs: Number(elapsedMs),
      total: results.length,
      ready: results.filter(r => r.status === 'READY').length,
      degraded: results.filter(r => r.status === 'DEGRADED').length,
      unavailable: results.filter(r => r.status === 'UNAVAILABLE').length,
      registrationIssueCount: registrationIssues.length,
      registrationIssues,
      roots: REGISTRATION_ROOTS.filter(root => fs.existsSync(root)),
      skills: results
    }, null, 2));
    return;
  }

  console.log(`\nSKILL Doctor — Lean v2 插件技能有效性体检 (耗时: ${elapsedMs}ms)`);
  console.log('========================================================');
  for (const item of results) {
    const failItems = item.checks
      .filter(c => c.status === 'missing' || c.status === 'down' || c.status === 'broken')
      .map(c => `${c.name}: ${c.status}`);
    const failMsg = failItems.length > 0 ? ` [${failItems.join(', ')}]` : '';
    const fallbackMsg = item.fallback && item.status !== 'READY' ? ` -> 建议回退: ${item.fallback}` : '';
    console.log(`${item.skill.padEnd(28)} [${item.status.padEnd(11)}]${failMsg}${fallbackMsg}`);
  }
  if (registrationIssues.length) {
    console.log('--------------------------------------------------------');
    for (const issue of registrationIssues) {
      console.log(`注册问题: ${issue.skill || issue.root} [${issue.issue}] ${issue.path || issue.detail || ''}`);
    }
  }
  console.log('========================================================');
  console.log(`统计: 唯一技能 ${results.length} | 就绪 ${results.filter(r => r.status === 'READY').length} | 降级 ${results.filter(r => r.status === 'DEGRADED').length} | 不可用 ${results.filter(r => r.status === 'UNAVAILABLE').length} | 注册问题 ${registrationIssues.length}\n`);
}

main().catch(err => {
  console.error('Skill-doctor 执行异常:', err);
  process.exit(1);
});
