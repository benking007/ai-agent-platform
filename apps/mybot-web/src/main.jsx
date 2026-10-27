import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App.jsx';
import './styles.css';
import './styles/share-dialog.css';

async function boot() {
  if (import.meta.env.DEV) {
    const { installDemoSession } = await import('./lib/demoSession.js');
    installDemoSession();
  }
  createRoot(document.getElementById('root')).render(
    <StrictMode>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </StrictMode>,
  );
}

boot();
