#!/usr/bin/env node
/**
 * Write brotli (.br) and gzip (.gz) copies next to each text file of a web
 * export (#383). The core serves the best copy the browser accepts, so the
 * bundle is compressed once at build time at the highest level instead of
 * on every request.
 *
 *   node scripts/compress-web.mjs dist
 *
 * Uses Node's built-in zlib only (no new dependency). A copy is written only
 * when it is smaller than the file. Run it after check-bundle.mjs: the copies
 * are the same bytes, compressed.
 */
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { extname, join } from 'node:path';
import { brotliCompressSync, constants, gzipSync } from 'node:zlib';

const [dir] = process.argv.slice(2);
if (!dir) {
  console.error('usage: compress-web.mjs <dist-dir>');
  process.exit(2);
}

// Text and font files. Images (png, jpg, webp) are compressed already.
const COMPRESSIBLE = new Set([
  '.js', '.css', '.html', '.json', '.webmanifest', '.svg', '.txt', '.ttf', '.otf', '.ico',
]);
// Below this the headers cost more than the bytes saved.
const MINIMUM_SIZE = 1000;

let raw = 0;
let br = 0;
let gz = 0;
let files = 0;

function compress(full) {
  const data = readFileSync(full);
  const brotli = brotliCompressSync(data, {
    params: {
      [constants.BROTLI_PARAM_QUALITY]: constants.BROTLI_MAX_QUALITY,
      [constants.BROTLI_PARAM_SIZE_HINT]: data.length,
    },
  });
  const gzip = gzipSync(data, { level: 9 });
  files += 1;
  raw += data.length;
  if (brotli.length < data.length) {
    writeFileSync(`${full}.br`, brotli);
    br += brotli.length;
  } else {
    br += data.length;
  }
  if (gzip.length < data.length) {
    writeFileSync(`${full}.gz`, gzip);
    gz += gzip.length;
  } else {
    gz += data.length;
  }
}

function walk(path) {
  for (const name of readdirSync(path)) {
    const full = join(path, name);
    const stat = statSync(full);
    if (stat.isDirectory()) {
      walk(full);
    } else if (COMPRESSIBLE.has(extname(name)) && stat.size >= MINIMUM_SIZE) {
      compress(full);
    }
  }
}

walk(dir);
console.log(`compress-web: ${files} files, ${raw} bytes -> br ${br}, gzip ${gz}`);
