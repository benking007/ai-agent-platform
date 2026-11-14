import * as Device from 'expo-device';
import * as Notifications from 'expo-notifications';
import { Platform } from 'react-native';

import { api } from './api';
import { EAS_PROJECT_ID } from './config';
import { getPushToken, setPushToken } from './session';

export const PUSH_SUPPORTED = Platform.OS === 'ios' || Platform.OS === 'android';

export type PushOutcome = 'registered' | 'denied' | 'unsupported' | 'unconfigured';

if (PUSH_SUPPORTED) {
  Notifications.setNotificationHandler({
    handleNotification: async () => ({
      shouldPlaySound: false,
      shouldSetBadge: false,
      shouldShowBanner: true,
      shouldShowList: true,
    }),
  });
}

/** Asks for permission, fetches the Expo push token and registers it with InvstBot. */
export async function enablePush(): Promise<PushOutcome> {
  if (!PUSH_SUPPORTED || !Device.isDevice) return 'unsupported';
  if (!EAS_PROJECT_ID) return 'unconfigured';
  if (Platform.OS === 'android') {
    await Notifications.setNotificationChannelAsync('default', {
      name: 'InvstBot',
      importance: Notifications.AndroidImportance.DEFAULT,
    });
  }
  let { status } = await Notifications.getPermissionsAsync();
  if (status !== 'granted') status = (await Notifications.requestPermissionsAsync()).status;
  if (status !== 'granted') return 'denied';
  const { data: token } = await Notifications.getExpoPushTokenAsync({ projectId: EAS_PROJECT_ID });
  await api.registerDevice(token, Platform.OS);
  await setPushToken(token);
  return 'registered';
}

/** Called on sign-out so the next account on this phone does not get our pushes. */
export async function disablePush(): Promise<void> {
  const token = await getPushToken();
  if (!token) return;
  try {
    await api.unregisterDevice(token);
  } finally {
    await setPushToken('');
  }
}

export async function devicePushState(): Promise<{ token: string; registered: boolean }> {
  const token = await getPushToken();
  if (!token) return { token: '', registered: false };
  try {
    const state = await api.device(token);
    return { token, registered: state.registered };
  } catch {
    return { token, registered: false };
  }
}

/** Notification payload is the server allowlist: bot_id, run_id, status. */
export function botIdFromNotification(data: unknown): number | null {
  const id = Number((data as { bot_id?: unknown } | null)?.bot_id);
  return Number.isInteger(id) && id > 0 ? id : null;
}
