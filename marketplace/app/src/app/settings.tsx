import { router } from "expo-router";
import { useEffect, useState } from "react";
import { Alert, Linking, ScrollView, StyleSheet } from "react-native";

import { Button, Card, T } from "@/components/ui";
import { api, errorMessage, type Pacing } from "@/lib/api";
import { API_BASE, APP_VERSION } from "@/lib/config";
import { SCRIPT_VERSION } from "@/lib/inject";
import { clearSession } from "@/lib/session";

interface Me {
  device: { name: string; platform: string };
  pacing: Pacing;
}

export default function SettingsScreen() {
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<Me>("GET", "/v1/me")
      .then(setMe)
      .catch((e) => setError(errorMessage(e)));
  }, []);

  const disconnect = () =>
    Alert.alert("Disconnect this phone?", "You'll need a new code from the admin bot to connect again.", [
      { text: "Cancel", style: "cancel" },
      {
        text: "Disconnect",
        onPress: async () => {
          await clearSession();
          router.replace("/pair");
        },
      },
    ]);

  return (
    <ScrollView contentContainerStyle={styles.wrap}>
      <Card>
        <T kind="label">This phone</T>
        <T kind="h2">{me?.device.name ?? "…"}</T>
        {me && (
          <T kind="muted">{`Up to ${me.pacing.dailyLimit} posts a day, at least ${me.pacing.minGapMinutes} minutes apart. Posted today: ${me.pacing.listedToday}.`}</T>
        )}
        {error && <T kind="muted">{error}</T>}
      </Card>
      <Card>
        <T kind="label">How it works</T>
        <T kind="muted">
          {
            "Open an item and the app fills Facebook's listing form for you. Check the form, then tap Next and Publish in Facebook. The app never publishes on its own. When an item sells out on the site, it shows up under Mark sold."
          }
        </T>
      </Card>
      <Card>
        <T kind="label">iPhone or computer</T>
        <T kind="muted">Teammates without Android use the web lister: {API_BASE}</T>
        <Button small label="Open the web lister" onPress={() => Linking.openURL(API_BASE)} />
      </Card>
      <Button label="Disconnect this phone" onPress={disconnect} />
      <T kind="muted" style={{ textAlign: "center" }}>{`Version ${APP_VERSION} · form script ${SCRIPT_VERSION}`}</T>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  wrap: { padding: 16, gap: 12 },
});
