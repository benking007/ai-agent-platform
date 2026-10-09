import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from '../lib/i18n.js';

/** 图片点击预览弹窗：遮罩铺满视口，支持 Esc、点击遮罩、关闭按钮三种关闭方式。 */
export default function ImagePreviewDialog({ src, alt, onClose }) {
  const { t } = useTranslation();
  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  if (!src) return null;
  return createPortal(
    <div
      className="chat-image-preview"
      role="dialog"
      aria-modal="true"
      aria-label={t('chat.imagePreview')}
      onClick={onClose}
    >
      <button
        type="button"
        className="chat-image-preview-close"
        aria-label={t('chat.imagePreviewClose')}
        onClick={(event) => {
          event.stopPropagation();
          onClose();
        }}
      >
        ×
      </button>
      <img
        className="chat-image-preview-img"
        src={src}
        alt={alt || t('chat.image')}
        onClick={(event) => event.stopPropagation()}
      />
    </div>,
    document.body,
  );
}
