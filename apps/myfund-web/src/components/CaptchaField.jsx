import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { authApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

function toCaptchaSrc(image) {
  if (image == null) return '';
  const value = String(image).trim();
  if (!value) return '';
  if (value.startsWith('data:')) return value;
  return `data:image/png;base64,${value}`;
}

const CaptchaField = forwardRef(function CaptchaField({ value, onChange, onRefresh, id = 'auth-captcha' }, ref) {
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
    <div className="auth-field">
      <label className="field-label" htmlFor={id}>
        {t('auth.captcha')}
      </label>
      <div className="auth-captcha">
        {src ? (
          <img
            className="auth-captcha-image"
            src={src}
            alt={t('auth.captchaAlt')}
            title={t('auth.captchaRefresh')}
            onClick={() => {
              if (!loading) refresh();
            }}
          />
        ) : (
          <button
            type="button"
            className="auth-captcha-image auth-captcha-placeholder"
            onClick={() => {
              if (!loading) refresh();
            }}
            disabled={loading}
          >
            {loading ? t('common.loading') : t('auth.captchaLoadFailed')}
          </button>
        )}
        <input
          id={id}
          className="input"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          autoComplete="off"
          placeholder={t('auth.captchaPlaceholder')}
        />
      </div>
    </div>
  );
});

export default CaptchaField;
