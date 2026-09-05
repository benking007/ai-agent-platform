export function shouldOpenMenuUp(triggerRect, menuHeight, viewportHeight) {
  return viewportHeight - triggerRect.bottom < menuHeight;
}
