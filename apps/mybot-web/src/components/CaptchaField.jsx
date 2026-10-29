import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { authApi } from '../api.js';
import { useTranslation } from './PreferencesProvider.jsx';

function toCaptchaSrc(image) {
  if (image == null) return '';
  const value = String(image).trim();
  if (!value) return '';
  if (value.startsWith('data:')) return value;
  return `data:image/png;base64,${value}`;
}

const CaptchaField = forwardRef(function CaptchaField({ value, onChange, onRefresh, id = 'login-captcha' }, ref) {
  const { t } = useTranslation();
  const [captchaId, setCaptchaId] = useState('');
  const [src, setSrc] = useState('');
  const [loading, setLoading] = useState(false);
  const onChangeRef = useRef(onChange);
  const onRefreshRef = useRef(onRefresh);
  const aliveRef = useRef(true);

  useEffect(() => {
    onChangeRef.current = onChange;
    onRefreshRef.current = onRefresh;
  }, [onChange, onRefresh]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const data = await authApi.captcha();
      if (!aliveRef.current) return;
      const nextId = data?.captcha_id || '';
      setCaptchaId(nextId);
      setSrc(toCaptchaSrc(data?.captcha_image));
      onChangeRef.current?.('');
      onRefreshRef.current?.(nextId);
    } catch {
      if (!aliveRef.current) return;
      setCaptchaId('');
      setSrc('');
      onRefreshRef.current?.('');
    } finally {
      if (aliveRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useImperativeHandle(ref, () => ({
    refresh,
    getCaptchaId: () => captchaId,
  }), [refresh, captchaId]);

  return (
    <div className="captcha-row">
      {src ? (
        <img
          className="captcha-image"
          src={src}
          alt={t('captcha.alt')}
          title={t('captcha.refresh')}
          onClick={() => {
            if (!loading) refresh();
          }}
        />
      ) : (
        <button
          type="button"
          className="captcha-image captcha-placeholder"
          onClick={() => {
            if (!loading) refresh();
          }}
          disabled={loading}
        >
          {loading ? t('captcha.loading') : t('captcha.retry')}
        </button>
      )}
      <input
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        autoComplete="off"
        placeholder={t('captcha.placeholder')}
      />
    </div>
  );
});

export default CaptchaField;
