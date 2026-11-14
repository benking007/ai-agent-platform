import * as SecureStore from 'expo-secure-store';
import { Platform } from 'react-native';

const TOKEN_KEY = 'invstbot_token';
const PUSH_KEY = 'invstbot_push_token';

async function read(key: string): Promise<string> {
  if (Platform.OS === 'web') {
    try {
      return globalThis.localStorage?.getItem(key) || '';
    } catch {
      return '';
    }
  }
  return (await SecureStore.getItemAsync(key)) || '';
}

async function write(key: string, value: string): Promise<void> {
  if (Platform.OS === 'web') {
    try {
      if (value) globalThis.localStorage?.setItem(key, value);
      else globalThis.localStorage?.removeItem(key);
    } catch {
      // Private browsing: the session simply does not survive a reload.
    }
    return;
  }
  if (value) await SecureStore.setItemAsync(key, value);
  else await SecureStore.deleteItemAsync(key);
}

let cached: string | null = null;

export async function getToken(): Promise<string> {
  if (cached === null) cached = await read(TOKEN_KEY);
  return cached;
}

export async function setToken(token: string): Promise<void> {
  cached = token || '';
  await write(TOKEN_KEY, cached);
}

export const getPushToken = () => read(PUSH_KEY);
export const setPushToken = (token: string) => write(PUSH_KEY, token);
