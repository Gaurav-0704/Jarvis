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
// Same-origin builds call the API with relative URLs, so no API host may be
// baked in. Babel inlines EXPO_PUBLIC_* *values* (the names disappear), so
// instead of looking for names we allow only the documentation and
// placeholder hosts that libraries embed, and fail on any other host.
// A dependency that adds a host needs a reviewed change here.
const LIBRARY_HOSTS = new Set([
  'www.w3.org',
  'github.com',
  'docs.expo.dev',
  'expo.dev',
  'react.dev',
  'reactjs.org',
  'necolas.github.io',
  'classic-assets.eascdn.net',
  'e', // minified placeholder
  'hostname', // placeholder in a URL-parsing helper
]);
// Hosts the app may *navigate* to (never call): Google's consent page, opened
// by the Gmail card with a URL the core built (#161, ADR 0021). The CSP keeps
// connect-src 'self', so the app can't fetch from it either.
const NAVIGATION_HOSTS = new Set(['accounts.google.com']);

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
    if (sameOrigin) {
      for (const [, host] of text.matchAll(/https?:\/\/([A-Za-z0-9.-]+)/g)) {
        const lower = host.toLowerCase();
        if (!LIBRARY_HOSTS.has(lower) && !NAVIGATION_HOSTS.has(lower)) {
          problems.push(`${rel}: unexpected host in a same-origin build (${host})`);
        }
      }
    }
  }
}

walk(dir);
if (problems.length) {
  console.error(`Bundle check failed (${problems.length}):\n  ${problems.join('\n  ')}`);
  process.exit(1);
}
console.log(`Bundle check passed: ${files} files, no secrets, env values or local paths.`);
