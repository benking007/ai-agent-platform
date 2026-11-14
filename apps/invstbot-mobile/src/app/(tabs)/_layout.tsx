import { Tabs } from 'expo-router/js-tabs';
import { Text } from 'react-native';

import { colors } from '../../components/theme';

const ICONS: Record<string, string> = { index: '💬', watchlist: '📈', routines: '⏰', 'micro-apps': '🧩', settings: '⚙️' };

export default function TabsLayout() {
  return (
    <Tabs
      screenOptions={({ route }) => ({
        tabBarActiveTintColor: colors.brand,
        tabBarInactiveTintColor: colors.muted,
        headerTitleStyle: { fontWeight: '700' },
        tabBarIcon: ({ focused }) => <Text style={{ fontSize: 18, opacity: focused ? 1 : 0.55 }}>{ICONS[route.name] || '•'}</Text>,
      })}
    >
      <Tabs.Screen name="index" options={{ title: '对话', headerTitle: 'InvstBot' }} />
      <Tabs.Screen name="watchlist" options={{ title: '自选' }} />
      <Tabs.Screen name="routines" options={{ title: '例行任务' }} />
      <Tabs.Screen name="micro-apps" options={{ title: '微投研' }} />
      <Tabs.Screen name="settings" options={{ title: '设置' }} />
    </Tabs>
  );
}
