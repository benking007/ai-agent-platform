import { useTranslation } from '../../components/PreferencesProvider.jsx';
import {
  libraryAuthorInitial,
  libraryHoverUnavailable,
  libraryMetaLine,
  libraryTypeLabel,
} from '../../lib/libraryPresentation.js';

function Globe() {
  return (
    <svg className="library-hover-globe" width="14" height="14" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="8" />
      <path d="M4 12h16M12 4c2.4 2.6 2.4 13.4 0 16M12 4c-2.4 2.6-2.4 13.4 0 16" />
    </svg>
  );
}

export default function LibraryHoverCard({
  item,
  type,
  title,
  thumbUrl,
  thumbFailed,
  timeText,
  top,
  left,
}) {
  const { t } = useTranslation();
  const meta = libraryMetaLine(item, timeText);
  const initial = libraryAuthorInitial(item?.author);
  return (
    <div className="library-hover-card" style={{ top, left }} role="tooltip">
      {type === 'image' ? (
        <div className="library-hover-visual">
          {thumbUrl ? <img src={thumbUrl} alt="" /> : null}
          {!thumbUrl && thumbFailed ? <p className="library-hover-missing">{t('library.previewFailed')}</p> : null}
        </div>
      ) : null}
      <p className="library-hover-kicker">{libraryTypeLabel(type)}</p>
      <p className="library-hover-title">{title}</p>
      {libraryHoverUnavailable(type) ? <p className="library-hover-missing">{t('library.previewFailed')}</p> : null}
      {meta ? (
        <p className="library-hover-meta">
          {initial ? <span className="library-hover-avatar">{initial}</span> : null}
          <span>{meta}</span>
          {type === 'link' ? <Globe /> : null}
        </p>
      ) : null}
    </div>
  );
}
