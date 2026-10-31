import './styles.css';
import { filterOfficialSkills } from './utils.js';

export default function OfficialSkillCatalog({
  items,
  query,
  onQuery,
  selected,
  onSelect,
  busy,
  notice,
  error,
  onCheck,
  t,
}) {
  const rows = Array.isArray(items) ? items : [];
  const visible = filterOfficialSkills(rows, query);
  const openCount = rows.filter((row) => !row.bot_blocked).length;
  const blockedCount = rows.length - openCount;
  return (
    <div className="official-skill-catalog">
      <p className="skill-intro">{t('skills.officialIntro')}</p>
      {items === null ? <p role="status">{t('skills.loading')}</p> : (
        <>
          <p className="skill-package-hint">{t('skills.officialSummary', { open: openCount, blocked: blockedCount })}</p>
          <label className="skill-bot-search">
            {t('skills.officialSearch')}
            <input
              type="search"
              value={query}
              maxLength={100}
              onChange={(event) => onQuery(event.target.value)}
            />
          </label>
          {!rows.length ? <p>{t('skills.officialEmpty')}</p> : !visible.length ? <p>{t('skills.officialNoMatch')}</p> : (
            <div className="official-skill-list" role="listbox" aria-label={t('skills.officialSearch')}>
              {visible.map((row) => (
                <button
                  type="button"
                  key={row.name}
                  role="option"
                  aria-selected={selected === row.name}
                  aria-current={selected === row.name ? 'true' : undefined}
                  onClick={() => onSelect(row.name)}
                >
                  <strong>{row.name}</strong>
                  <span className="skill-status">{t('skills.officialBadge')}</span>
                  <span className={`skill-status ${row.bot_blocked ? 'blocked' : 'passed'}`}>
                    {t(row.bot_blocked ? 'skills.officialBlocked' : 'skills.officialOpen')}
                  </span>
                  {row.has_scripts ? <span className="skill-status">{t('skills.officialScripts')}</span> : null}
                  {row.description ? <span className="official-skill-desc">{row.description}</span> : null}
                </button>
              ))}
            </div>
          )}
          <div className="skill-toolbar">
            <button className="btn-secondary" type="button" disabled={busy || !selected} onClick={onCheck}>
              {t('skills.officialCheck')}
            </button>
          </div>
          <small className="skill-package-hint">{t('skills.officialCheckHint')}</small>
        </>
      )}
      {error ? <p className="skill-error" role="alert">{error}</p> : null}
      {notice ? <p className="skill-notice" role="status">{notice}</p> : null}
    </div>
  );
}
