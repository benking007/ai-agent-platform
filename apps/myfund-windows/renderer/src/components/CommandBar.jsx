import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  chatApi,
  getToken,
  MODEL_OPTIONS,
  modelsApi,
  persistModel,
  readStoredModel,
} from '../api/client.js';
import { ensureTextSegment, removeSegment, serializeSegments, updateTextSegment } from '../data/templates.js';
import { isImeComposing, shouldPlaceCaretOnEditorClick, shouldResetEditableText } from '../lib/composerIme.js';
import { removeFactorSegment } from '../lib/factorComposer.js';
import { useTranslation } from '../lib/i18n.js';
import { shouldOpenMenuUp } from '../lib/menuPlacement.js';
import ImagePreviewDialog from './ImagePreviewDialog.jsx';
import { desktopModelLabel } from '../desktop/modelLabels.js';

// 与 .prompt-editor 的 max-height 保持一致：多行输入撑高的上限
const PROMPT_MAX_HEIGHT = 220;

function placeCaretEnd(el) {
  if (!el) return;
  const range = document.createRange();
  range.selectNodeContents(el);
  range.collapse(false);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

function PhotoIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect x="2.2" y="3.2" width="11.6" height="9.6" rx="2" stroke="currentColor" strokeWidth="1.4" />
      <path d="M3.4 11.2l2.6-2.7 1.7 1.7 2.2-2.4 2.7 3.4" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" />
      <circle cx="6" cy="6.2" r="1" fill="currentColor" />
    </svg>
  );
}

function FolderIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M2.4 5.2V4.2A1.2 1.2 0 013.6 3h2.3l1.2 1.4h5.3A1.2 1.2 0 0113.6 5.6v6.2A1.2 1.2 0 0112.4 13H3.6A1.2 1.2 0 012.4 11.8V5.2z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
    </svg>
  );
}

function collectPasteFiles(clipboardData) {
  const out = [];
  const items = clipboardData?.items;
  if (items) {
    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      if (item.kind === 'file') {
        const file = item.getAsFile();
        if (file) out.push(file);
      }
    }
  }
  if (!out.length && clipboardData?.files?.length) {
    for (let i = 0; i < clipboardData.files.length; i += 1) {
      out.push(clipboardData.files[i]);
    }
  }
  return out;
}

function EditableText({
  value,
  segmentId,
  disabled,
  onChange,
  onSubmit,
  autoFocus,
  onPaste,
  inputRef,
  inputAriaControls,
  inputAriaActiveDescendant,
  inputAriaExpanded,
  onInputBlur,
  onInputFocus,
  onInputKeyDown,
}) {
  const ref = useRef(null);
  const composingRef = useRef(false);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (!shouldResetEditableText({
      composing: composingRef.current,
    })) return;
    const next = value || '';
    if (el.textContent !== next) {
      el.textContent = next;
      // 程序化写回（菜单选择/模板填充）后光标复位到段尾，避免跳到开头
      if (document.activeElement === el) placeCaretEnd(el);
    }
  }, [value]);

  useEffect(() => {
    if (!autoFocus || !ref.current) return;
    ref.current.focus();
    placeCaretEnd(ref.current);
  }, [autoFocus]);

  const commit = (el) => {
    onChange(el?.textContent || '');
  };

  return (
    <span
      ref={ref}
      className="prompt-text"
      contentEditable={!disabled}
      suppressContentEditableWarning
      data-editable="1"
      data-segment-id={segmentId}
      role="textbox"
      tabIndex={disabled ? -1 : 0}
      spellCheck={false}
      aria-controls={inputAriaControls}
      aria-expanded={inputAriaExpanded}
      aria-haspopup={inputAriaControls ? 'listbox' : undefined}
      aria-activedescendant={inputAriaActiveDescendant}
      onFocus={(event) => {
        if (inputRef) inputRef.current = event.currentTarget;
        onInputFocus?.(event);
      }}
      onBlur={onInputBlur}
      onCompositionStart={() => {
        composingRef.current = true;
      }}
      onCompositionEnd={(e) => {
        composingRef.current = false;
        commit(e.currentTarget);
      }}
      onInput={(e) => {
        if (isImeComposing(e) || composingRef.current) return;
        commit(e.currentTarget);
      }}
      onPaste={onPaste}
      onKeyDown={(e) => {
        if (isImeComposing(e)) return;
        onInputKeyDown?.(e);
        if (e.defaultPrevented) return;
        // Enter 提交；Shift+Enter 换行；Ctrl/Cmd+Enter 手动换行
        if (e.key !== 'Enter') return;
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          document.execCommand('insertLineBreak');
          return;
        }
        if (!e.shiftKey) {
          e.preventDefault();
          onSubmit();
        }
      }}
    />
  );
}

function ChipEditor({
  segments,
  onSegmentsChange,
  onSubmit,
  disabled,
  placeholder,
  focusNonce,
  focusTarget,
  onPaste,
  inputRef,
  inputAriaControls,
  inputAriaActiveDescendant,
  inputAriaExpanded,
  onInputBlur,
  onInputFocus,
  onInputKeyDown,
}) {
  const { t } = useTranslation();
  const rootRef = useRef(null);
  const safeSegments = ensureTextSegment(segments);
  const text = serializeSegments(safeSegments);
  const firstTextId = safeSegments.find((s) => s.type === 'text')?.id;

  useEffect(() => {
    if (!focusNonce) return;
    const root = rootRef.current;
    if (!root) return;
    const nodes = root.querySelectorAll('[data-editable="1"]');
    const target = focusTarget === 'last'
      ? nodes[nodes.length - 1]
      : ([...nodes].find((node) => node.dataset.segmentId === focusTarget) || nodes[0]);
    if (!target) return;
    if (inputRef) inputRef.current = target;
    target.focus();
    placeCaretEnd(target);
  }, [focusNonce, focusTarget, inputRef]);

  return (
    <div
      ref={rootRef}
      className="prompt-editor"
      onPaste={onPaste}
      onClick={(e) => {
        const root = rootRef.current;
        if (!root) return;
        const sel = window.getSelection();
        const hasDragSel = Boolean(
          sel && !sel.isCollapsed && root.contains(sel.anchorNode),
        );
        if (!shouldPlaceCaretOnEditorClick({
          targetIsRoot: e.target === root,
          hasNonCollapsedSelectionInRoot: hasDragSel,
        })) return;
        const nodes = root.querySelectorAll('[data-editable="1"]');
        const last = nodes[nodes.length - 1];
        if (!last) return;
        last.focus();
        if (sel && last.contains(sel.focusNode) && sel.isCollapsed) return;
        const caretRange = typeof document.caretRangeFromPoint === 'function'
          ? document.caretRangeFromPoint(e.clientX, e.clientY)
          : null;
        if (caretRange && last.contains(caretRange.startContainer)) {
          sel?.removeAllRanges();
          sel?.addRange(caretRange);
          return;
        }
        placeCaretEnd(last);
      }}
    >
      <span className={`prompt-placeholder${text ? ' is-hidden' : ''}`} aria-hidden={Boolean(text)}>
        {placeholder}
      </span>
      {safeSegments.map((seg) => (
        seg.type === 'chip' ? (
          <span
            key={seg.id}
            className={`var-chip${seg.kind === 'factor' ? ' factor-chip' : ''}`}
            contentEditable={false}
            data-testid={seg.kind === 'factor' ? `factor-chip-${seg.key}` : undefined}
          >
            <span className="var-chip-label">{seg.label}</span>
            <button
              type="button"
              className="var-chip-x"
              aria-label={t(seg.kind === 'factor' ? 'chat.deleteFactor' : 'chat.deleteVariable', { label: seg.label })}
              disabled={disabled}
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                onSegmentsChange(
                  seg.kind === 'factor'
                    ? removeFactorSegment(safeSegments, seg.id)
                    : removeSegment(safeSegments, seg.id),
                );
              }}
            >
              ×
            </button>
          </span>
        ) : (
          <EditableText
            key={seg.id}
            value={seg.value}
            segmentId={seg.id}
            disabled={disabled}
            autoFocus={false}
            onChange={(next) => onSegmentsChange(updateTextSegment(safeSegments, seg.id, next))}
            onSubmit={onSubmit}
            inputRef={inputRef}
            inputAriaControls={inputAriaControls}
            inputAriaActiveDescendant={inputAriaActiveDescendant}
            inputAriaExpanded={inputAriaExpanded}
            onInputBlur={onInputBlur}
            onInputFocus={onInputFocus}
            onInputKeyDown={onInputKeyDown}
          />
        )
      ))}
      {firstTextId ? null : (
        <EditableText
          key="t-fallback"
          value=""
          segmentId="t-tail"
          disabled={disabled}
          onChange={(next) => onSegmentsChange(ensureTextSegment([
            ...(safeSegments || []),
            { id: 't-tail', type: 'text', value: next },
          ]))}
          onSubmit={onSubmit}
          inputRef={inputRef}
          inputAriaControls={inputAriaControls}
          inputAriaActiveDescendant={inputAriaActiveDescendant}
          inputAriaExpanded={inputAriaExpanded}
          onInputBlur={onInputBlur}
          onInputFocus={onInputFocus}
          onInputKeyDown={onInputKeyDown}
        />
      )}
    </div>
  );
}

export function PromptPreview({ parts }) {
  if (!parts?.length) return null;
  return (
    <p className="template-prompt">
      {parts.map((p, i) => (
        p.type === 'var' ? (
          <span key={`v-${p.key}-${i}`} className="var-chip-static">{p.label}</span>
        ) : (
          <span key={`t-${i}`}>{p.value}</span>
        )
      ))}
    </p>
  );
}

function modelValue(option) {
  return option?.value ?? option?.id;
}

function isAutoModelKey(key) {
  return String(key || '').toLowerCase().includes('auto');
}

function normalizeModelOptions(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) throw new Error(translateLabel?.('chat.responseInvalid') || 'Invalid model response');
  const options = items
    .filter((item) => item
      && item.enabled !== false
      && item.enabled !== 0
      && item.enabled !== '0'
      && String(item.key || '').trim())
    .map((item) => {
      const key = String(item.key).trim();
      const isAuto = isAutoModelKey(key);
      return {
        id: key,
        value: key,
        label: String(item.name || (isAuto
          ? (translateLabel?.('chat.autoModel') || 'Auto')
          : key)),
        isAuto,
        sortOrder: Number(item.sort_order),
      };
    });
  if (!options.length) throw new Error(translateLabel?.('chat.noModel') || 'No model available');
  return options.sort((left, right) => (
    (Number.isFinite(left.sortOrder) ? left.sortOrder : 0)
      - (Number.isFinite(right.sortOrder) ? right.sortOrder : 0)
    || left.label.localeCompare(right.label)
  ));
}

function ModelPicker({ model, onChange, disabled, options = MODEL_OPTIONS }) {
  const { t, language } = useTranslation();
  const optionLabel = (option) => option?.isAuto ? t('chat.autoModel')
    : (typeof window !== 'undefined' && (window.myfundDesktop || window.myfundLocalQA)) ? desktopModelLabel(option, language) : option?.label;
  const [open, setOpen] = useState(false);
  const [menuPlacement, setMenuPlacement] = useState('down');
  const rootRef = useRef(null);
  const triggerRef = useRef(null);
  const menuRef = useRef(null);
  const current = options.find((option) => modelValue(option) === model) || {
    id: model,
    value: model,
    label: isAutoModelKey(model) ? t('chat.autoModel') : model,
    isAuto: isAutoModelKey(model),
  };

  useEffect(() => {
    if (!open) return undefined;
    const onDoc = (e) => {
      if (rootRef.current && !rootRef.current.contains(e.target)) setOpen(false);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') setOpen(false);
    };
    const onViewportChange = () => setOpen(false);
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    window.addEventListener('resize', onViewportChange);
    window.addEventListener('scroll', onViewportChange, true);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onViewportChange);
      window.removeEventListener('scroll', onViewportChange, true);
    };
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    const triggerRect = triggerRef.current?.getBoundingClientRect();
    const menuRect = menuRef.current?.getBoundingClientRect();
    if (!triggerRect || !menuRect) return;
    setMenuPlacement(shouldOpenMenuUp(triggerRect, menuRect.height, window.innerHeight) ? 'up' : 'down');
  }, [open, options]);

  return (
    <div className="command-bar-model" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="command-bar-badge command-bar-badge-btn"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${t('chat.model')}`}
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="command-bar-model-label">{optionLabel(current)}</span>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M2 3.5 L5 6.5 L8 3.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
        </svg>
      </button>
      {open ? (
        <ul
          ref={menuRef}
          className={`command-model-menu command-model-menu-${menuPlacement}`}
          role="listbox"
          aria-label={t('chat.model')}
        >
          {options.map((opt) => (
            <li key={modelValue(opt)}>
              <button
                type="button"
                role="option"
                aria-selected={modelValue(opt) === model}
                className={modelValue(opt) === model ? 'is-active' : ''}
                onClick={() => {
                  onChange(modelValue(opt));
                  setOpen(false);
                }}
              >
                {optionLabel(opt)}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function StopIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect x="4" y="4" width="8" height="8" rx="1.2" fill="currentColor" />
    </svg>
  );
}

function MoreIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      <circle cx="3" cy="8" r="1.25" />
      <circle cx="8" cy="8" r="1.25" />
      <circle cx="13" cy="8" r="1.25" />
    </svg>
  );
}

export default function CommandBar({
  value,
  onChange,
  onSubmit,
  disabled = false,
  placeholder,
  variant = 'hero',
  segments,
  onSegmentsChange,
  focusNonce = 0,
  focusTarget = 'first',
  inputRef,
  inputAriaControls,
  inputAriaActiveDescendant,
  inputAriaExpanded,
  onInputBlur,
  onInputFocus,
  onInputKeyDown,
  model: modelProp,
  onModelChange,
  running = false,
  onStop,
}) {
  const { t } = useTranslation();
  const [isNarrow, setIsNarrow] = useState(() => typeof window !== 'undefined' && window.matchMedia('(max-width: 640px)').matches);
  useEffect(() => {
    const mql = window.matchMedia('(max-width: 640px)');
    const onChange = () => setIsNarrow(mql.matches);
    mql.addEventListener('change', onChange);
    return () => mql.removeEventListener('change', onChange);
  }, []);
  const hint = isNarrow ? t('chat.placeholderMobile') : (placeholder || t('chat.placeholder'));
  const chipMode = Array.isArray(segments) && typeof onSegmentsChange === 'function';
  const plain = chipMode ? serializeSegments(segments) : String(value || '');
  const [innerModel, setInnerModel] = useState(readStoredModel);
  const [modelOptions, setModelOptions] = useState(MODEL_OPTIONS);
  const [menuOpen, setMenuOpen] = useState(false);
  const [attachments, setAttachments] = useState([]);
  const [uploading, setUploading] = useState(false);
  const [attachError, setAttachError] = useState('');
  const [imagePreview, setImagePreview] = useState(null);
  const menuRef = useRef(null);
  const imageInputRef = useRef(null);
  const fileInputRef = useRef(null);
  const textareaRef = useRef(null);
  const model = modelProp || innerModel;
  const setModel = (id) => {
    const next = persistModel(id);
    setInnerModel(next);
    if (typeof onModelChange === 'function') onModelChange(next);
  };

  const autoResizeTextarea = (el) => {
    if (!el) return;
    el.style.height = 'auto';
    // 空内容时 Chromium 的 scrollHeight 会残留旧值，直接归零交给 min-height 兜底
    const next = el.value.trim() === '' ? 0 : Math.min(el.scrollHeight, PROMPT_MAX_HEIGHT);
    el.style.height = `${next}px`;
  };

  // value 变化（输入/清空/外部重置）时同步输入框高度
  useEffect(() => {
    if (chipMode) return;
    autoResizeTextarea(textareaRef.current);
  }, [value, chipMode]);

  useEffect(() => {
    let cancelled = false;
    if (!getToken()) return undefined;

    modelsApi.list()
      .then((payload) => {
        if (!cancelled) setModelOptions(normalizeModelOptions(payload, t));
      })
      .catch(() => {
        if (!cancelled) setModelOptions(MODEL_OPTIONS);
      });

    return () => {
      cancelled = true;
    };
  }, [t]);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const onDoc = (e) => {
      if (menuRef.current && !menuRef.current.contains(e.target)) setMenuOpen(false);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuOpen]);

  const addFiles = async (fileList, kindHint) => {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length || disabled) return;
    setAttachError('');
    setUploading(true);
    try {
      for (const file of files) {
        const kind = file.type.startsWith('image/') ? 'image' : (kindHint || 'file');
        const previewUrl = kind === 'image' ? URL.createObjectURL(file) : '';
        const tempId = `tmp-${Date.now()}-${Math.random().toString(16).slice(2)}`;
        setAttachments((prev) => [
          ...prev,
          { tempId, kind, name: file.name, previewUrl, uploading: true },
        ]);
        try {
          const res = await chatApi.upload(file);
          setAttachments((prev) => prev.map((a) => (
            a.tempId === tempId
              ? {
                ...a,
                id: res.id,
                kind: res.kind || kind,
                name: res.filename || file.name,
                uploading: false,
              }
              : a
          )));
        } catch (err) {
          setAttachments((prev) => prev.filter((a) => a.tempId !== tempId));
          if (previewUrl) URL.revokeObjectURL(previewUrl);
          setAttachError(err?.message || t('common.operationFailed'));
        }
      }
    } finally {
      setUploading(false);
    }
  };

  const onPaste = (e) => {
    const files = collectPasteFiles(e.clipboardData);
    if (files.length) {
      e.preventDefault();
      addFiles(files, files.every((f) => f.type.startsWith('image/')) ? 'image' : 'file');
      return;
    }
    // 纯文本粘贴：剥离富文本格式（字体/颜色/图片等一律丢弃），只保留 text/plain
    const text = e.clipboardData?.getData('text/plain') ?? '';
    if (!text) return;
    e.preventDefault();
    const el = e.currentTarget;
    if (el && el.tagName === 'INPUT') {
      // 原生 input：在光标处插入纯文本
      const start = el.selectionStart ?? el.value.length;
      const end = el.selectionEnd ?? el.value.length;
      const next = el.value.slice(0, start) + text + el.value.slice(end);
      onChange(next);
      // 光标移动到插入后位置
      requestAnimationFrame(() => {
        try {
          el.setSelectionRange(start + text.length, start + text.length);
        } catch (_) {
          /* 忽略 */
        }
      });
      return;
    }
    // contentEditable：光标处插入纯文本（execCommand 保留 IME/撤销栈语义）
    const sel = window.getSelection && window.getSelection();
    if (sel && sel.rangeCount && el.contains(sel.anchorNode)) {
      document.execCommand('insertText', false, text);
    } else {
      el.textContent = (el.textContent || '') + text;
      placeCaretEnd(el);
    }
    if (typeof onChange === 'function') onChange(el.textContent || '');
  };

  const removeAttach = (key) => {
    setAttachments((prev) => {
      const target = prev.find((a) => (a.id || a.tempId) === key);
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((a) => (a.id || a.tempId) !== key);
    });
  };

  const readyAtts = attachments.filter((a) => a.id && !a.uploading);
  const canSend = !disabled && !uploading && (plain.trim() || readyAtts.length);
  const showStop = Boolean(running && typeof onStop === 'function');
  const [isFocused, setIsFocused] = useState(false);
  const [delayedCompact, setDelayedCompact] = useState(true);
  const hasComposerContent = Boolean(plain.trim()) || attachments.length > 0;
  const overlayOpen = Boolean(menuOpen || inputAriaExpanded);
  const shouldCompact = variant === 'dock' && !isFocused && !hasComposerContent && !overlayOpen;
  const compact = variant === 'dock' && delayedCompact;

  useEffect(() => {
    if (!shouldCompact) {
      setDelayedCompact(false);
      return undefined;
    }
    const timer = setTimeout(() => {
      setDelayedCompact(true);
    }, 3000);
    return () => clearTimeout(timer);
  }, [shouldCompact]);

  const handleComposerFocus = () => setIsFocused(true);
  const handleComposerBlur = (event) => {
    if (event.currentTarget.contains(event.relatedTarget)) return;
    setIsFocused(false);
  };
  const handleInputFocus = (event) => {
    setIsFocused(true);
    onInputFocus?.(event);
  };
  const handleInputBlur = (event) => {
    onInputBlur?.(event);
  };

  const submit = () => {
    const text = plain.trim();
    if (!canSend) return;
    const payload = readyAtts.map((a) => ({
      id: a.id,
      kind: a.kind,
      name: a.name,
      previewUrl: a.previewUrl,
    }));
    onSubmit(text || (payload.length ? t('chat.viewAttachment') : ''), payload);
    attachments.forEach((a) => {
      if (a.previewUrl && !payload.some((p) => p.previewUrl === a.previewUrl)) {
        URL.revokeObjectURL(a.previewUrl);
      }
    });
    setAttachments([]);
    setAttachError('');
  };

  return (
    <div className="command-bar-attach-wrap">
      {attachments.length > 0 && (
        <div className="attach-chips" aria-label={t('chat.pendingAttachments')}>
          {attachments.map((a) => {
            const key = a.id || a.tempId;
            return (
              <div key={key} className={`attach-chip${a.uploading ? ' is-uploading' : ''}`}>
                {a.kind === 'image' && a.previewUrl ? (
                  <button
                    type="button"
                    className="attach-chip-thumb-btn"
                    aria-label={t('chat.imagePreview')}
                    onClick={() => setImagePreview({ src: a.previewUrl, alt: a.name || t('chat.image') })}
                  >
                    <img className="attach-chip-thumb" src={a.previewUrl} alt={a.name || t('chat.image')} />
                  </button>
                ) : (
                  <>
                    <span className="attach-chip-file" aria-hidden="true">📁</span>
                    {a.uploading ? (
                      <span className="attach-chip-name">{t('chat.uploading')}</span>
                    ) : (
                      <span className="attach-chip-name">{a.name || t('chat.attachment')}</span>
                    )}
                  </>
                )}
                <button
                  type="button"
                  className="attach-chip-x"
                  aria-label={t('chat.removeAttachment', { name: a.name || t('chat.attachment') })}
                  disabled={disabled}
                  onClick={() => removeAttach(key)}
                >
                  ×
                </button>
              </div>
            );
          })}
        </div>
      )}
      {attachError ? <div className="attach-error">{attachError}</div> : null}
      {imagePreview ? (
        <ImagePreviewDialog
          src={imagePreview.src}
          alt={imagePreview.alt}
          onClose={() => setImagePreview(null)}
        />
      ) : null}
      <div
        className={`command-bar command-bar-${variant}${chipMode ? ' command-bar-chips' : ''}${compact ? ' command-bar-compact' : ''}`}
        onFocus={handleComposerFocus}
        onBlur={handleComposerBlur}
      >
        <input
          ref={imageInputRef}
          type="file"
          accept="image/*"
          hidden
          onChange={(e) => {
            addFiles(e.target.files, 'image');
            e.target.value = '';
          }}
        />
        <input
          ref={fileInputRef}
          type="file"
          accept=".md,.txt,.csv,.tsv,.json,.pdf,.doc,.docx,.xls,.xlsx"
          hidden
          onChange={(e) => {
            addFiles(e.target.files, 'file');
            e.target.value = '';
          }}
        />
        <div className="command-bar-actions-slot" aria-hidden="true">
          <div className="command-bar-actions-slot-inner" />
        </div>
        <div className="command-bar-input-row">
          {chipMode ? (
            <ChipEditor
              segments={segments}
              onSegmentsChange={onSegmentsChange}
              onSubmit={submit}
              disabled={disabled}
              placeholder={hint}
              focusNonce={focusNonce}
              focusTarget={focusTarget}
              onPaste={onPaste}
              inputRef={inputRef}
              inputAriaControls={inputAriaControls}
              inputAriaActiveDescendant={inputAriaActiveDescendant}
              inputAriaExpanded={inputAriaExpanded}
              onInputBlur={handleInputBlur}
              onInputFocus={handleInputFocus}
              onInputKeyDown={onInputKeyDown}
            />
          ) : (
            <textarea
              ref={(node) => {
                textareaRef.current = node;
                if (inputRef) inputRef.current = node;
              }}
              className="command-bar-input"
              value={value}
              rows={1}
              onChange={(e) => onChange(e.target.value)}
              onInput={(e) => autoResizeTextarea(e.currentTarget)}
              onKeyDown={(e) => {
                if (isImeComposing(e)) return;
                if (typeof onInputKeyDown === 'function') onInputKeyDown(e);
                if (e.defaultPrevented) return;
                // Enter 提交；Shift+Enter 换行；Ctrl/Cmd+Enter 手动换行
                if (e.key !== 'Enter') return;
                if (e.ctrlKey || e.metaKey) {
                  e.preventDefault();
                  const el = e.currentTarget;
                  const start = el.selectionStart ?? el.value.length;
                  const end = el.selectionEnd ?? start;
                  const next = el.value.slice(0, start) + '\n' + el.value.slice(end);
                  onChange(next);
                  requestAnimationFrame(() => {
                    el.selectionStart = el.selectionEnd = start + 1;
                  });
                  return;
                }
                if (!e.shiftKey) {
                  e.preventDefault();
                  submit();
                }
              }}
              onPaste={onPaste}
              onBlur={handleInputBlur}
              onFocus={handleInputFocus}
              placeholder={hint}
              disabled={disabled}
              spellCheck={false}
              aria-controls={inputAriaControls}
              aria-expanded={inputAriaExpanded}
              aria-haspopup={inputAriaControls ? 'listbox' : undefined}
              aria-activedescendant={inputAriaActiveDescendant}
            />
          )}
        </div>
        <div className="command-bar-actions">
          <div className="command-bar-actions-leading">
            <button
              type="button"
              className="command-bar-plus"
              aria-label={t('chat.addAttachment')}
              disabled={disabled}
              onClick={() => {
                setMenuOpen(false);
                fileInputRef.current?.click();
              }}
            >
              <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M8 3.2v9.6M3.2 8h9.6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
              </svg>
            </button>
            <div className="command-bar-more-wrap" ref={menuRef}>
              <button
                type="button"
                className="command-bar-more"
                aria-label={t('nav.more')}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                disabled={disabled}
                onClick={() => setMenuOpen((v) => !v)}
              >
                <MoreIcon />
              </button>
              {menuOpen ? (
                <ul className="attach-menu" role="menu" aria-label={t('nav.more')}>
                  <li>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setMenuOpen(false);
                        imageInputRef.current?.click();
                      }}
                    >
                      <PhotoIcon />
                      {t('chat.image')}
                    </button>
                  </li>
                  <li>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setMenuOpen(false);
                        fileInputRef.current?.click();
                      }}
                    >
                      <FolderIcon />
                      {t('chat.file')}
                    </button>
                  </li>
                </ul>
              ) : null}
            </div>
          </div>
          <div className="command-bar-actions-trailing">
            <ModelPicker
              model={model}
              onChange={setModel}
              disabled={disabled}
              options={modelOptions}
            />
            <button
              type="button"
              className={showStop ? 'command-send command-send-stop' : 'command-send'}
              onClick={showStop ? onStop : submit}
              disabled={showStop ? false : !canSend}
              aria-label={showStop ? t('chat.stop') : t('chat.send')}
            >
              {showStop ? (
                <StopIcon />
              ) : (
                <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                  <path d="M8 12.5V3.5M8 3.5L3.5 8M8 3.5L12.5 8" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
