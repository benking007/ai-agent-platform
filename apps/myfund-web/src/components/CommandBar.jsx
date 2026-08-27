import { useEffect, useRef, useState } from 'react';
import { chatApi, MODEL_OPTIONS, persistModel, readStoredModel } from '../api/client.js';
import { ensureTextSegment, removeSegment, serializeSegments, updateTextSegment } from '../data/templates.js';
import { isImeComposing, shouldPlaceCaretOnEditorClick, shouldResetEditableText } from '../lib/composerIme.js';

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

function EditableText({ value, disabled, onChange, onSubmit, autoFocus, onPaste }) {
  const ref = useRef(null);
  const composingRef = useRef(false);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (!shouldResetEditableText({
      composing: composingRef.current,
      isActiveElement: document.activeElement === el,
    })) return;
    const next = value || '';
    if (el.textContent !== next) el.textContent = next;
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
      role="textbox"
      tabIndex={disabled ? -1 : 0}
      spellCheck={false}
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
        if (e.key === 'Enter' && !e.shiftKey) {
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
  onPaste,
}) {
  const rootRef = useRef(null);
  const safeSegments = ensureTextSegment(segments);
  const text = serializeSegments(safeSegments);
  const firstTextId = safeSegments.find((s) => s.type === 'text')?.id;

  useEffect(() => {
    if (!focusNonce) return;
    const root = rootRef.current;
    if (!root) return;
    const first = root.querySelector('[data-editable="1"]');
    if (!first) return;
    first.focus();
    placeCaretEnd(first);
  }, [focusNonce]);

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
          <span key={seg.id} className="var-chip" contentEditable={false}>
            <span className="var-chip-label">{seg.label}</span>
            <button
              type="button"
              className="var-chip-x"
              aria-label={`删除 ${seg.label}`}
              disabled={disabled}
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                onSegmentsChange(removeSegment(safeSegments, seg.id));
              }}
            >
              ×
            </button>
          </span>
        ) : (
          <EditableText
            key={seg.id}
            value={seg.value}
            disabled={disabled}
            autoFocus={false}
            onChange={(next) => onSegmentsChange(updateTextSegment(safeSegments, seg.id, next))}
            onSubmit={onSubmit}
          />
        )
      ))}
      {firstTextId ? null : (
        <EditableText
          key="t-fallback"
          value=""
          disabled={disabled}
          onChange={(next) => onSegmentsChange(ensureTextSegment([
            ...(safeSegments || []),
            { id: 't-tail', type: 'text', value: next },
          ]))}
          onSubmit={onSubmit}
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

function ModelPicker({ model, onChange, disabled }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const current = MODEL_OPTIONS.find((o) => o.id === model) || MODEL_OPTIONS[0];

  useEffect(() => {
    if (!open) return undefined;
    const onDoc = (e) => {
      if (rootRef.current && !rootRef.current.contains(e.target)) setOpen(false);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div className="command-bar-model" ref={rootRef}>
      <button
        type="button"
        className="command-bar-badge command-bar-badge-btn"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="选择模型"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
      >
        {current.label}
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M2 3.5 L5 6.5 L8 3.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
        </svg>
      </button>
      {open ? (
        <ul className="command-model-menu" role="listbox" aria-label="模型">
          {MODEL_OPTIONS.map((opt) => (
            <li key={opt.id}>
              <button
                type="button"
                role="option"
                aria-selected={opt.id === model}
                className={opt.id === model ? 'is-active' : ''}
                onClick={() => {
                  onChange(opt.id);
                  setOpen(false);
                }}
              >
                {opt.label}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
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
  model: modelProp,
  onModelChange,
}) {
  const hint = placeholder || (variant === 'dock' ? '回复新的指令…' : '问问股票、趋势或异动…');
  const chipMode = Array.isArray(segments) && typeof onSegmentsChange === 'function';
  const plain = chipMode ? serializeSegments(segments) : String(value || '');
  const [innerModel, setInnerModel] = useState(readStoredModel);
  const [menuOpen, setMenuOpen] = useState(false);
  const [attachments, setAttachments] = useState([]);
  const [uploading, setUploading] = useState(false);
  const [attachError, setAttachError] = useState('');
  const plusRef = useRef(null);
  const imageInputRef = useRef(null);
  const fileInputRef = useRef(null);
  const model = modelProp || innerModel;
  const setModel = (id) => {
    const next = persistModel(id);
    setInnerModel(next);
    if (typeof onModelChange === 'function') onModelChange(next);
  };

  useEffect(() => {
    if (!menuOpen) return undefined;
    const onDoc = (e) => {
      if (plusRef.current && !plusRef.current.contains(e.target)) setMenuOpen(false);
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
          setAttachError(err?.message || '上传失败');
        }
      }
    } finally {
      setUploading(false);
    }
  };

  const onPaste = (e) => {
    const files = collectPasteFiles(e.clipboardData);
    if (!files.length) return;
    e.preventDefault();
    addFiles(files, files.every((f) => f.type.startsWith('image/')) ? 'image' : 'file');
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

  const submit = () => {
    const text = plain.trim();
    if (!canSend) return;
    const payload = readyAtts.map((a) => ({
      id: a.id,
      kind: a.kind,
      name: a.name,
      previewUrl: a.previewUrl,
    }));
    onSubmit(text || (payload.length ? '请查看附件' : ''), payload);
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
        <div className="attach-chips" aria-label="待发送附件">
          {attachments.map((a) => {
            const key = a.id || a.tempId;
            return (
              <div key={key} className={`attach-chip${a.uploading ? ' is-uploading' : ''}`}>
                {a.kind === 'image' && a.previewUrl ? (
                  <img className="attach-chip-thumb" src={a.previewUrl} alt={a.name || '图片'} />
                ) : (
                  <>
                    <span className="attach-chip-file" aria-hidden="true">📁</span>
                    {a.uploading ? (
                      <span className="attach-chip-name">上传中…</span>
                    ) : (
                      <span className="attach-chip-name">{a.name || '附件'}</span>
                    )}
                  </>
                )}
                <button
                  type="button"
                  className="attach-chip-x"
                  aria-label={`删除 ${a.name || '附件'}`}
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
      <div className={`command-bar command-bar-${variant}${chipMode ? ' command-bar-chips' : ''}`}>
        <div className="command-bar-plus-wrap" ref={plusRef}>
          <button
            type="button"
            className="command-bar-plus"
            aria-label="添加附件"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            disabled={disabled}
            onClick={() => setMenuOpen((v) => !v)}
          >
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M8 3.2v9.6M3.2 8h9.6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
          </button>
          {menuOpen ? (
            <ul className="attach-menu" role="menu" aria-label="添加附件">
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
                  图片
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
                  文件
                </button>
              </li>
            </ul>
          ) : null}
        </div>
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
          hidden
          onChange={(e) => {
            addFiles(e.target.files, 'file');
            e.target.value = '';
          }}
        />
        {chipMode ? (
          <ChipEditor
            segments={segments}
            onSegmentsChange={onSegmentsChange}
            onSubmit={submit}
            disabled={disabled}
            placeholder={hint}
            focusNonce={focusNonce}
            onPaste={onPaste}
          />
        ) : (
          <input
            className="command-bar-input"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={(e) => {
              if (isImeComposing(e)) return;
              if (e.key === 'Enter') submit();
            }}
            onPaste={onPaste}
            placeholder={hint}
            disabled={disabled}
            spellCheck={false}
          />
        )}
        <ModelPicker model={model} onChange={setModel} disabled={disabled} />
        <button
          type="button"
          className="command-send"
          onClick={submit}
          disabled={!canSend}
          aria-label="发送"
        >
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
            <path d="M8 12.5V3.5M8 3.5L3.5 8M8 3.5L12.5 8" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      </div>
    </div>
  );
}
