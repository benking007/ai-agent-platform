import { router } from 'expo-router';
import { useState } from 'react';
import { Alert, Platform, RefreshControl, ScrollView, StyleSheet, Switch, Text, View } from 'react-native';

import { Button } from '../../components/Button';
import { colors, ui } from '../../components/theme';
import { api, type Bot, type Schedule } from '../../lib/api';
import { scheduleLabel } from '../../lib/format';
import { useLoad } from '../../lib/useLoad';

type Group = { bot: Bot; items: Schedule[] };

async function loadRoutines(): Promise<Group[]> {
  const { bots } = await api.bots();
  const groups = await Promise.all(
    bots.map(async (bot) => ({ bot, items: (await api.schedules(bot.id).catch(() => ({ items: [] }))).items })),
  );
  return groups.filter((group) => group.items.length > 0);
}

function confirm(title: string, message: string): Promise<boolean> {
  if (Platform.OS === 'web') return Promise.resolve(globalThis.confirm?.(`${title}\n${message}`) ?? true);
  return new Promise((resolve) =>
    Alert.alert(title, message, [
      { text: '取消', style: 'cancel', onPress: () => resolve(false) },
      { text: '确定', onPress: () => resolve(true) },
    ]),
  );
}

export default function RoutinesScreen() {
  const { data, setData, error, refreshing, reload } = useLoad(loadRoutines);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');

  const patchItem = (botId: number, taskId: number, patch: Partial<Schedule>) =>
    setData((groups) =>
      (groups ?? []).map((group) =>
        group.bot.id !== botId
          ? group
          : { ...group, items: group.items.map((item) => (item.id === taskId ? { ...item, ...patch } : item)) },
      ),
    );

  const toggle = async (bot: Bot, item: Schedule, enabled: boolean) => {
    setBusy(`t${item.id}`);
    setNotice('');
    patchItem(bot.id, item.id, { enabled });
    try {
      await api.setScheduleEnabled(bot.id, item.id, enabled);
    } catch (err) {
      patchItem(bot.id, item.id, { enabled: !enabled });
      setNotice((err as Error).message);
    } finally {
      setBusy('');
    }
  };

  const test = async (bot: Bot, item: Schedule) => {
    if (!(await confirm('立即测试运行', `「${item.name}」会马上跑一次，结果出现在 ${bot.name} 的对话里。`))) return;
    setBusy(`r${item.id}`);
    setNotice('');
    try {
      await api.runSchedule(bot.id, item.id);
      setNotice(`已开始运行「${item.name}」，稍后在对话里查看结果。`);
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy('');
    }
  };

  return (
    <ScrollView style={ui.screen} refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => reload(true)} />}>
      {error ? <Text style={[ui.error, styles.pad]}>{error}</Text> : null}
      {notice ? <Text style={[ui.muted, styles.pad, { marginTop: 12 }]}>{notice}</Text> : null}
      {data && data.length === 0 ? (
        <Text style={ui.empty}>还没有例行任务。在对话里告诉 Bot「每个交易日 9:00 给我简报」即可创建。</Text>
      ) : null}
      {(data ?? []).map((group) => (
        <View key={group.bot.id}>
          <Text style={styles.section}>{group.bot.name}</Text>
          {group.items.map((item) => (
            <View key={item.id} style={ui.card}>
              <View style={styles.row}>
                <View style={{ flex: 1 }}>
                  <Text style={ui.title}>{item.name || '例行任务'}</Text>
                  <Text style={[ui.muted, { marginTop: 3 }]}>
                    {scheduleLabel(item.schedule_type, item.schedule_value)}
                    {item.enabled ? '' : ' · 已暂停'}
                  </Text>
                </View>
                <Switch
                  accessibilityLabel={`${item.enabled ? '暂停' : '恢复'} ${item.name}`}
                  value={item.enabled}
                  disabled={busy === `t${item.id}`}
                  onValueChange={(value) => toggle(group.bot, item, value)}
                  trackColor={{ true: colors.brand, false: colors.border }}
                />
              </View>
              {item.description ? <Text style={[ui.muted, { marginTop: 8 }]} numberOfLines={3}>{item.description}</Text> : null}
              <View style={styles.actions}>
                <Button compact variant="secondary" label="测试运行" busy={busy === `r${item.id}`} onPress={() => test(group.bot, item)} />
                <Button
                  compact
                  variant="secondary"
                  label="查看对话"
                  onPress={() => router.push({ pathname: '/bot/[id]', params: { id: String(group.bot.id), name: group.bot.name } })}
                />
              </View>
            </View>
          ))}
        </View>
      ))}
      <View style={{ height: 24 }} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  pad: { paddingHorizontal: 16 },
  section: { marginTop: 20, marginHorizontal: 20, fontSize: 13, fontWeight: '600', color: colors.muted },
  row: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  actions: { flexDirection: 'row', gap: 10, marginTop: 12 },
});
