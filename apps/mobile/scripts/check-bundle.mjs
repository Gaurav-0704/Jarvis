#!/usr/bin/env node
/**
 * Fail if an exported web bundle contains secrets, environment values or
 * local paths (#33, owner condition on same-origin hosting).
 *
 *   node scripts/check-bundle.mjs dist [--same-origin]
 *
 * The bundle is public: anything in it is readable by anyone who can load
 * the page. Only `EXPO_PUBLIC_API_URL` may be inlined, and with
 * --same-origin its value must be 'same-origin' (no hosts baked in).
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { extname, join, relative } from 'node:path';

const [dir, ...flags] = process.argv.slice(2);
if (!dir) {
  console.error('usage: check-bundle.mjs <dist-dir> [--same-origin]');
  process.exit(2);
}
const sameOrigin = flags.includes('--same-origin');

const RULES = [
  [/JARVIS_[A-Z0-9_]{3,}/, 'server environment variable name'],
  [/EXPO_PUBLIC_(?!API_URL\b)[A-Z0-9_]+/, 'unexpected EXPO_PUBLIC_ variable'],
  [/jvs_[A-Za-z0-9_-]{20,}/, 'session token'],
  [/-----BEGIN [A-Z ]*PRIVATE KEY-----/, 'private key'],
  [/\bk\d+:[A-Za-z0-9_-]{40,}/, 'encryption keyring value'],
  [/[A-Za-z]:\\\\?Users\\\\?[A-Za-z]/, 'local Windows path'],
  [/\/home\/[a-z][a-z0-9_-]*\//, 'local home path'],
  [/postgres(ql)?(\+psycopg)?:\/\/[^\s"'`]+@/, 'database URL with credentials'],
];
if (sameOrigin) {
  RULES.push([/https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?/, 'localhost URL in a same-origin build']);
}

const TEXT = new Set(['.js', '.html', '.json', '.css', '.webmanifest', '.txt', '.map', '']);
const problems = [];
let files = 0;

function walk(path) {
  for (const name of readdirSync(path)) {
    const full = join(path, name);
    if (statSync(full).isDirectory()) {
      walk(full);
      continue;
    }
    files += 1;
    const rel = relative(dir, full);
    if (extname(name) === '.map') problems.push(`${rel}: source map shipped`);
    if (!TEXT.has(extname(name))) continue;
    const text = readFileSync(full, 'utf8');
    for (const [pattern, label] of RULES) {
      const m = text.match(pattern);
      if (m) problems.push(`${rel}: ${label} (${m[0].slice(0, 24)}…)`);
    }
  }
}

walk(dir);
if (problems.length) {
  console.error(`Bundle check failed (${problems.length}):\n  ${problems.join('\n  ')}`);
  process.exit(1);
}
console.log(`Bundle check passed: ${files} files, no secrets, env values or local paths.`);
