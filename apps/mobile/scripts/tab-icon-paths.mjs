// Generate src/tabIconPaths.ts: the outlines of the tab icons, read from
// the Ionicons font that @expo/vector-icons ships (MIT, see
// THIRD_PARTY_LICENSES.md), as SVG path data. The web draws them inline
// instead of loading the whole font (#422).
//   node scripts/tab-icon-paths.mjs
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const vendor = join(here, '..', 'node_modules', '@expo', 'vector-icons', 'build', 'vendor', 'react-native-vector-icons');
const font = readFileSync(join(vendor, 'Fonts', 'Ionicons.ttf'));
const glyphMap = JSON.parse(readFileSync(join(vendor, 'glyphmaps', 'Ionicons.json'), 'utf8'));
// Every icon src/navigation.ts names, and ones a tab in flight will (a test
// checks each tab has its outline).
const ICON_NAMES = [
  'chatbubbles-outline',
  'checkbox-outline',
  'hand-left-outline',
  'people-outline',
  'mail-outline', // Inbox, #391 (Track A)
  'git-network-outline', // Other assistants, #358 (slice 4a)
  'shield-checkmark-outline',
  'git-branch-outline',
  'create-outline',
  'construct-outline',
  'pulse-outline',
  'calendar-outline',
  'settings-outline',
  'ellipsis-horizontal-circle-outline',
  'sunny-outline', // Today, Phase 12 slice 2
];

const u16 = (o) => font.readUInt16BE(o);
const i16 = (o) => font.readInt16BE(o);
const u32 = (o) => font.readUInt32BE(o);

const tables = {};
for (let i = 0, n = u16(4); i < n; i++) {
  const rec = 12 + i * 16;
  tables[font.toString('latin1', rec, rec + 4)] = u32(rec + 8);
}
const unitsPerEm = u16(tables.head + 18);
const longLoca = i16(tables.head + 50) === 1;
const ascender = i16(tables.hhea + 4);
const descender = i16(tables.hhea + 6);
const lineGap = i16(tables.hhea + 8);

/** Glyph index for a code point, from the cmap's format 4 subtable. */
function glyphIndex(code) {
  const cmap = tables.cmap;
  for (let i = 0, n = u16(cmap + 2); i < n; i++) {
    const sub = cmap + u32(cmap + 4 + i * 8 + 4);
    if (u16(sub) !== 4) continue;
    const segs = u16(sub + 6) / 2;
    const ends = sub + 14;
    const starts = ends + segs * 2 + 2;
    const deltas = starts + segs * 2;
    const ranges = deltas + segs * 2;
    for (let s = 0; s < segs; s++) {
      if (code > u16(ends + s * 2) || code < u16(starts + s * 2)) continue;
      const range = u16(ranges + s * 2);
      if (range === 0) return (code + i16(deltas + s * 2)) & 0xffff;
      const g = u16(ranges + s * 2 + range + (code - u16(starts + s * 2)) * 2);
      return g === 0 ? 0 : (g + i16(deltas + s * 2)) & 0xffff;
    }
  }
  throw new Error(`no glyph for U+${code.toString(16)}`);
}

function glyphOffset(index) {
  const loca = tables.loca;
  return longLoca ? u32(loca + index * 4) : u16(loca + index * 2) * 2;
}

/** The glyph's contours: lists of {x, y, on} points. */
function contours(index, dx = 0, dy = 0) {
  const at = tables.glyf + glyphOffset(index);
  if (glyphOffset(index) === glyphOffset(index + 1)) return [];
  const count = i16(at);
  if (count < 0) {
    // A composite: parts placed by offset (no scaling in this font).
    const out = [];
    let p = at + 10;
    for (;;) {
      const flags = u16(p);
      const part = u16(p + 2);
      const words = flags & 1;
      const ax = words ? i16(p + 4) : font.readInt8(p + 4);
      const ay = words ? i16(p + 6) : font.readInt8(p + 5);
      if (!(flags & 2) || flags & (8 | 0x40 | 0x80)) throw new Error('unsupported composite');
      out.push(...contours(part, dx + ax, dy + ay));
      p += words ? 8 : 6;
      if (!(flags & 0x20)) return out;
    }
  }
  const ends = Array.from({ length: count }, (_, i) => u16(at + 10 + i * 2));
  const total = ends.length ? ends[ends.length - 1] + 1 : 0;
  let p = at + 10 + count * 2;
  p += 2 + u16(p); // instructions
  const flags = [];
  while (flags.length < total) {
    const f = font[p++];
    flags.push(f);
    if (f & 8) for (let r = font[p++]; r > 0; r--) flags.push(f);
  }
  const coords = (short, same) => {
    let v = 0;
    return flags.map((f) => {
      if (f & short) {
        const d = font[p++];
        v += f & same ? d : -d;
      } else if (!(f & same)) {
        v += i16(p);
        p += 2;
      }
      return v;
    });
  };
  const xs = coords(2, 16);
  const ys = coords(4, 32);
  const out = [];
  let start = 0;
  for (const end of ends) {
    const pts = [];
    for (let i = start; i <= end; i++) pts.push({ x: xs[i] + dx, y: ys[i] + dy, on: (flags[i] & 1) === 1 });
    out.push(pts);
    start = end + 1;
  }
  return out;
}

// The box a browser draws the glyph in at line-height normal: ascender to
// descender, with the line gap split above and below.
const height = ascender - descender + lineGap;
const baseline = ascender + lineGap / 2;
const fmt = (n) => String(Math.round(n * 100) / 100);
const pt = ({ x, y }) => `${fmt(x)} ${fmt(baseline - y)}`;

function pathOf(name) {
  const code = glyphMap[name];
  if (code === undefined) throw new Error(`no Ionicons glyph named ${name}`);
  let d = '';
  for (const raw of contours(glyphIndex(code))) {
    if (!raw.length) continue;
    // Start on an on-curve point; between two off-curve points lies an
    // implied on-curve midpoint.
    const first = raw.findIndex((q) => q.on);
    const pts = first < 0 ? raw : [...raw.slice(first), ...raw.slice(0, first)];
    const startPt = first < 0 ? { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2, on: true } : pts[0];
    d += `M${pt(startPt)}`;
    const rest = first < 0 ? [...pts, pts[0]] : [...pts.slice(1), pts[0]];
    let ctrl = null;
    for (const q of rest) {
      if (q.on) {
        d += ctrl ? `Q${pt(ctrl)} ${pt(q)}` : `L${pt(q)}`;
        ctrl = null;
      } else if (ctrl) {
        const mid = { x: (ctrl.x + q.x) / 2, y: (ctrl.y + q.y) / 2 };
        d += `Q${pt(ctrl)} ${pt(mid)}`;
        ctrl = q;
      } else {
        ctrl = q;
      }
    }
    if (ctrl) d += `Q${pt(ctrl)} ${pt(startPt)}`;
    d += 'Z';
  }
  return d;
}

const lines = ICON_NAMES.map((name) => `  '${name}': '${pathOf(name)}',`);
const out = `// Generated by scripts/tab-icon-paths.mjs from the Ionicons font
// (@expo/vector-icons ${JSON.parse(readFileSync(join(here, '..', 'node_modules', '@expo', 'vector-icons', 'package.json'), 'utf8')).version}). Ionicons: MIT, Copyright (c) 2015-present Ionic
// (http://ionic.io/). Do not edit by hand: run node scripts/tab-icon-paths.mjs.

/** The font's em (a glyph's width) and line height, in path units: the box
 * the font draws a glyph in, with the baseline ${baseline} from the top. */
export const EM = ${unitsPerEm};
export const LINE = ${height};

export const PATHS = {
${lines.join('\n')}
} as const;

export type IconName = keyof typeof PATHS;
`;
// An optional path: the test writes a fresh copy to compare with this one.
writeFileSync(process.argv[2] ?? join(here, '..', 'src', 'tabIconPaths.ts'), out);
console.error(`wrote ${ICON_NAMES.length} icons; unitsPerEm ${unitsPerEm}, ascender ${ascender}, descender ${descender}`);
