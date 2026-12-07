import { StyleSheet, Text, View } from 'react-native';

import { useTheme } from '@/theme';

/**
 * A small, safe Markdown subset for text the agents write (#364), such as an
 * Engineering issue body: headings, bullet and numbered lists, paragraphs,
 * fenced code, bold and inline code.
 *
 * It never renders HTML and never makes a link: HTML tags are dropped, and a
 * link or image shows only its text, never its address (the app never opens
 * links, #68). Everything else that looks like markup is shown as plain text.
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

const FENCE = /^\s*(```|~~~)/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const BULLET = /^\s*[-*+]\s+(.*)$/;
const NUMBERED = /^\s*(\d{1,3})[.)]\s+(.*)$/;
const QUOTE = /^\s*>\s?/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;

/** Drop HTML tags and turn links and images into their text only. */
function clean(line: string): string {
  // A link's address may hold one level of brackets: (javascript:f(1)).
  return line
    .replace(/<\/?[A-Za-z][^>]*>/g, '')
    .replace(/!\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)/g, '$1')
    .replace(/\[([^\]]+)\]\((?:[^()]|\([^()]*\))*\)/g, '$1')
    .replace(/\[([^\]]+)\]\[[^\]]*\]/g, '$1');
}

/** Bold (`**x**`, `__x__`), inline code (`` `x` ``) and `*x*` emphasis. */
export function parseInline(src: string): Inline[] {
  const out: Inline[] = [];
  const re = /`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|\*([^*\s][^*]*?)\*/g;
  let last = 0;
  for (let m = re.exec(src); m; m = re.exec(src)) {
    if (m.index > last) out.push({ text: src.slice(last, m.index) });
    if (m[1] !== undefined) out.push({ text: m[1], code: true });
    else if (m[2] !== undefined || m[3] !== undefined) out.push({ text: (m[2] ?? m[3]) as string, bold: true });
    else out.push({ text: m[4] as string });
    last = re.lastIndex;
  }
  if (last < src.length) out.push({ text: src.slice(last) });
  return out;
}

/** Split Markdown text into the blocks above. */
export function parseMarkdown(src: string): Block[] {
  const blocks: Block[] = [];
  let para: string[] = [];
  let code: string[] | null = null;
  const flush = () => {
    if (para.length) blocks.push({ kind: 'para', parts: parseInline(clean(para.join('\n'))) });
    para = [];
  };
  for (const raw of src.replace(/\r\n?/g, '\n').split('\n')) {
    if (code !== null) {
      if (FENCE.test(raw)) {
        blocks.push({ kind: 'code', text: code.join('\n') });
        code = null;
      } else code.push(raw);
      continue;
    }
    if (FENCE.test(raw)) {
      flush();
      code = [];
      continue;
    }
    const line = raw.replace(QUOTE, '');
    let m: RegExpMatchArray | null;
    if (!line.trim() || RULE.test(line)) flush();
    else if ((m = line.match(HEADING))) {
      flush();
      blocks.push({ kind: 'heading', level: (m[1] as string).length, parts: parseInline(clean(m[2] as string)) });
    } else if ((m = line.match(BULLET))) {
      flush();
      blocks.push({ kind: 'bullet', marker: '•', parts: parseInline(clean(m[1] as string)) });
    } else if ((m = line.match(NUMBERED))) {
      flush();
      blocks.push({ kind: 'bullet', marker: `${m[1]}.`, parts: parseInline(clean(m[2] as string)) });
    } else para.push(line);
  }
  if (code !== null) blocks.push({ kind: 'code', text: code.join('\n') });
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
  return (
    <View style={styles.box}>
      {parseMarkdown(text).map((b, i) => {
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
