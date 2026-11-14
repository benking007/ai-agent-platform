import { useState } from 'react';
import { Alert, FlatList, Platform, RefreshControl, StyleSheet, Text, View } from 'react-native';

import { Button } from '../../components/Button';
import { ui } from '../../components/theme';
import { api, type MicroApp } from '../../lib/api';
import { openSharePath } from '../../lib/links';
import { useLoad } from '../../lib/useLoad';

function confirmPublicLink(title: string): Promise<boolean> {
  const message = `「${title}」的已发布版本会生成一个公开链接，拿到链接的人都能打开。之后可在网页版撤销。`;
  if (Platform.OS === 'web') return Promise.resolve(globalThis.confirm?.(message) ?? true);
  return new Promise((resolve) =>
    Alert.alert('生成公开链接', message, [
      { text: '取消', style: 'cancel', onPress: () => resolve(false) },
      { text: '生成并打开', onPress: () => resolve(true) },
    ]),
  );
}

export default function MicroAppsScreen() {
  const { data, error, refreshing, reload } = useLoad(async () => (await api.microApps()).items);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');

  const open = async (app: MicroApp) => {
    if (app.share?.share_path) {
      openSharePath(app.share.share_path);
      return;
    }
    if (!(await confirmPublicLink(app.title))) return;
    setBusy(app.id);
    setNotice('');
    try {
      const share = await api.shareMicroApp(app.id);
      openSharePath(share.share_path);
      await reload();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy('');
    }
  };

  const published = (data ?? []).filter((app) => app.published_version > 0);
  const drafts = (data ?? []).length - published.length;

  return (
    <FlatList
      style={ui.screen}
      data={published}
      keyExtractor={(app) => app.id}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => reload(true)} />}
      ListHeaderComponent={
        <View style={styles.pad}>
          {error ? <Text style={ui.error}>{error}</Text> : null}
          {notice ? <Text style={[ui.muted, { marginTop: 12 }]}>{notice}</Text> : null}
          {drafts > 0 ? <Text style={[ui.muted, { marginTop: 12 }]}>另有 {drafts} 个未发布的应用，请在网页版生成和验收。</Text> : null}
        </View>
      }
      ListEmptyComponent={data ? <Text style={ui.empty}>还没有已发布的微投研应用。在网页版让 Bot 生成并发布后，这里就能打开。</Text> : undefined}
      renderItem={({ item }) => (
        <View style={ui.card}>
          <Text style={ui.title}>{item.title}</Text>
          {item.summary ? <Text style={[ui.muted, { marginTop: 4 }]} numberOfLines={3}>{item.summary}</Text> : null}
          <Text style={[ui.muted, { marginTop: 6 }]}>已发布 v{item.published_version}{item.share ? ' · 已有分享链接' : ''}</Text>
          <View style={{ flexDirection: 'row', marginTop: 12 }}>
            <Button compact label={item.share ? '打开' : '生成链接并打开'} busy={busy === item.id} onPress={() => open(item)} />
          </View>
        </View>
      )}
      contentContainerStyle={{ paddingBottom: 24 }}
    />
  );
}

const styles = StyleSheet.create({
  pad: { paddingHorizontal: 16 },
});
