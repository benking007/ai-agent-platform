import { useState } from 'react';
import { accountAvatarSrc } from '../lib/accountSettings.js';

export default function AccountAvatar({ profile, className = '' }) {
  const src = accountAvatarSrc(profile);
  const [failed, setFailed] = useState('');
  const text = Array.from(String(profile?.avatar_text || profile?.display_name || profile?.username || 'U')).slice(0, 2).join('').toLocaleUpperCase();
  return src && failed !== src
    ? <img className={`settings-avatar ${className}`} src={src} alt="" onError={() => setFailed(src)} />
    : <span className={`settings-avatar ${className}`} style={{ backgroundColor: profile?.avatar_color || '#111111' }} aria-hidden="true">{text}</span>;
}
