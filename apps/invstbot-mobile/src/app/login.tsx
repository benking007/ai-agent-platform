import * as WebBrowser from 'expo-web-browser';
import { useCallback, useEffect, useState } from 'react';
import { Image, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { Button } from '../components/Button';
import { colors, DISCLAIMER, ui } from '../components/theme';
import { api } from '../lib/api';
import { useAuth } from '../lib/auth';
import { WEB_ORIGIN } from '../lib/config';

type Mode = 'password' | 'code';

export default function LoginScreen() {
  const { signIn } = useAuth();
  const [mode, setMode] = useState<Mode>('password');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [captcha, setCaptcha] = useState<{ id: string; image: string } | null>(null);
  const [captchaText, setCaptchaText] = useState('');
  const [code, setCode] = useState('');
  const [codeSent, setCodeSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const refreshCaptcha = useCallback(async () => {
    setCaptchaText('');
    try {
      const next = await api.captcha();
      setCaptcha({ id: next.captcha_id, image: next.captcha_image });
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    refreshCaptcha();
  }, [refreshCaptcha]);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError('');
    try {
      await work();
    } catch (err) {
      setError((err as Error).message);
      await refreshCaptcha();
    } finally {
      setBusy(false);
    }
  };

  const submitPassword = () =>
    run(async () => {
      const result = await api.login({
        email: email.trim(),
        password,
        captcha_id: captcha?.id || '',
        captcha_text: captchaText.trim(),
      });
      await signIn(result.token);
    });

  const sendCode = () =>
    run(async () => {
      await api.loginCode({ email: email.trim(), captcha_id: captcha?.id || '', captcha_text: captchaText.trim() });
      setCodeSent(true);
    });

  const verifyCode = () =>
    run(async () => {
      const result = await api.loginCodeVerify({ email: email.trim(), code: code.trim() });
      await signIn(result.token);
    });

  const imageUri = captcha?.image
    ? captcha.image.startsWith('data:') ? captcha.image : `data:image/png;base64,${captcha.image}`
    : '';

  return (
    <SafeAreaView style={ui.screen}>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <ScrollView contentContainerStyle={styles.container} keyboardShouldPersistTaps="handled">
          <Text style={styles.brand}>InvstBot</Text>
          <Text style={styles.tagline}>你的理财助手 · 行情解读、自选跟踪、例行简报</Text>

          <View style={styles.tabs}>
            {(['password', 'code'] as Mode[]).map((item) => (
              <Pressable
                key={item}
                accessibilityRole="tab"
                accessibilityState={{ selected: mode === item }}
                onPress={() => {
                  setMode(item);
                  setError('');
                }}
                style={[styles.tab, mode === item && styles.tabActive]}
              >
                <Text style={[styles.tabLabel, mode === item && styles.tabLabelActive]}>
                  {item === 'password' ? '密码登录' : '验证码登录'}
                </Text>
              </Pressable>
            ))}
          </View>

          <TextInput
            style={ui.input}
            placeholder="邮箱"
            autoCapitalize="none"
            autoComplete="email"
            keyboardType="email-address"
            value={email}
            onChangeText={setEmail}
          />
          {mode === 'password' ? (
            <TextInput
              style={[ui.input, styles.gap]}
              placeholder="密码"
              secureTextEntry
              autoComplete="password"
              value={password}
              onChangeText={setPassword}
            />
          ) : null}

          {mode === 'password' || !codeSent ? (
            <View style={[styles.captchaRow, styles.gap]}>
              <TextInput
                style={[ui.input, { flex: 1 }]}
                placeholder="图形验证码"
                autoCapitalize="characters"
                value={captchaText}
                onChangeText={setCaptchaText}
              />
              <Pressable accessibilityLabel="换一张验证码" onPress={refreshCaptcha} style={styles.captchaBox}>
                {imageUri ? <Image source={{ uri: imageUri }} style={styles.captchaImage} resizeMode="contain" /> : null}
              </Pressable>
            </View>
          ) : (
            <TextInput
              style={[ui.input, styles.gap]}
              placeholder="邮箱验证码"
              keyboardType="number-pad"
              value={code}
              onChangeText={setCode}
            />
          )}

          {error ? <Text style={ui.error}>{error}</Text> : null}

          <View style={styles.gap}>
            {mode === 'password' ? (
              <Button label="登录" busy={busy} disabled={!email || !password || !captchaText} onPress={submitPassword} />
            ) : codeSent ? (
              <Button label="登录" busy={busy} disabled={!code} onPress={verifyCode} />
            ) : (
              <Button label="发送验证码" busy={busy} disabled={!email || !captchaText} onPress={sendCode} />
            )}
          </View>

          <Pressable onPress={() => WebBrowser.openBrowserAsync(`${WEB_ORIGIN}/login`)} style={styles.link}>
            <Text style={styles.linkText}>还没有账号？在 InvstBot 网页版注册</Text>
          </Pressable>
          <Text style={[ui.muted, styles.disclaimer]}>{DISCLAIMER}</Text>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { padding: 24, paddingTop: 48 },
  brand: { fontSize: 32, fontWeight: '800', color: colors.brandDark },
  tagline: { fontSize: 14, color: colors.muted, marginTop: 6, marginBottom: 28 },
  tabs: { flexDirection: 'row', marginBottom: 16, backgroundColor: '#E8EDF5', borderRadius: 10, padding: 3 },
  tab: { flex: 1, paddingVertical: 8, alignItems: 'center', borderRadius: 8 },
  tabActive: { backgroundColor: colors.card },
  tabLabel: { color: colors.muted, fontWeight: '500' },
  tabLabelActive: { color: colors.text },
  gap: { marginTop: 12 },
  captchaRow: { flexDirection: 'row', gap: 10, alignItems: 'center' },
  captchaBox: { width: 110, height: 44, borderRadius: 10, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, overflow: 'hidden' },
  captchaImage: { width: '100%', height: '100%' },
  link: { marginTop: 20, alignItems: 'center' },
  linkText: { color: colors.brand },
  disclaimer: { marginTop: 32, textAlign: 'center', lineHeight: 18 },
});
