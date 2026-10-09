import { useEffect, useState } from 'react';
import { artifactsApi } from '../api/client.js';
import {
  clampHtmlPreviewHeight,
  friendlyArtifactErrorKey,
  HTML_PREVIEW_MAX_HEIGHT,
  HTML_PREVIEW_MIN_HEIGHT,
} from '../lib/artifactsLayout.js';
import { useTranslation } from '../lib/i18n.js';

/**
 * 鉴权 fetch → Blob URL → iframe。失败只展示错误文案，不回落源码。
 * 产物页与运行详情共用；高度夹取可通过 minHeight/maxHeight 适配容器。
 */
export default function HtmlArtifactPreview({
  path,
  title,
  className = 'art-preview-html',
  emptyClassName = 'art-preview-empty',
  errorClassName = 'art-preview-empty art-preview-error',
  minHeight = HTML_PREVIEW_MIN_HEIGHT,
  maxHeight = HTML_PREVIEW_MAX_HEIGHT,
  fallbackKey = 'artifacts.loadFailed',
}) {
  const { t } = useTranslation();
  const [src, setSrc] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    let objectUrl = '';
    const controller = new AbortController();
    setLoading(true);
    setError('');
    setSrc('');
    if (!path) {
      setError(t(fallbackKey));
      setLoading(false);
      return undefined;
    }
    artifactsApi.fetchBlob(path, { signal: controller.signal })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        if (cancelled) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        setSrc(objectUrl);
      })
      .catch((err) => {
        if (!cancelled) setError(t(friendlyArtifactErrorKey(err, { fallback: fallbackKey })));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [path, t, fallbackKey]);

  if (loading) return <div className={emptyClassName}>{t('artifacts.loading')}</div>;
  if (error) return <div className={errorClassName}>{error}</div>;
  if (!src) return <div className={errorClassName}>{t(fallbackKey)}</div>;

  return (
    <iframe
      className={className}
      sandbox="allow-same-origin"
      src={src}
      title={title || path}
      onLoad={(e) => {
        try {
          const doc = e.currentTarget.contentDocument;
          if (!doc) return;
          const text = String(doc.body?.innerText || '').trim();
          if (text.startsWith('{') && /"detail"\s*:/.test(text)) {
            setError(t(friendlyArtifactErrorKey({ message: text }, { fallback: fallbackKey })));
            setSrc('');
            return;
          }
          if (doc.body) {
            e.currentTarget.style.height = `${clampHtmlPreviewHeight(
              doc.body.scrollHeight,
              minHeight,
              maxHeight,
            )}px`;
          }
        } catch {
          /* cross-origin 兜底：保持 CSS min-height */
        }
      }}
    />
  );
}
