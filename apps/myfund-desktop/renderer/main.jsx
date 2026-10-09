import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from '../../myfund-web/src/App.jsx';
import { I18nProvider } from '../../myfund-web/src/lib/i18n.js';
import '../../myfund-web/src/styles/tokens.css';
import '../../myfund-web/src/styles/components.css';
import '../../myfund-web/src/styles/prose.css';
import '../../myfund-web/src/desktop/desktop.css';
import DesktopChrome from '../../myfund-web/src/desktop/DesktopChrome.jsx';
import { initializeDesktop } from '../../myfund-web/src/desktop/bootstrap.js';

await initializeDesktop();
ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <I18nProvider>
      <DesktopChrome />
      <BrowserRouter><App /></BrowserRouter>
    </I18nProvider>
  </React.StrictMode>,
);
