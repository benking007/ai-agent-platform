import { ICON_COLORS, ICON_SHAPES, resolveIcon } from '../lib/botIcon.js';
import BotFace from './BotFace.jsx';
import { useTranslation } from './PreferencesProvider.jsx';

export default function IconPicker({ value, name, onChange }) {
  const { t } = useTranslation();
  const icon = resolveIcon({ icon: value, name });

  function pick(next) {
    onChange({ ...icon, ...next });
  }

  return (
    <div className="icon-picker">
      <div className="icon-picker-preview" data-gaze-root="">
        <BotFace icon={icon} name={name} size="lg" animated={false} />
        <span>{t('bot.pickerHint')}</span>
      </div>
      <div className="icon-picker-row" role="radiogroup" aria-label={t('bot.shape')}>
        {ICON_SHAPES.map((shape) => (
          <button
            key={shape.id}
            type="button"
            role="radio"
            aria-checked={icon.shape === shape.id}
            className={`icon-shape${icon.shape === shape.id ? ' on' : ''}`}
            data-gaze-root=""
            onClick={() => pick({ shape: shape.id })}
            title={t(`shape.${shape.id}`)}
          >
            <BotFace icon={{ ...icon, shape: shape.id }} name={name} size="sm" animated={false} />
            <span>{t(`shape.${shape.id}`)}</span>
          </button>
        ))}
      </div>
      <div className="icon-picker-row colors" role="radiogroup" aria-label={t('bot.color')}>
        {ICON_COLORS.map((color) => (
          <button
            key={color}
            type="button"
            role="radio"
            aria-checked={icon.color === color}
            className={`icon-swatch${icon.color === color ? ' on' : ''}`}
            style={{ background: color }}
            onClick={() => pick({ color })}
            aria-label={color}
          />
        ))}
      </div>
    </div>
  );
}
