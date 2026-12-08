import { useMemo } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';

/**
 * A small, safe Markdown subset for text the agents write (#364), such as an
 * Engineering issue body: headings, bullet and numbered lists, paragraphs,
 * fenced code, bold and inline code.
 *
 * Safety:
 * - It never renders HTML. Known HTML tags and `<!-- comments -->` are
 *   dropped; other angle-bracket text (`List<Foo>`) is kept as text.
 * - It never makes a link. A link or image shows only its text, never its
 *   address, whatever brackets the address holds; reference definitions
 *   (`[x]: https://…`) are dropped. A bare URL in prose, and anything in
 *   inline code or a code fence, stays as plain, unclickable text by design:
 *   the app never opens links (#68), and addresses are shown to copy.
 * - Inline code and code fences are shown exactly as written.
 * - Parsing is a single linear scan (no backtracking regexes), so hostile
 *   input can't stall the UI thread.
 */

export interface Inline {
  text: string;
  bold?: boolean;
  code?: boolean;
}

export type Block =
  | { kind: 'heading'; level: number; parts: Inline[] }
  | { kind: 'bullet'; marker: string; parts: Inline[] }
  | { kind: 'code'; text: string }
  | { kind: 'para'; parts: Inline[] };

/** How far to look for a closing bracket or tag end; keeps the scan linear. */
const MAX_SPAN = 1000;
const MAX_TAG = 200;

/** HTML element names dropped as tags; any other <word> stays as text. */
const HTML_TAGS = new Set(
  (
    'a abbr address article aside audio b base big blockquote body br button ' +
    'caption center cite code col dd del details dfn div dl dt em embed ' +
    'fieldset figcaption figure font footer form h1 h2 h3 h4 h5 h6 head ' +
    'header hr html i iframe img input ins kbd label legend li link main ' +
    'mark meta nav noscript object ol option p picture pre q s samp script ' +
    'section select small source span strike strong style sub summary sup ' +
    'svg table tbody td template textarea tfoot th thead title tr tt u ul ' +
    'var video wbr'
  ).split(' '),
);

const isWord = (c: string | undefined) => c !== undefined && /[A-Za-z0-9_]/.test(c);
const isSpace = (c: string | undefined) => c === ' ' || c === '\t' || c === '\n';

/** If an HTML tag starts at ``i``, the index just past it; else -1. */
function tagEnd(s: string, i: number): number {
  let j = i + 1;
  if (s[j] === '/') j++;
  const nameStart = j;
  while (j < s.length && j - nameStart < 12 && /[A-Za-z0-9]/.test(s[j] as string)) j++;
  if (!HTML_TAGS.has(s.slice(nameStart, j).toLowerCase())) return -1;
  if (j < s.length && !isSpace(s[j]) && s[j] !== '>' && s[j] !== '/') return -1;
  for (let k = j; k < s.length && k - i <= MAX_TAG; k++) {
    if (s[k] === '>') return k + 1;
    if (s[k] === '<') return -1;
  }
  return -1;
}

/** Index of the bracket closing the one at ``i`` (``open``/``close``), or -1. */
function closing(s: string, i: number, open: string, close: string): number {
  let depth = 0;
  for (let k = i; k < s.length && k - i <= MAX_SPAN; k++) {
    if (s[k] === '\\') k++;
    else if (s[k] === open) depth++;
    else if (s[k] === close && --depth === 0) return k;
  }
  return -1;
}

/**
 * If a link or image starts at ``i`` (`[text](address)`, `[text][ref]`,
 * `![alt](address)`), its text and the index just past it; else null.
 */
function linkAt(s: string, i: number): { text: string; end: number } | null {
  const image = s[i] === '!' && s[i + 1] === '[';
  if (s[i] !== '[' && !image) return null;
  const open = image ? i + 1 : i;
  const close = closing(s, open, '[', ']');
  if (close < 0) return null;
  let after = -1;
  if (s[close + 1] === '(') after = closing(s, close + 1, '(', ')');
  else if (s[close + 1] === '[') after = closing(s, close + 1, '[', ']');
  return after > 0 ? { text: s.slice(open + 1, close), end: after + 1 } : null;
}

/** Prose with HTML tags dropped and links and images reduced to their text. */
function cleanProse(s: string): string {
  let out = '';
  let i = 0;
  while (i < s.length) {
    const c = s[i] as string;
    if (c === '<') {
      const end = tagEnd(s, i);
      if (end > 0) {
        i = end;
        continue;
      }
    }
    const link = linkAt(s, i);
    if (link) {
      out += cleanProse(link.text);
      i = link.end;
      continue;
    }
    out += c;
    i++;
  }
  return out;
}

/**
 * Bold (`**x**`, `__x__` between non-word characters), inline code
 * (`` `x` ``, kept as written) and `*x*` emphasis (markers dropped). Prose
 * outside code is cleaned of HTML and links. Links are found first (#405),
 * so their address is dropped whatever their text holds (code, bold).
 */
export function parseInline(src: string): Inline[] {
  const out: Inline[] = [];
  let prose = '';
  const push = (text: string, mark: Omit<Inline, 'text'> = {}) => {
    if (prose) out.push({ text: cleanProse(prose) });
    prose = '';
    if (text) out.push({ text, ...mark });
  };
  // Once a closer isn't found, none is found later: no rescans (linear).
  const none = { code: false, bold: false, under: false, em: false };
  let i = 0;
  while (i < src.length) {
    const c = src[i] as string;
    const link = c === '[' || c === '!' ? linkAt(src, i) : null;
    if (link) {
      push('');
      out.push(...parseInline(link.text)); // its marks, never its address
      i = link.end;
      continue;
    }
    if (c === '`' && !none.code) {
      const end = src.indexOf('`', i + 1);
      if (end < 0) none.code = true;
      else if (end > i + 1) {
        push(src.slice(i + 1, end), { code: true });
        i = end + 1;
        continue;
      }
    } else if (c === '*' && src[i + 1] === '*' && !none.bold) {
      const end = src.indexOf('**', i + 2);
      if (end < 0) none.bold = true;
      else if (end > i + 2) {
        push(cleanProse(src.slice(i + 2, end)), { bold: true });
        i = end + 2;
        continue;
      }
    } else if (c === '_' && src[i + 1] === '_' && !none.under && !isWord(src[i - 1])) {
      const end = src.indexOf('__', i + 2);
      if (end < 0) none.under = true;
      else {
        const next = src[end + 2];
        const wordAfter = isWord(next) || (next === '.' && isWord(src[end + 3]));
        if (end > i + 2 && !wordAfter) {
          push(cleanProse(src.slice(i + 2, end)), { bold: true });
          i = end + 2;
          continue;
        }
      }
    } else if (c === '*' && !none.em && !isSpace(src[i + 1]) && src[i + 1] !== undefined) {
      const end = src.indexOf('*', i + 1);
      if (end < 0) none.em = true;
      else if (end > i + 1 && !isSpace(src[end - 1])) {
        prose += src.slice(i + 1, end);
        i = end + 1;
        continue;
      }
    }
    prose += c;
    i++;
  }
  push('');
  // Join neighbouring plain parts (a link's text next to prose, say).
  const joined: Inline[] = [];
  for (const part of out) {
    const last = joined[joined.length - 1];
    if (last && !last.bold && !last.code && !part.bold && !part.code) last.text += part.text;
    else joined.push({ ...part });
  }
  return joined;
}

/** A heading line: its level and text, trailing #s dropped; else null. */
function heading(line: string): { level: number; text: string } | null {
  let i = 0;
  while (i < 3 && line[i] === ' ') i++;
  let level = 0;
  while (line[i + level] === '#') level++;
  if (level < 1 || level > 6 || !isSpace(line[i + level])) return null;
  let text = line.slice(i + level).trim();
  let end = text.length;
  while (end > 0 && text[end - 1] === '#') end--;
  if (end === 0 || isSpace(text[end - 1])) text = text.slice(0, end).trimEnd();
  return { level, text };
}

/** A list item's marker and text; else null. */
function listItem(line: string): { marker: string; text: string } | null {
  const t = line.trimStart();
  if ((t[0] === '-' || t[0] === '*' || t[0] === '+') && isSpace(t[1])) {
    return { marker: '•', text: t.slice(2).trim() };
  }
  let n = 0;
  while (n < 3 && /[0-9]/.test(t[n] ?? '')) n++;
  if (n > 0 && (t[n] === '.' || t[n] === ')') && isSpace(t[n + 1])) {
    return { marker: `${t.slice(0, n)}.`, text: t.slice(n + 2).trim() };
  }
  return null;
}

/** A thematic break: three or more of the same -, * or _, spaces allowed. */
function isRule(line: string): boolean {
  const t = line.replace(/[ \t]/g, '');
  return t.length >= 3 && (/^-+$/.test(t) || /^\*+$/.test(t) || /^_+$/.test(t));
}

/** An opening or closing code fence: its character and length; else null. */
function fence(line: string): { char: string; len: number } | null {
  const t = line.trimStart();
  const char = t[0];
  if (char !== '`' && char !== '~') return null;
  let len = 0;
  while (t[len] === char) len++;
  return len >= 3 ? { char, len } : null;
}

/**
 * A reference definition such as `[x]: https://…` (dropped): 'here' when
 * its address is on this line, 'next' when the line ends at the colon and
 * the address follows on the next line (#405); else null.
 */
function refDefinition(line: string): 'here' | 'next' | null {
  const t = line.trimStart();
  if (t[0] !== '[') return null;
  const close = closing(t, 0, '[', ']');
  if (close < 0 || t[close + 1] !== ':') return null;
  return t.slice(close + 2).trim() ? 'here' : 'next';
}

/** Split Markdown text into the blocks above. */
export function parseMarkdown(src: string): Block[] {
  const blocks: Block[] = [];
  let para: string[] = [];
  let code: { char: string; len: number; lines: string[] } | null = null;
  let inComment = false;
  let addressNext = false; // the line after `[x]:` holds its address
  const flush = () => {
    if (para.length) blocks.push({ kind: 'para', parts: parseInline(para.join('\n')) });
    para = [];
  };
  for (const raw of src.replace(/\r\n?/g, '\n').split('\n')) {
    if (code !== null) {
      const f = fence(raw);
      if (f && f.char === code.char && f.len >= code.len && !raw.trim().slice(f.len)) {
        blocks.push({ kind: 'code', text: code.lines.join('\n') });
        code = null;
      } else code.lines.push(raw);
      continue;
    }
    // HTML comments, possibly over several lines, outside code.
    let line = '';
    let i = 0;
    while (i < raw.length) {
      if (inComment) {
        const end = raw.indexOf('-->', i);
        if (end < 0) i = raw.length;
        else {
          inComment = false;
          i = end + 3;
        }
      } else {
        const start = raw.indexOf('<!--', i);
        if (start < 0) {
          line += raw.slice(i);
          i = raw.length;
        } else {
          line += raw.slice(i, start);
          inComment = true;
          i = start + 4;
        }
      }
    }
    if (inComment && !line.trim()) continue;
    const f = fence(line);
    if (f) {
      flush();
      code = { char: f.char, len: f.len, lines: [] };
      continue;
    }
    line = line.replace(/^\s{0,3}>\s?/, '');
    const h = heading(line);
    const item = h ? null : listItem(line);
    if (addressNext) {
      addressNext = false;
      if (line.trim()) {
        flush();
        continue; // a definition's address, never shown
      }
    }
    const ref = refDefinition(line);
    if (ref === 'next') addressNext = true;
    if (!line.trim() || isRule(line) || ref) flush();
    else if (h) {
      flush();
      blocks.push({ kind: 'heading', level: h.level, parts: parseInline(h.text) });
    } else if (item) {
      flush();
      blocks.push({ kind: 'bullet', marker: item.marker, parts: parseInline(item.text) });
    } else para.push(line);
  }
  if (code !== null) blocks.push({ kind: 'code', text: code.lines.join('\n') });
  flush();
  return blocks;
}

function Parts({ parts }: { parts: Inline[] }) {
  return (
    <>
      {parts.map((p, i) => (
        <Text key={i} style={[p.bold && styles.bold, p.code && styles.mono]}>
          {p.text}
        </Text>
      ))}
    </>
  );
}

/** Render ``text`` as the safe subset; see the module note. */
export function SafeMarkdown({ text }: { text: string }) {
  const t = useTheme();
  const blocks = useMemo(() => parseMarkdown(text), [text]);
  return (
    <View style={styles.box}>
      {blocks.map((b, i) => {
        switch (b.kind) {
          case 'heading':
            return (
              <Text
                key={i}
                selectable
                accessibilityRole="header"
                style={[styles.heading, { color: t.text, fontSize: b.level <= 2 ? 17 : 15 }]}
              >
                <Parts parts={b.parts} />
              </Text>
            );
          case 'bullet':
            return (
              <Text key={i} selectable style={{ color: t.text }}>
                {`${b.marker} `}
                <Parts parts={b.parts} />
              </Text>
            );
          case 'code':
            return (
              <Text key={i} selectable style={[styles.mono, styles.code, { color: t.text, borderColor: t.border }]}>
                {b.text}
              </Text>
            );
          case 'para':
            return (
              <Text key={i} selectable style={{ color: t.text }}>
                <Parts parts={b.parts} />
              </Text>
            );
        }
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 6 },
  heading: { fontWeight: '700' },
  bold: { fontWeight: '700' },
  mono: { fontFamily: 'monospace', fontSize: 12 },
  code: { borderWidth: 1, borderRadius: 8, padding: 6 },
});
