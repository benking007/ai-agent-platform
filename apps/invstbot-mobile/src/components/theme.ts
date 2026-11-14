import { StyleSheet } from 'react-native';

export const colors = {
  brand: '#1F6FEB',
  brandDark: '#0B1F3A',
  bg: '#F5F7FB',
  card: '#FFFFFF',
  text: '#0F172A',
  muted: '#64748B',
  border: '#E2E8F0',
  danger: '#DC2626',
  // A-share convention: red is up, green is down.
  up: '#D92D20',
  down: '#12B76A',
  userBubble: '#1F6FEB',
  botBubble: '#FFFFFF',
};

export const DISCLAIMER = 'InvstBot 提供的信息仅供参考，不构成投资建议。市场有风险，投资需谨慎。';

export const ui = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  card: {
    backgroundColor: colors.card,
    borderRadius: 14,
    padding: 14,
    marginHorizontal: 16,
    marginTop: 12,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
  },
  title: { fontSize: 16, fontWeight: '600', color: colors.text },
  body: { fontSize: 15, lineHeight: 22, color: colors.text },
  muted: { fontSize: 13, color: colors.muted },
  input: {
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 15,
    color: colors.text,
  },
  empty: { textAlign: 'center', color: colors.muted, marginTop: 48, paddingHorizontal: 24, lineHeight: 20 },
  error: { color: colors.danger, fontSize: 13, marginTop: 8 },
});
