const HEX_COLOR = /^#[0-9a-f]{6}$/i;

function rgb(hex) {
  return [1, 3, 5].map((offset) => Number.parseInt(hex.slice(offset, offset + 2), 16));
}

function luminance(channels) {
  const linear = channels.map((value) => {
    const channel = value / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722;
}

function contrast(channels, background) {
  const a = luminance(channels);
  const b = luminance(background);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

function toHex(channels) {
  return `#${channels.map((value) => Math.round(value).toString(16).padStart(2, '0')).join('')}`.toUpperCase();
}

/** Keep the bot hue, adjusting only as far as needed for readable inline links.
 * The assistant bubble is the lowest-contrast text surface in each theme.
 */
export function botLinkColor(color, dark = false) {
  const source = rgb(HEX_COLOR.test(String(color)) ? color : '#3B82F6');
  const background = rgb(dark ? '#22262D' : '#F1F1F1');
  if (contrast(source, background) >= 4.5) return toHex(source);
  const target = dark ? 255 : 0;
  // Mixing toward white/black preserves hue, unlike substituting a global blue.
  for (let percent = 1; percent <= 100; percent += 1) {
    const adjusted = source.map((value) => Math.round(value + (target - value) * percent / 100));
    if (contrast(adjusted, background) >= 4.5) return toHex(adjusted);
  }
  return dark ? '#FFFFFF' : '#000000';
}
