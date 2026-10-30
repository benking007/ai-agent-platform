/** Router params change before reset effects run: never paint/fetch another bot's call. */
export function peerForFocus(selection, botId) {
  if (!selection || !botId || String(selection.botId) !== String(botId)) return null;
  return selection.delivery || null;
}
