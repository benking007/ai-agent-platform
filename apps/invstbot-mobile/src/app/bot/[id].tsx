import { Stack, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { Button } from '../../components/Button';
import { RichText } from '../../components/RichText';
import { colors, ui } from '../../components/theme';
import { api, streamRun } from '../../lib/api';
import { openSharePath } from '../../lib/links';
import { applyEvent, isActiveStatus, startTurn, type Approval, type LiveTurn } from '../../lib/liveTurn';
import { bubblesFromRuns, mergeRuns, newClientRequestId, type Bubble, type Run } from '../../lib/thread';

type Pending = { text: string; clientRequestId: string };

export default function ChatScreen() {
  const params = useLocalSearchParams<{ id: string; name?: string }>();
  const botId = Number(params.id);
  const [title, setTitle] = useState(params.name || '对话');
  const [runs, setRuns] = useState<Run[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [live, setLive] = useState<LiveTurn | null>(null);
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState<Pending | null>(null);
  const [error, setError] = useState('');
  const streamAbort = useRef<AbortController | null>(null);

  const refreshLatest = useCallback(async () => {
    const page = await api.runs(botId);
    setRuns((current) => mergeRuns(current, page.runs));
    return page;
  }, [botId]);

  const attach = useCallback(
    async (runId: number) => {
      streamAbort.current?.abort();
      const controller = new AbortController();
      streamAbort.current = controller;
      setLive(startTurn(runId));
      const result = await streamRun(botId, runId, {
        signal: controller.signal,
        onEvent: (event) => setLive((turn) => (turn && turn.runId === runId ? applyEvent(turn, event.event, event.data) : turn)),
      });
      if (controller.signal.aborted && streamAbort.current !== controller) return;
      if (result === 'gave_up') setError('网络不稳定，结果出来后下拉或重新进入即可看到。');
      try {
        await refreshLatest();
      } catch {
        // Keep the streamed answer on screen; the next open reloads history.
      }
      if (streamAbort.current === controller) {
        streamAbort.current = null;
        setLive(null);
      }
    },
    [botId, refreshLatest],
  );

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [page, bot] = await Promise.all([api.runs(botId), api.bot(botId).catch(() => null)]);
        if (cancelled) return;
        if (bot?.name) setTitle(bot.name);
        setRuns(page.runs);
        setHasMore(page.has_more);
        const latest = page.runs[page.runs.length - 1];
        if (latest && isActiveStatus(latest.status)) attach(latest.id);
      } catch (err) {
        if (!cancelled) setError((err as Error).message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
      streamAbort.current?.abort();
    };
  }, [botId, attach]);

  const submit = async (pending: Pending) => {
    setSending(true);
    setError('');
    setFailed(null);
    try {
      const accepted = await api.send(botId, pending.text, pending.clientRequestId);
      setRuns((current) =>
        mergeRuns(current, [{ id: accepted.run_id, bot_id: botId, status: accepted.status || 'queued', user_message: pending.text }]),
      );
      attach(accepted.run_id);
    } catch (err) {
      setFailed(pending);
      setError((err as Error).message);
    } finally {
      setSending(false);
    }
  };

  const send = () => {
    const value = text.trim();
    if (!value || sending || live) return;
    setText('');
    submit({ text: value, clientRequestId: newClientRequestId() });
  };

  const stop = async () => {
    if (!live) return;
    const runId = live.runId;
    try {
      await api.cancelRun(botId, runId);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const loadOlder = async () => {
    if (!hasMore || loadingOlder || !runs.length) return;
    setLoadingOlder(true);
    try {
      const page = await api.runs(botId, runs[0].id);
      setRuns((current) => mergeRuns(current, page.runs));
      setHasMore(page.has_more);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoadingOlder(false);
    }
  };

  const decide = async (approval: Approval, confirm: boolean) => {
    try {
      if (confirm) await api.confirmApproval(botId, approval.approval_id);
      else await api.cancelApproval(botId, approval.approval_id);
      await refreshLatest();
      setLive((turn) =>
        turn ? { ...turn, approvals: turn.approvals.filter((item) => item.approval_id !== approval.approval_id) } : turn,
      );
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const bubbles = useMemo(() => {
    const list = bubblesFromRuns(runs);
    if (!live) return list;
    const liveBubble: Bubble = {
      key: `b${live.runId}`,
      role: 'bot',
      runId: live.runId,
      text: live.answer,
      status: live.status === 'done' ? live.outcome : 'running',
      approvals: live.approvals,
      microApps: [],
    };
    const index = list.findIndex((item) => item.key === liveBubble.key);
    if (index >= 0) {
      const existing = list[index];
      list[index] = {
        ...liveBubble,
        text: live.answer || (existing.role === 'bot' ? existing.text : ''),
        approvals: live.approvals.length ? live.approvals : existing.role === 'bot' ? existing.approvals : [],
        microApps: existing.role === 'bot' ? existing.microApps : [],
      };
    } else {
      list.push(liveBubble);
    }
    return list;
  }, [runs, live]);

  const reversed = useMemo(() => [...bubbles].reverse(), [bubbles]);

  return (
    <SafeAreaView style={ui.screen} edges={['bottom']}>
      <Stack.Screen options={{ title }} />
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined} keyboardVerticalOffset={90}>
        {loading ? (
          <ActivityIndicator style={{ marginTop: 40 }} color={colors.brand} />
        ) : (
          <FlatList
            inverted
            data={reversed}
            keyExtractor={(item) => item.key}
            onEndReached={loadOlder}
            onEndReachedThreshold={0.2}
            contentContainerStyle={styles.list}
            ListFooterComponent={loadingOlder ? <ActivityIndicator color={colors.brand} /> : undefined}
            ListEmptyComponent={<Text style={[ui.empty, styles.flip]}>问一句行情、让它解读你的自选，或者设一个每日简报。</Text>}
            renderItem={({ item }) => (
              <BubbleView
                bubble={item}
                activity={live && item.role === 'bot' && item.runId === live.runId && live.status !== 'done' ? live.activity : ''}
                onDecide={decide}
              />
            )}
          />
        )}
        {error ? (
          <View style={styles.errorBar}>
            <Text style={[ui.error, { flex: 1, marginTop: 0 }]}>{error}</Text>
            {failed ? <Button compact label="重试" onPress={() => submit(failed)} /> : null}
          </View>
        ) : null}
        <View style={styles.composer}>
          <TextInput
            style={[ui.input, styles.input]}
            placeholder="问问 InvstBot…"
            value={text}
            onChangeText={setText}
            multiline
            maxLength={4000}
            editable={!sending}
          />
          {live ? (
            <Button compact variant="danger" label="停止" onPress={stop} />
          ) : (
            <Button compact label="发送" busy={sending} disabled={!text.trim()} onPress={send} />
          )}
        </View>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

function BubbleView({ bubble, activity, onDecide }: { bubble: Bubble; activity: string; onDecide: (a: Approval, ok: boolean) => void }) {
  if (bubble.role === 'user') {
    return (
      <View style={[styles.bubble, styles.user]}>
        <Text style={styles.userText}>{bubble.text}</Text>
      </View>
    );
  }
  const pendingApprovals = bubble.approvals.filter((item) => item.status === 'pending');
  return (
    <View style={[styles.bubble, styles.bot]}>
      {bubble.text ? <RichText text={bubble.text} /> : null}
      {activity ? (
        <View style={styles.activity}>
          <ActivityIndicator size="small" color={colors.muted} />
          <Text style={ui.muted} numberOfLines={1}>{activity}</Text>
        </View>
      ) : null}
      {pendingApprovals.map((approval) => (
        <View key={approval.approval_id} style={styles.approval}>
          <Text style={ui.title}>{approval.title}</Text>
          {approval.summary ? <Text style={[ui.muted, { marginTop: 4 }]}>{approval.summary}</Text> : null}
          <View style={styles.approvalActions}>
            <Button compact label="确认" onPress={() => onDecide(approval, true)} />
            <Button compact variant="secondary" label="取消" onPress={() => onDecide(approval, false)} />
          </View>
        </View>
      ))}
      {bubble.microApps.map((card) => (
        <Pressable
          key={card.cardId}
          disabled={!card.sharePath}
          onPress={() => openSharePath(card.sharePath)}
          style={styles.microCard}
        >
          <Text style={ui.title}>🧩 {card.title}</Text>
          <Text style={ui.muted}>{card.sharePath ? '点按打开' : card.published ? '已发布，可在「微投研」生成链接' : '在网页版查看与发布'}</Text>
        </Pressable>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  list: { padding: 12, gap: 10 },
  flip: { transform: [{ scaleY: -1 }] },
  bubble: { maxWidth: '88%', borderRadius: 14, paddingVertical: 10, paddingHorizontal: 12 },
  user: { alignSelf: 'flex-end', backgroundColor: colors.userBubble },
  userText: { color: '#fff', fontSize: 15, lineHeight: 22 },
  bot: { alignSelf: 'flex-start', backgroundColor: colors.botBubble, borderWidth: StyleSheet.hairlineWidth, borderColor: colors.border },
  activity: { flexDirection: 'row', alignItems: 'center', gap: 8, marginTop: 4 },
  approval: { marginTop: 10, padding: 10, borderRadius: 10, backgroundColor: '#F8FAFC', borderWidth: 1, borderColor: colors.border },
  approvalActions: { flexDirection: 'row', gap: 8, marginTop: 10 },
  microCard: { marginTop: 10, padding: 10, borderRadius: 10, backgroundColor: '#EEF4FF', gap: 2 },
  errorBar: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingHorizontal: 12, paddingVertical: 6 },
  composer: { flexDirection: 'row', alignItems: 'flex-end', gap: 8, padding: 10, borderTopWidth: StyleSheet.hairlineWidth, borderColor: colors.border, backgroundColor: colors.card },
  input: { flex: 1, maxHeight: 120 },
});
