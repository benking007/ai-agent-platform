import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const dialog = readFileSync(new URL('../components/ImagePreviewDialog.jsx', import.meta.url), 'utf8');
const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
const commandBar = readFileSync(new URL('../components/CommandBar.jsx', import.meta.url), 'utf8');
const components = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');
const i18n = readFileSync(new URL('./i18n.js', import.meta.url), 'utf8');

describe('chat image preview dialog', () => {
  it('wraps sent message thumbnails in a clickable button', () => {
    assert.match(chatStream, /className="msg-attach-thumb-btn"/);
    assert.match(chatStream, /aria-label=\{t\('chat\.imagePreview'\)\}/);
    assert.match(chatStream, /setPreview\(\{ src/);
    assert.match(chatStream, /import ImagePreviewDialog from '\.\/ImagePreviewDialog\.jsx'/);
  });

  it('wraps pending composer attachments in a clickable button', () => {
    assert.match(commandBar, /className="attach-chip-thumb-btn"/);
    assert.match(commandBar, /setImagePreview\(\{ src: a\.previewUrl/);
    assert.match(commandBar, /import ImagePreviewDialog from '\.\/ImagePreviewDialog\.jsx'/);
  });

  it('renders the lightbox through a portal with escape support', () => {
    assert.match(dialog, /createPortal\(/);
    assert.match(dialog, /event\.key === 'Escape'/);
    assert.match(dialog, /className="chat-image-preview"/);
    assert.match(dialog, /onClick=\{onClose\}/);
    assert.match(dialog, /role="dialog"/);
  });

  it('styles the overlay above existing chat surfaces', () => {
    assert.match(components, /\.chat-image-preview\s*\{[^}]*position:\s*fixed/);
    assert.match(components, /\.chat-image-preview\s*\{[^}]*z-index:\s*130/);
    assert.match(components, /\.chat-image-preview-close\s*\{[^}]*position:\s*absolute/);
    assert.match(components, /\.msg-attach-thumb-btn\s*\{[^}]*cursor:\s*zoom-in/);
    assert.match(components, /\.attach-chip-thumb-btn\s*\{[^}]*cursor:\s*zoom-in/);
  });

  it('ships zh and en labels for the preview controls', () => {
    assert.equal((i18n.match(/'chat\.imagePreview':/g) || []).length, 2);
    assert.equal((i18n.match(/'chat\.imagePreviewClose':/g) || []).length, 2);
  });
});
