import { useEffect, useRef, useState } from 'react';

export default function ImageGallery({ images, startIndex = 0, onClose }) {
  const list = Array.isArray(images) ? images.filter((item) => item?.src) : [];
  const [index, setIndex] = useState(() => {
    const start = Number(startIndex) || 0;
    if (!list.length) return 0;
    return Math.min(Math.max(0, start), list.length - 1);
  });
  const drag = useRef({ x: 0, active: false });
  const current = list[index] || list[0];

  useEffect(() => {
    function onKey(event) {
      if (event.key === 'Escape') onClose();
      if (event.key === 'ArrowRight') setIndex((value) => Math.min(list.length - 1, value + 1));
      if (event.key === 'ArrowLeft') setIndex((value) => Math.max(0, value - 1));
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [list.length, onClose]);

  if (!current) return null;

  function step(delta) {
    setIndex((value) => Math.min(list.length - 1, Math.max(0, value + delta)));
  }

  function onPointerDown(event) {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    drag.current = { x: event.clientX, active: true };
  }

  function onPointerUp(event) {
    if (!drag.current.active) return;
    const delta = event.clientX - drag.current.x;
    drag.current.active = false;
    if (delta > 48) step(-1);
    else if (delta < -48) step(1);
  }

  return (
    <div
      className="image-gallery"
      role="dialog"
      aria-modal="true"
      aria-label="图片预览"
      onClick={onClose}
    >
      <div className="image-gallery-tools" onClick={(event) => event.stopPropagation()}>
        <a
          className="image-gallery-download"
          href={current.src}
          download={current.name || 'image'}
          aria-label="下载"
        >
          下载
        </a>
        <button type="button" className="image-gallery-close" aria-label="关闭" onClick={onClose}>
          ×
        </button>
      </div>
      <div
        className="image-gallery-stage"
        onClick={(event) => event.stopPropagation()}
        onPointerDown={onPointerDown}
        onPointerUp={onPointerUp}
      >
        {list.length > 1 ? (
          <button type="button" className="image-gallery-nav prev" aria-label="上一张" onClick={() => step(-1)}>
            ‹
          </button>
        ) : null}
        <img src={current.src} alt={current.name || '图片'} />
        {list.length > 1 ? (
          <button type="button" className="image-gallery-nav next" aria-label="下一张" onClick={() => step(1)}>
            ›
          </button>
        ) : null}
      </div>
      {list.length > 1 ? (
        <div className="image-gallery-strip" onClick={(event) => event.stopPropagation()}>
          {list.map((image, imageIndex) => (
            <button
              key={`${image.id || image.name}-${imageIndex}`}
              type="button"
              className={imageIndex === index ? 'on' : undefined}
              aria-label={`第 ${imageIndex + 1} 张`}
              onClick={() => setIndex(imageIndex)}
            >
              <img src={image.src} alt="" />
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
