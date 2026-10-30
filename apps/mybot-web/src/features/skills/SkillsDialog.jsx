import { useMemo, useRef, useCallback } from 'react';
import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import SkillWorkbench from '../../../../shared/skills/SkillWorkbench.jsx';
import { botSkillsApi } from './api.js';
import './styles.css';
export default function SkillsDialog({ botId, themeStyle, onClose, onChanged }) {
  const { t } = useTranslation();
  const dirty = useRef(false);
  const changed = useCallback((value) => { dirty.current = value; }, []);
  const close = () => { if (!dirty.current || window.confirm(t('skills.unsaved'))) onClose(); };
  const api = useMemo(() => botSkillsApi(botId), [botId]);
  return <FeatureDialog title={t('skills.title')} className="bot-skills-dialog" wide style={themeStyle} onClose={close}>
    <SkillWorkbench key={botId} api={api} t={t} onChanged={onChanged} onDirtyChange={changed} />
  </FeatureDialog>;
}
