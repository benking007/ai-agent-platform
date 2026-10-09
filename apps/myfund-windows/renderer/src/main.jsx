import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App.jsx';
import { I18nProvider } from './lib/i18n.js';
import './styles/tokens.css';
import './styles/components.css';
import './styles/prose.css';
import './desktop/desktop.css';
import DesktopChrome from './desktop/DesktopChrome.jsx';
import { initializeDesktop } from './desktop/bootstrap.js';

await initializeDesktop();

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <I18nProvider>
      <DesktopChrome />
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </I18nProvider>
  </React.StrictMode>,
);
