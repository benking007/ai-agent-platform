import '../features/investment/styles.css';
import '../features/skills/styles.css';
import { featureDialogShell } from './FeatureDialogLoadingShell.jsx';

export { default as globalSearchLoadingShell } from './GlobalSearchLoadingShell.jsx';
export { default as settingsLoadingShell } from './SettingsLoadingShell.jsx';
export { default as investmentWatchlistLoadingShell } from '../features/investment/InvestmentWatchlistLoadingShell.jsx';
export { default as investmentPreferencesLoadingShell } from '../features/investment/InvestmentProfileLoadingShell.jsx';

/** Sized via features/skills/styles.css */
export const botSkillsLoadingShell = featureDialogShell({ className: 'bot-skills-dialog' });

