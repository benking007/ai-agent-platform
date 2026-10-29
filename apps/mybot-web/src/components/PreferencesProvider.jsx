import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { setActiveLanguage, translate } from '../lib/i18n.js';
import {
  applyDocumentLanguage,
  applyDocumentTheme,
  normalizeLanguage,
  normalizeThemePreference,
  readLanguage,
  readThemePreference,
  subscribeSystemTheme,
  writeLanguage,
  writeThemePreference,
} from '../lib/preferences.js';

const PreferencesContext = createContext(null);

export default function PreferencesProvider({ children }) {
  const [language, setLanguageState] = useState(readLanguage);
  const [themePreference, setThemeState] = useState(readThemePreference);
  setActiveLanguage(language);

  useEffect(() => {
    applyDocumentLanguage(language);
    writeLanguage(language);
  }, [language]);

  useEffect(() => {
    applyDocumentTheme(themePreference);
    writeThemePreference(themePreference);
    return subscribeSystemTheme(themePreference, () => {
      applyDocumentTheme('system');
    });
  }, [themePreference]);

  const setLanguage = useCallback((next) => {
    const value = normalizeLanguage(next);
    setActiveLanguage(value);
    writeLanguage(value);
    applyDocumentLanguage(value);
    setLanguageState(value);
  }, []);

  const setThemePreference = useCallback((next) => {
    const value = normalizeThemePreference(next);
    writeThemePreference(value);
    applyDocumentTheme(value);
    setThemeState(value);
  }, []);

  const value = useMemo(() => ({
    language,
    themePreference,
    setLanguage,
    setThemePreference,
    t: (key, values) => translate(key, values, language),
  }), [language, themePreference, setLanguage, setThemePreference]);

  return (
    <PreferencesContext.Provider value={value}>
      {children}
    </PreferencesContext.Provider>
  );
}

export function usePreferences() {
  const context = useContext(PreferencesContext);
  if (context) return context;
  const language = readLanguage();
  return {
    language,
    themePreference: readThemePreference(),
    setLanguage() {},
    setThemePreference() {},
    t: (key, values) => translate(key, values, language),
  };
}

export function useTranslation() {
  const { t, language } = usePreferences();
  return { t, language };
}
