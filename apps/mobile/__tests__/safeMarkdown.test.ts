import { parseInline, parseMarkdown } from '@/text/SafeMarkdown';

describe('parseMarkdown (#364)', () => {
  it('splits headings, lists, paragraphs and fenced code', () => {
    const blocks = parseMarkdown(
      '# Title\nline one\nline two\n\n* a\n2) b\n```\n## not a heading\n```\n---\n> quoted',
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
      { text: ' ' },
      { text: 'e' },
      { text: ' snake_case f' },
    ]);
  });

  it('keeps an unclosed fence as code', () => {
    expect(parseMarkdown('```\nx')).toEqual([{ kind: 'code', text: 'x' }]);
  });
});
