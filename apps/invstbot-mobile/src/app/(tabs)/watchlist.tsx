import { useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, FlatList, RefreshControl, StyleSheet, Text, TextInput, View } from 'react-native';

import { Button } from '../../components/Button';
import { colors, DISCLAIMER, ui } from '../../components/theme';
import { api, type SearchHit, type WatchItem } from '../../lib/api';
import { changeTone, formatChange, formatPrice, marketLabel } from '../../lib/format';
import { useLoad } from '../../lib/useLoad';

type Row = WatchItem & { price?: number | null; change_pct?: number | null };

async function loadWatchlist(): Promise<Row[]> {
  const [list, quotes] = await Promise.all([api.watchlist(), api.quotes().catch(() => ({ items: [] }))]);
  const byId = new Map(quotes.items.map((quote) => [quote.id, quote]));
  return list.items.map((item) => ({ ...item, ...(byId.get(item.id) ? { price: byId.get(item.id)?.price, change_pct: byId.get(item.id)?.change_pct } : {}) }));
}

export default function WatchlistScreen() {
  const { data, error, refreshing, reload } = useLoad(loadWatchlist);
  const [query, setQuery] = useState('');
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [adding, setAdding] = useState('');
  const [notice, setNotice] = useState('');

  useEffect(() => {
    const text = query.trim();
    if (!text) {
      setHits(null);
      return undefined;
    }
    let live = true;
    setSearching(true);
    const timer = setTimeout(() => {
      api
        .search(text)
        .then((result) => live && setHits(result.items || []))
        .catch((err) => live && setNotice((err as Error).message))
        .finally(() => live && setSearching(false));
    }, 300);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [query]);

  const held = useMemo(() => new Set((data ?? []).map((item) => `${item.type}:${item.symbol}`.toUpperCase())), [data]);

  const add = async (hit: SearchHit) => {
    setAdding(hit.code);
    setNotice('');
    try {
      await api.addWatch(hit);
      setNotice(`已加入自选：${hit.name || hit.code}`);
      setQuery('');
      await reload();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setAdding('');
    }
  };

  const header = (
    <View style={styles.header}>
      <TextInput
        style={ui.input}
        placeholder="搜索股票、基金代码或名称，加入自选"
        value={query}
        onChangeText={setQuery}
        autoCorrect={false}
        clearButtonMode="while-editing"
      />
      {notice ? <Text style={[ui.muted, { marginTop: 8 }]}>{notice}</Text> : null}
      {error ? <Text style={ui.error}>{error}</Text> : null}
      {searching ? <ActivityIndicator style={{ marginTop: 12 }} color={colors.brand} /> : null}
      {hits ? (
        <View style={styles.hits}>
          {hits.length === 0 && !searching ? <Text style={ui.muted}>没有找到匹配的标的</Text> : null}
          {hits.map((hit) => {
            const added = held.has(`${hit.type}:${hit.code}`.toUpperCase());
            return (
              <View key={`${hit.type}-${hit.code}-${hit.exchange || ''}`} style={styles.hitRow}>
                <View style={{ flex: 1 }}>
                  <Text style={ui.title}>{hit.name || hit.code}</Text>
                  <Text style={ui.muted}>
                    {hit.code} · {marketLabel(hit)}
                  </Text>
                </View>
                <Button
                  compact
                  label={added ? '已添加' : '加自选'}
                  variant={added ? 'secondary' : 'primary'}
                  disabled={added}
                  busy={adding === hit.code}
                  onPress={() => add(hit)}
                />
              </View>
            );
          })}
        </View>
      ) : null}
    </View>
  );

  return (
    <FlatList
      style={ui.screen}
      data={hits ? [] : data ?? []}
      keyExtractor={(item) => String(item.id)}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => reload(true)} />}
      ListHeaderComponent={header}
      ListEmptyComponent={!hits && data ? <Text style={ui.empty}>自选为空。搜索上方的标的即可添加。</Text> : undefined}
      ListFooterComponent={!hits ? <Text style={[ui.muted, styles.footer]}>{DISCLAIMER}</Text> : undefined}
      renderItem={({ item }) => {
        const tone = changeTone(item.change_pct);
        return (
          <View style={[ui.card, styles.quoteRow]}>
            <View style={{ flex: 1 }}>
              <Text style={ui.title} numberOfLines={1}>{item.name || item.symbol}</Text>
              <Text style={ui.muted}>
                {item.symbol} · {marketLabel(item)}
              </Text>
            </View>
            <View style={{ alignItems: 'flex-end' }}>
              <Text style={ui.title}>{formatPrice(item.price)}</Text>
              <Text style={[styles.change, tone === 'up' && { color: colors.up }, tone === 'down' && { color: colors.down }]}>
                {formatChange(item.change_pct)}
              </Text>
            </View>
          </View>
        );
      }}
    />
  );
}

const styles = StyleSheet.create({
  header: { paddingHorizontal: 16, paddingTop: 12 },
  hits: { marginTop: 8, backgroundColor: colors.card, borderRadius: 12, padding: 8 },
  hitRow: { flexDirection: 'row', alignItems: 'center', paddingVertical: 8, paddingHorizontal: 6, gap: 10 },
  quoteRow: { flexDirection: 'row', alignItems: 'center' },
  change: { fontSize: 13, color: colors.muted, marginTop: 2 },
  footer: { textAlign: 'center', margin: 24, lineHeight: 18 },
});
