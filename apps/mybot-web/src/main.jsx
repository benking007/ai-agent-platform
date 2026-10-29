import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App.jsx';
import PreferencesProvider from './components/PreferencesProvider.jsx';
import { applyDocumentLanguage, applyDocumentTheme, readLanguage, readThemePreference } from './lib/preferences.js';
import './styles.css';
import './styles/share-dialog.css';

applyDocumentTheme(readThemePreference());
applyDocumentLanguage(readLanguage());

async function boot() {
  if (import.meta.env.DEV) {
    const { installDemoSession } = await import('./lib/demoSession.js');
    installDemoSession();
  }
  createRoot(document.getElementById('root')).render(
    <StrictMode>
      <BrowserRouter>
        <PreferencesProvider>
          <App />
        </PreferencesProvider>
      </BrowserRouter>
    </StrictMode>,
  );
}

boot();
