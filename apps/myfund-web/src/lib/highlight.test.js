import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { escapeHtml, highlightCode, langFromPath } from './highlight.js';

describe('highlightCode python', () => {
  it('colors keywords, strings, comments, numbers, calls, decorators', () => {
    const src = [
      '@cache',
      'def foo(n):',
      '    # note',
      '    if n is None or True:',
      "        return 'hi'",
      '    print(42)',
    ].join('\n');
    const html = highlightCode(src, 'py');
    assert.match(html, /class="tok-kw">def</);
    assert.match(html, /class="tok-kw">if</);
    assert.match(html, /class="tok-kw">None</);
    assert.match(html, /class="tok-kw">True</);
    assert.match(html, /class="tok-kw">or</);
    assert.match(html, /class="tok-kw">is</);
    assert.match(html, /class="tok-kw">return</);
    assert.match(html, /class="tok-str">'hi'</);
    assert.match(html, /class="tok-com"># note</);
    assert.match(html, /class="tok-num">42</);
    assert.match(html, /class="tok-fn">foo</);
    assert.match(html, /class="tok-fn">print</);
    assert.match(html, /class="tok-dec">@cache</);
  });

  it('colors triple-quoted strings across lines', () => {
    const html = highlightCode('x = """a\nb"""', 'py');
    assert.match(html, /class="tok-str">/);
    assert.ok(html.includes('a\nb'));
  });

  it('escapes HTML so script tags do not inject', () => {
    const html = highlightCode('x = "<script>alert(1)</script>"', 'py');
    assert.equal(html.includes('<script>'), false);
    assert.match(html, /&lt;script&gt;/);
    assert.match(html, /class="tok-str">/);
  });
});

describe('highlightCode json', () => {
  it('colors keys, strings, numbers, bool, null', () => {
    const html = highlightCode('{"a": "hi", "n": 3, "ok": true, "z": null}', 'json');
    assert.match(html, /class="tok-key">&quot;a&quot;</);
    assert.match(html, /class="tok-str">&quot;hi&quot;</);
    assert.match(html, /class="tok-num">3</);
    assert.match(html, /class="tok-kw">true</);
    assert.match(html, /class="tok-kw">null</);
  });

  it('escapes HTML in json strings', () => {
    const html = highlightCode('{"x": "<script>"}', 'json');
    assert.equal(html.includes('<script>'), false);
    assert.match(html, /&lt;script&gt;/);
  });
});

describe('highlightCode markdown', () => {
  it('colors headings, bold, inline code, lists, fences', () => {
    const src = ['# Title', '', '- item **bold** and `code`', '```', 'x', '```'].join('\n');
    const html = highlightCode(src, 'md');
    assert.match(html, /class="tok-md-h"># Title</);
    assert.match(html, /class="tok-md-b">\*\*bold\*\*</);
    assert.match(html, /class="tok-md-c">`code`</);
    assert.match(html, /class="tok-md-li">- /);
    assert.match(html, /class="tok-md-c">```</);
  });

  it('escapes HTML in markdown', () => {
    const html = highlightCode('# <script>', 'md');
    assert.equal(html.includes('<script>'), false);
    assert.match(html, /&lt;script&gt;/);
  });
});

describe('highlightCode fallback', () => {
  it('unknown language is escaped plain text', () => {
    const html = highlightCode('def <script>alert(1)</script>', 'txt');
    assert.equal(html.includes('<script>'), false);
    assert.equal(html.includes('tok-kw'), false);
    assert.match(html, /&lt;script&gt;/);
    assert.equal(html.includes(escapeHtml('def <script>alert(1)</script>')), true);
  });
});

describe('langFromPath', () => {
  it('maps extensions', () => {
    assert.equal(langFromPath('scripts/a.py'), 'py');
    assert.equal(langFromPath('task.json'), 'json');
    assert.equal(langFromPath('README.md'), 'md');
    assert.equal(langFromPath('out.log'), 'txt');
  });
});
