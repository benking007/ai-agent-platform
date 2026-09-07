import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  isImeComposing,
  shouldPlaceCaretOnEditorClick,
  shouldResetEditableText,
} from './composerIme.js';
import {
  emptySegments,
  ensureTextSegment,
  removeSegment,
  templateToSegments,
  updateTextSegment,
} from '../data/templates.js';

describe('IME composition guards', () => {
  it('treats isComposing / keyCode 229 as IME', () => {
    assert.equal(isImeComposing({ isComposing: true, key: 'Enter' }), true);
    assert.equal(isImeComposing({ nativeEvent: { isComposing: true } }), true);
    assert.equal(isImeComposing({ key: 'Enter', keyCode: 229 }), true);
    assert.equal(isImeComposing({ key: 'Enter', keyCode: 13 }), false);
    assert.equal(isImeComposing({ key: 'a' }), false);
  });

  it('only blocks reset during IME composition; programmatic value push syncs even while focused', () => {
    assert.equal(shouldResetEditableText({ composing: true, isActiveElement: false }), false);
    assert.equal(shouldResetEditableText({ composing: true, isActiveElement: true }), false);
    // 已聚焦不再挡写回：菜单选择等程序化更新必须同步进 DOM（修复点选不填充）
    assert.equal(shouldResetEditableText({ composing: false, isActiveElement: true }), true);
    assert.equal(shouldResetEditableText({ composing: false, isActiveElement: false }), true);
  });

  it('does not place caret when click is not on root or a drag-selection exists', () => {
    assert.equal(shouldPlaceCaretOnEditorClick({
      targetIsRoot: false,
      hasNonCollapsedSelectionInRoot: false,
    }), false);
    assert.equal(shouldPlaceCaretOnEditorClick({
      targetIsRoot: true,
      hasNonCollapsedSelectionInRoot: true,
    }), false);
    assert.equal(shouldPlaceCaretOnEditorClick({
      targetIsRoot: true,
      hasNonCollapsedSelectionInRoot: false,
    }), true);
  });
});

describe('segment identity (no remount during typing)', () => {
  it('emptySegments always has a text segment', () => {
    const segs = emptySegments();
    assert.equal(segs.some((s) => s.type === 'text'), true);
    assert.ok(segs[0].id);
  });

  it('updateTextSegment preserves id so React key does not drift', () => {
    const segs = [{ id: 't-stable', type: 'text', value: '' }];
    const next = updateTextSegment(segs, 't-stable', '你好');
    assert.equal(next[0].id, 't-stable');
    assert.equal(next[0].value, '你好');
    assert.equal(next.length, 1);
  });

  it('chip-only template still gets a stable trailing text segment', () => {
    const segs = templateToSegments('<标的>', { 标的: 'Apple' });
    const texts = segs.filter((s) => s.type === 'text');
    assert.equal(texts.length, 1);
    assert.equal(texts[0].id, 't-tail');
    assert.equal(texts[0].value, '');
  });

  it('removing the last text among chips still leaves a text segment', () => {
    const segs = [
      { id: 'c1', type: 'chip', label: 'Apple' },
      { id: 't1', type: 'text', value: 'x' },
    ];
    const next = removeSegment(segs, 't1');
    assert.equal(next.some((s) => s.type === 'text'), true);
    assert.equal(next.find((s) => s.type === 'text').id, 't-tail');
  });

  it('ensureTextSegment is idempotent when a text segment already exists', () => {
    const segs = [{ id: 't-1', type: 'text', value: 'a' }];
    const next = ensureTextSegment(segs);
    assert.deepEqual(next, segs);
  });
});

describe('IME scenario walkthrough (code-level)', () => {
  it('composition keystrokes do not emit onChange; compositionend does', () => {
    const events = [
      { type: 'compositionstart' },
      { type: 'input', isComposing: true, text: 'n' },
      { type: 'input', isComposing: true, text: 'ni' },
      { type: 'input', isComposing: true, text: '你' },
      { type: 'compositionend', text: '你' },
    ];
    let composing = false;
    let committed = '';
    const onChange = (v) => { committed = v; };
    for (const ev of events) {
      if (ev.type === 'compositionstart') composing = true;
      if (ev.type === 'input') {
        if (isImeComposing(ev) || composing) continue;
        onChange(ev.text);
      }
      if (ev.type === 'compositionend') {
        composing = false;
        onChange(ev.text);
      }
    }
    assert.equal(committed, '你');
  });

  it('IME Enter (keyCode 229) must not submit', () => {
    const enterIme = { key: 'Enter', keyCode: 229, isComposing: true };
    const enterReal = { key: 'Enter', keyCode: 13 };
    let submitted = 0;
    const handle = (e) => {
      if (isImeComposing(e)) return;
      if (e.key === 'Enter') submitted += 1;
    };
    handle(enterIme);
    assert.equal(submitted, 0);
    handle(enterReal);
    assert.equal(submitted, 1);
  });
});
