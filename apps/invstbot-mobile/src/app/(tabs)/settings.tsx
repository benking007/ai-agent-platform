import { useState } from 'react';
import { RefreshControl, ScrollView, StyleSheet, Switch, Text, View } from 'react-native';

import { Button } from '../../components/Button';
import { colors, DISCLAIMER, ui } from '../../components/theme';
import { api } from '../../lib/api';
import { useAuth } from '../../lib/auth';
import { devicePushState, disablePush, enablePush, PUSH_SUPPORTED, type PushOutcome } from '../../lib/push';
import { useLoad } from '../../lib/useLoad';

const OUTCOME_TEXT: Record<PushOutcome, string> = {
  registered: '已开启推送。例行任务完成后会通知这台设备。',
  denied: '系统通知权限被拒绝，请在系统设置里允许 InvstBot 发送通知。',
  unsupported: '当前环境不支持原生推送（模拟器或网页版）。',
  unconfigured: '这个安装包没有配置推送项目，请使用正式内测包。',
};

async function loadSettings() {
  const [me, pref, device] = await Promise.all([
    api.me(),
    api.pushPref().catch(() => ({ all_finishes: false })),
    PUSH_SUPPORTED ? devicePushState() : Promise.resolve({ token: '', registered: false }),
  ]);
  return { me, allFinishes: Boolean(pref.all_finishes), deviceRegistered: device.registered };
}

export default function SettingsScreen() {
  const { signOut } = useAuth();
  const { data, setData, error, refreshing, reload } = useLoad(loadSettings);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');

  const togglePush = async (on: boolean) => {
    setBusy('push');
    setNotice('');
    try {
      if (on) {
        const outcome = await enablePush();
        setNotice(OUTCOME_TEXT[outcome]);
      } else {
        await disablePush();
        setNotice('已关闭这台设备的推送。');
      }
      await reload();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy('');
    }
  };

  const toggleAll = async (on: boolean) => {
    setBusy('all');
    setData((prev) => (prev ? { ...prev, allFinishes: on } : prev));
    try {
      await api.setPushPref(on);
    } catch (err) {
      setData((prev) => (prev ? { ...prev, allFinishes: !on } : prev));
      setNotice((err as Error).message);
    } finally {
      setBusy('');
    }
  };

  return (
    <ScrollView style={ui.screen} refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => reload(true)} />}>
      {error ? <Text style={[ui.error, styles.pad]}>{error}</Text> : null}
      <View style={ui.card}>
        <Text style={ui.muted}>账号</Text>
        <Text style={[ui.title, { marginTop: 4 }]}>{data?.me.email || data?.me.username || '…'}</Text>
      </View>

      <Text style={styles.section}>通知</Text>
      <View style={ui.card}>
        <View style={styles.row}>
          <View style={{ flex: 1 }}>
            <Text style={ui.title}>这台设备接收推送</Text>
            <Text style={[ui.muted, { marginTop: 3 }]}>例行任务、提醒完成时通知</Text>
          </View>
          <Switch
            accessibilityLabel="这台设备接收推送"
            value={Boolean(data?.deviceRegistered)}
            disabled={!PUSH_SUPPORTED || busy === 'push'}
            onValueChange={togglePush}
            trackColor={{ true: colors.brand, false: colors.border }}
          />
        </View>
        <View style={[styles.row, { marginTop: 16 }]}>
          <View style={{ flex: 1 }}>
            <Text style={ui.title}>普通对话完成也推送</Text>
            <Text style={[ui.muted, { marginTop: 3 }]}>和网页版共用这个偏好</Text>
          </View>
          <Switch
            accessibilityLabel="普通对话完成也推送"
            value={Boolean(data?.allFinishes)}
            disabled={busy === 'all'}
            onValueChange={toggleAll}
            trackColor={{ true: colors.brand, false: colors.border }}
          />
        </View>
        {!PUSH_SUPPORTED ? <Text style={[ui.muted, { marginTop: 10 }]}>{OUTCOME_TEXT.unsupported}</Text> : null}
        {notice ? <Text style={[ui.muted, { marginTop: 10 }]}>{notice}</Text> : null}
      </View>

      <View style={[styles.pad, { marginTop: 24 }]}>
        <Button variant="secondary" label="退出登录" busy={busy === 'out'} onPress={() => { setBusy('out'); signOut(); }} />
      </View>
      <Text style={[ui.muted, styles.disclaimer]}>{DISCLAIMER}</Text>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  pad: { paddingHorizontal: 16 },
  section: { marginTop: 20, marginHorizontal: 20, fontSize: 13, fontWeight: '600', color: colors.muted },
  row: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  disclaimer: { textAlign: 'center', margin: 24, lineHeight: 18 },
});
