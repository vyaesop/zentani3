import { router } from "expo-router";
import { useEffect, useState } from "react";
import { KeyboardAvoidingView, ScrollView, StyleSheet, TextInput } from "react-native";

import { Button, Card, T, usePalette } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { saveSession, savedDeviceName } from "@/lib/session";

export default function PairScreen() {
  const c = usePalette();
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void savedDeviceName().then((saved) => setName(saved ?? "Android phone"));
  }, []);

  const connect = async () => {
    setBusy(true);
    setError(null);
    try {
      const reply = await api<{ token: string }>("POST", "/v1/pair", { code, name: name.trim() || "Android phone", platform: "android" });
      await saveSession(reply.token, name.trim());
      router.replace("/");
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 400
          ? "That code didn't work. Send /marketplace to the admin bot for a new one."
          : "Couldn't connect. Check your internet and try again.",
      );
    } finally {
      setBusy(false);
    }
  };

  const input = [styles.input, { color: c.ink, backgroundColor: c.bg, borderColor: c.line }];

  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior="padding">
      <ScrollView contentContainerStyle={styles.wrap} keyboardShouldPersistTaps="handled">
        <Card>
          <T kind="h2">Connect this phone</T>
          <T kind="muted">
            In the zentanee admin bot on Telegram, send /marketplace. Type the code it gives you below. A code works once and expires
            after 15 minutes.
          </T>
          <T kind="label">Pairing code</T>
          <TextInput
            style={[input, styles.code]}
            value={code}
            onChangeText={setCode}
            autoCapitalize="characters"
            autoCorrect={false}
            placeholder="ABCD-EFGH"
            placeholderTextColor={c.muted}
            maxLength={9}
          />
          <T kind="label">Name for this phone</T>
          <TextInput style={input} value={name} onChangeText={setName} maxLength={60} placeholderTextColor={c.muted} />
          {error && <T kind="muted">{error}</T>}
          <Button kind="primary" label="Connect" onPress={connect} busy={busy} disabled={code.replace(/[^a-z0-9]/gi, "").length !== 8} />
        </Card>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  wrap: { padding: 16 },
  input: { borderWidth: 1, borderRadius: 10, padding: 12, fontSize: 16 },
  code: { fontSize: 22, letterSpacing: 2, fontWeight: "700", textAlign: "center" },
});
