import * as Notifications from 'expo-notifications';
import { router, Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { ActivityIndicator, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { colors } from '../components/theme';
import { AuthProvider, useAuth } from '../lib/auth';
import { botIdFromNotification, PUSH_SUPPORTED } from '../lib/push';

function NotificationRouter() {
  const { signedIn } = useAuth();
  useEffect(() => {
    if (!PUSH_SUPPORTED || !signedIn) return undefined;
    const open = (response: Notifications.NotificationResponse | null) => {
      const botId = botIdFromNotification(response?.notification.request.content.data);
      if (botId) router.push({ pathname: '/bot/[id]', params: { id: String(botId) } });
    };
    open(Notifications.getLastNotificationResponse());
    const sub = Notifications.addNotificationResponseReceivedListener(open);
    return () => sub.remove();
  }, [signedIn]);
  return null;
}

function RootStack() {
  const { ready, signedIn } = useAuth();
  if (!ready) {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: colors.bg }}>
        <ActivityIndicator color={colors.brand} />
      </View>
    );
  }
  return (
    <>
      <NotificationRouter />
      <Stack screenOptions={{ headerTintColor: colors.brand, contentStyle: { backgroundColor: colors.bg } }}>
        <Stack.Protected guard={signedIn}>
          <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
          <Stack.Screen name="bot/[id]" options={{ title: '对话', headerBackTitle: '返回' }} />
        </Stack.Protected>
        <Stack.Protected guard={!signedIn}>
          <Stack.Screen name="login" options={{ headerShown: false }} />
        </Stack.Protected>
      </Stack>
    </>
  );
}

export default function RootLayout() {
  return (
    <SafeAreaProvider>
      <AuthProvider>
        <StatusBar style="dark" />
        <RootStack />
      </AuthProvider>
    </SafeAreaProvider>
  );
}
