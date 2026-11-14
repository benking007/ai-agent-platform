import Constants from 'expo-constants';

type Extra = { apiBaseUrl?: string; webOrigin?: string; eas?: { projectId?: string } };

const extra = (Constants.expoConfig?.extra ?? {}) as Extra;

function trimSlash(value: string): string {
  return value.replace(/\/+$/, '');
}

/** EXPO_PUBLIC_* overrides app.json so a dev build can point at a staging API. */
export const API_BASE_URL = trimSlash(process.env.EXPO_PUBLIC_INVSTBOT_API_URL || extra.apiBaseUrl || 'https://invstbot.com');
export const WEB_ORIGIN = trimSlash(process.env.EXPO_PUBLIC_INVSTBOT_WEB_ORIGIN || extra.webOrigin || API_BASE_URL);
export const EAS_PROJECT_ID = process.env.EXPO_PUBLIC_EAS_PROJECT_ID || extra.eas?.projectId || '';
