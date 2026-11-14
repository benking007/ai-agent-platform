import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';

import { onUnauthorized } from './api';
import { disablePush } from './push';
import { getToken, setToken } from './session';

type AuthState = {
  ready: boolean;
  signedIn: boolean;
  signIn: (token: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  const [signedIn, setSignedIn] = useState(false);

  useEffect(() => {
    getToken().then((token) => {
      setSignedIn(Boolean(token));
      setReady(true);
    });
  }, []);

  const signIn = useCallback(async (token: string) => {
    await setToken(token);
    setSignedIn(true);
  }, []);

  const signOut = useCallback(async () => {
    try {
      await disablePush();
    } catch {
      // The server forgets a stale device on the next DeviceNotRegistered.
    }
    await setToken('');
    setSignedIn(false);
  }, []);

  useEffect(
    () =>
      onUnauthorized(() => {
        setToken('').then(() => setSignedIn(false));
      }),
    [],
  );

  const value = useMemo(() => ({ ready, signedIn, signIn, signOut }), [ready, signedIn, signIn, signOut]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error('useAuth outside AuthProvider');
  return value;
}
