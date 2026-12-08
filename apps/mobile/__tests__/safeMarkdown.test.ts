import { type Block, parseInline, parseMarkdown } from '@/text/SafeMarkdown';

/** All the text a reader would see, joined. */
const shown = (blocks: Block[]) =>
  blocks.map((b) => (b.kind === 'code' ? b.text : b.parts.map((p) => p.text).join(''))).join('\n');

describe('parseMarkdown (#364)', () => {
  it('splits headings, lists, paragraphs and fenced code', () => {
    const blocks = parseMarkdown(
      '# Title ##\nline one\nline two\n\n* a\n2) b\n```\n## not a heading\n```\n---\n> quoted',
    );
    expect(blocks).toEqual([
      { kind: 'heading', level: 1, parts: [{ text: 'Title' }] },
      { kind: 'para', parts: [{ text: 'line one\nline two' }] },
      { kind: 'bullet', marker: '•', parts: [{ text: 'a' }] },
      { kind: 'bullet', marker: '2.', parts: [{ text: 'b' }] },
      { kind: 'code', text: '## not a heading' },
      { kind: 'para', parts: [{ text: 'quoted' }] },
    ]);
  });

  it('keeps a heading that ends in a hash word, like C#', () => {
    expect(parseMarkdown('## Learn C#')).toEqual([
      { kind: 'heading', level: 2, parts: [{ text: 'Learn C#' }] },
    ]);
  });

  it('keeps link and image text only and drops HTML tags', () => {
    const [para] = parseMarkdown(
      'Go [here](javascript:alert(1)) ![logo](https://x/y.png) <script>bad()</script><a href="https://x">x</a>',
    );
    expect(para).toEqual({ kind: 'para', parts: [{ text: 'Go here logo bad()x' }] });
  });

  it('marks bold and inline code, and drops emphasis markers', () => {
    expect(parseInline('a **b** __c__ `d` *e* snake_case f')).toEqual([
      { text: 'a ' },
      { text: 'b', bold: true },
      { text: ' ' },
      { text: 'c', bold: true },
      { text: ' ' },
      { text: 'd', code: true },
      { text: ' e snake_case f' },
    ]);
  });

  it('keeps an unclosed fence as code', () => {
    expect(parseMarkdown('```\nx')).toEqual([{ kind: 'code', text: 'x' }]);
  });
});

describe('parseMarkdown: hostile and tricky input (#364 review)', () => {
  it.each([
    ['nested brackets', '[a [b] c](https://evil.example/x)', 'a [b] c'],
    ['two levels of brackets in the address', '[x](https://evil.example/(a(b)))', 'x'],
    ['a reference link', '[x][ref]', 'x'],
    ['an image with brackets', '![pic](https://evil.example/(a))', 'pic'],
  ])('shows only the text of %s', (_name, src, text) => {
    const out = shown(parseMarkdown(src));
    expect(out).toBe(text);
    expect(out).not.toMatch(/evil|https?:/);
  });

  // #405: links are found before code and bold, so their text keeps its
  // marks and the address never shows.
  it('keeps the marks of link text but never its address', () => {
    expect(parseInline('See [a `b` c](https://evil.example/x) now')).toEqual([
      { text: 'See a ' },
      { text: 'b', code: true },
      { text: ' c now' },
    ]);
    expect(parseInline('[**a**](https://evil.example/x)')).toEqual([{ text: 'a', bold: true }]);
    expect(shown(parseMarkdown('![`x`](https://evil.example/i.png) [__y__][ref]'))).toBe('x y');
  });

  it('keeps a link written inside inline code as code', () => {
    expect(parseInline('`[a](https://e)`')).toEqual([{ text: '[a](https://e)', code: true }]);
  });

  it('drops a reference definition whose address is on the next line', () => {
    const out = shown(parseMarkdown('Before\n[x]:\n   https://evil.example/x\nAfter'));
    expect(out).toBe('Before\nAfter');
    expect(out).not.toMatch(/evil/);
    // A blank line after the colon: the definition is empty, nothing is eaten.
    expect(shown(parseMarkdown('[x]:\n\nKept'))).toBe('Kept');
  });

  it('drops reference definitions and HTML comments', () => {
    const out = shown(
      parseMarkdown('Before <!-- hidden https://evil.example --> after\n[ref]: https://evil.example\n<!--\nmulti\n-->\nEnd'),
    );
    expect(out).toBe('Before  after\nEnd');
  });

  it('leaves bare URLs as plain text, by design (never a link)', () => {
    expect(shown(parseMarkdown('See https://example.com/docs'))).toBe('See https://example.com/docs');
  });

  it('keeps inline code and fenced code exactly as written', () => {
    expect(parseInline('Use `List<Foo>` and `[a](b)`')).toEqual([
      { text: 'Use ' },
      { text: 'List<Foo>', code: true },
      { text: ' and ' },
      { text: '[a](b)', code: true },
    ]);
    expect(parseMarkdown('```\n<b>x</b> [a](https://e)\n```')).toEqual([
      { kind: 'code', text: '<b>x</b> [a](https://e)' },
    ]);
  });

  it('keeps generics in prose; only known HTML tags are dropped', () => {
    expect(shown(parseMarkdown('A List<Foo> of Map<K, V>, not <b>bold</b>'))).toBe(
      'A List<Foo> of Map<K, V>, not bold',
    );
  });

  it('does not bold __init__.py or snake__case', () => {
    expect(parseInline('edit __init__.py and a__b__c')).toEqual([
      { text: 'edit __init__.py and a__b__c' },
    ]);
  });

  it('closes a fence only with the same kind of fence', () => {
    expect(parseMarkdown('```\na\n~~~\nb\n```\nafter')).toEqual([
      { kind: 'code', text: 'a\n~~~\nb' },
      { kind: 'para', parts: [{ text: 'after' }] },
    ]);
  });

  // ReDoS: every one of these took seconds with the first regex version.
  it.each([
    ['a heading full of spaces', `# a${' '.repeat(50_000)}x`],
    ['a heading full of spaces and hashes', `# ${' #'.repeat(20_000)}x`],
    ['repeated unclosed tags', '<a'.repeat(50_000)],
    ['repeated open tags with spaces', '<a '.repeat(30_000)],
    ['repeated open brackets', '['.repeat(50_000)],
    ['repeated link starts', '[x]('.repeat(20_000)],
    ['repeated bold markers', '**a'.repeat(30_000)],
    ['repeated underscores', '__a'.repeat(30_000)],
    ['repeated backticks', '`a'.repeat(30_000)],
    ['repeated rules', '- - -x'.repeat(20_000)],
    ['a long list line', `- ${'- '.repeat(30_000)}`],
    ['repeated comment starts', '<!--'.repeat(30_000)],
    ['deeply nested link text', `${'['.repeat(400)}x${']'.repeat(400)}(u)`],
    ['links with code in their text', '[a `b` c](u) '.repeat(10_000)],
    ['repeated empty reference definitions', '[x]:\n'.repeat(20_000)],
  ])('parses %s quickly', (_name, src) => {
    const started = Date.now();
    parseMarkdown(src);
    expect(Date.now() - started).toBeLessThan(500);
  });
});
