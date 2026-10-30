import { useCallback, useEffect, useState } from 'react';
import { usePreferences } from '../../../components/PreferencesProvider.jsx';
import { readLanguage } from '../../../lib/preferences.js';
import { dictionaries } from './copy.js';
export { dictionaries };
export function translate(key, values = {}, language = readLanguage()) {
  const copy = dictionaries[language]?.[key] ?? dictionaries.zh[key] ?? key;
  return String(copy).replace(/\{([\w-]+)\}/g, (_, name) => values[name] == null ? `{${name}}` : String(values[name]));
}
export function useTranslation() {
  const { language } = usePreferences();
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme || 'light');
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(document.documentElement.dataset.theme || 'light'));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    return () => observer.disconnect();
  }, []);
  const t = useCallback((key, values) => translate(key, values, language), [language]);
  return { t, language, theme };
}
