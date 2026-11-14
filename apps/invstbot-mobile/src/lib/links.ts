import * as WebBrowser from 'expo-web-browser';

import { WEB_ORIGIN } from './config';

const SHARE_PATH = /^\/micro-share\/[A-Za-z0-9_-]{1,256}$/;

/** Published MicroApps run on the web share page (read-only bridge), opened in an in-app browser. */
export function openSharePath(sharePath: string): void {
  if (!SHARE_PATH.test(sharePath)) return;
  WebBrowser.openBrowserAsync(`${WEB_ORIGIN}${sharePath}`);
}
