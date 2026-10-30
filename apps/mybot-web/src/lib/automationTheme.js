import { inkOnColor, resolveIcon } from './botIcon.js';
import { botLinkColor } from './botTheme.js';

/** Portalled task editors retain their bot's colors; account settings don't. */
export function automationTheme(bot) {
  if (!bot) return undefined;
  const color = resolveIcon(bot).color;
  return {
    '--primary': color,
    '--on-primary': inkOnColor(color),
    '--primary-soft': `color-mix(in srgb, ${color} 12%, var(--surface))`,
    '--primary-lighter': `color-mix(in srgb, ${color} 50%, var(--surface))`,
    '--accent': color,
    '--on-accent': inkOnColor(color),
    '--accent-soft': `color-mix(in srgb, ${color} 12%, var(--surface))`,
    '--bot-link-light': botLinkColor(color),
    '--bot-link-dark': botLinkColor(color, true),
  };
}
