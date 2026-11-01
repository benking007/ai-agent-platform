import '../features/investment/styles.css';
import '../features/skills/styles.css';
import { featureDialogShell } from './FeatureDialogLoadingShell.jsx';

export { default as globalSearchLoadingShell } from './GlobalSearchLoadingShell.jsx';
export { default as settingsLoadingShell } from './SettingsLoadingShell.jsx';

/** Sized via investment/styles.css — do not pass wide (avoids feature-dialog-wide 1360px). */
export const investmentWatchlistLoadingShell = featureDialogShell({ className: 'investment-watchlist-dialog' });
export const investmentPreferencesLoadingShell = featureDialogShell({ className: 'investment-profile-dialog' });

/** Sized via features/skills/styles.css */
export const botSkillsLoadingShell = featureDialogShell({ className: 'bot-skills-dialog' });
