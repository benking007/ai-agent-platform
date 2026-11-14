import { router } from 'expo-router';
import { FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';

import { colors, ui } from '../../components/theme';
import { api, type Bot } from '../../lib/api';
import { useLoad } from '../../lib/useLoad';

export default function BotListScreen() {
  const { data, error, refreshing, reload } = useLoad(async () => (await api.bots()).bots);

  return (
    <FlatList
      style={ui.screen}
      data={data ?? []}
      keyExtractor={(bot) => String(bot.id)}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => reload(true)} />}
      ListHeaderComponent={error ? <Text style={[ui.error, styles.pad]}>{error}</Text> : undefined}
      ListEmptyComponent={
        data ? <Text style={ui.empty}>还没有 Bot。请先在 InvstBot 网页版创建一个理财 Bot，回来就能在这里聊天。</Text> : undefined
      }
      renderItem={({ item }) => <BotRow bot={item} />}
      contentContainerStyle={{ paddingBottom: 24 }}
    />
  );
}

function BotRow({ bot }: { bot: Bot }) {
  const initial = (bot.name || '?').trim().slice(0, 1).toUpperCase();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={`打开 ${bot.name}`}
      onPress={() => router.push({ pathname: '/bot/[id]', params: { id: String(bot.id), name: bot.name } })}
      style={({ pressed }) => [ui.card, styles.row, pressed && { opacity: 0.85 }]}
    >
      <View style={styles.avatar}>
        <Text style={styles.avatarText}>{initial}</Text>
      </View>
      <View style={{ flex: 1 }}>
        <Text style={ui.title} numberOfLines={1}>
          {bot.name}
          {bot.enabled === false ? <Text style={ui.muted}>  已停用</Text> : null}
        </Text>
        <Text style={[ui.muted, { marginTop: 3 }]} numberOfLines={2}>
          {bot.latest_reply || bot.persona || '点开开始对话'}
        </Text>
      </View>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  pad: { paddingHorizontal: 16 },
  row: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  avatar: { width: 42, height: 42, borderRadius: 21, backgroundColor: '#EAF1FD', alignItems: 'center', justifyContent: 'center' },
  avatarText: { color: colors.brand, fontWeight: '700', fontSize: 17 },
});
