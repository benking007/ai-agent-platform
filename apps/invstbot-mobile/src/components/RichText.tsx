import { StyleSheet, Text, View } from 'react-native';

import { colors } from './theme';

/**
 * Lightweight Markdown for bot answers: headings, bullets, **bold**, `code`.
 * Tables and charts stay on the web; this keeps the bubble readable on a phone.
 */

function inline(text: string, keyPrefix: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).filter(Boolean);
  return parts.map((part, index) => {
    const key = `${keyPrefix}-${index}`;
    if (part.startsWith('**') && part.endsWith('**')) return <Text key={key} style={styles.bold}>{part.slice(2, -2)}</Text>;
    if (part.startsWith('`') && part.endsWith('`')) return <Text key={key} style={styles.code}>{part.slice(1, -1)}</Text>;
    return <Text key={key}>{part}</Text>;
  });
}

export function RichText({ text, color = colors.text }: { text: string; color?: string }) {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  return (
    <View>
      {lines.map((raw, index) => {
        const line = raw.trimEnd();
        const key = `l${index}`;
        if (!line.trim()) return <View key={key} style={styles.gap} />;
        if (/^\|?\s*:?-{3,}/.test(line)) return null;
        const heading = /^(#{1,4})\s+(.*)$/.exec(line);
        if (heading) {
          return <Text key={key} style={[styles.heading, { color }]}>{inline(heading[2], key)}</Text>;
        }
        const bullet = /^\s*(?:[-*•]|\d+[.)])\s+(.*)$/.exec(line);
        if (bullet) {
          return (
            <View key={key} style={styles.bulletRow}>
              <Text style={[styles.text, { color }]}>•</Text>
              <Text style={[styles.text, styles.bulletText, { color }]}>{inline(bullet[1], key)}</Text>
            </View>
          );
        }
        const cells = line.startsWith('|') ? line.split('|').map((cell) => cell.trim()).filter(Boolean).join('  ·  ') : line;
        return <Text key={key} style={[styles.text, { color }]}>{inline(cells, key)}</Text>;
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  text: { fontSize: 15, lineHeight: 22 },
  heading: { fontSize: 16, lineHeight: 24, fontWeight: '700', marginTop: 4 },
  bold: { fontWeight: '700' },
  code: { fontFamily: 'Courier', backgroundColor: '#EEF2F7' },
  gap: { height: 6 },
  bulletRow: { flexDirection: 'row', gap: 6 },
  bulletText: { flex: 1 },
});
