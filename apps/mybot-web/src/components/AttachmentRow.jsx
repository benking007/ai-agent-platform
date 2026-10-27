import { visibleImageSlots } from '../lib/messageAttachments.js';

export default function AttachmentRow({ images, files, onOpen, onRemove, removable = false }) {
  const slots = visibleImageSlots(images);
  const fileList = Array.isArray(files) ? files : [];
  if (!slots.length && !fileList.length) return null;
  return (
    <div className="attach-block">
      {slots.length ? (
        <div className="attach-row">
          {slots.map((slot) => {
            const item = slot.item || {};
            const label = slot.overlay ? `还有 ${slot.overlay} 张` : `预览${item.name || '图片'}`;
            return (
              <div className="attach-thumb" key={item.key || item.id || slot.index}>
                <button
                  type="button"
                  className="attach-thumb-open"
                  aria-label={label}
                  onClick={() => onOpen?.(slot.index)}
                >
                  {item.src ? <img src={item.src} alt={item.name || '图片'} /> : <span className="attach-thumb-pending" />}
                  {slot.overlay ? <span className="attach-thumb-more">+{slot.overlay}</span> : null}
                </button>
                {removable ? (
                  <button
                    type="button"
                    className="attach-thumb-remove"
                    aria-label={`移除${item.name || '图片'}`}
                    onClick={(event) => {
                      event.stopPropagation();
                      onRemove?.(item.key || item.id);
                    }}
                  >
                    ×
                  </button>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}
      {fileList.length ? (
        <ul className="attach-files">
          {fileList.map((file) => (
            <li key={file.key || file.id || file.name}>
              <span className="attach-file-name">{file.name}</span>
              {removable ? (
                <button
                  type="button"
                  className="attach-file-remove"
                  aria-label={`移除${file.name}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    onRemove?.(file.key || file.id);
                  }}
                >
                  ×
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
