import { DarkTheme, DefaultTheme, Stack, ThemeProvider, type ErrorBoundaryProps } from "expo-router";
import * as SplashScreen from "expo-splash-screen";
import { StatusBar } from "expo-status-bar";
import { useEffect } from "react";
import { ScrollView, View, useColorScheme } from "react-native";
import { WebView } from "react-native-webview";

import { Button, Card, T, usePalette } from "@/components/ui";
import { useSession } from "@/lib/session";
import { PROBE_HTML, setEngineUA, useEngineUA } from "@/lib/ua";

void SplashScreen.preventAutoHideAsync();

/** Any render error shows here (with its message) instead of a blank screen. */
export function ErrorBoundary({ error, retry }: ErrorBoundaryProps) {
  useEffect(() => {
    void SplashScreen.hideAsync();
  }, []);
  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingTop: 64, gap: 12 }}>
      <Card>
        <T kind="h2">Something went wrong</T>
        <T kind="muted">{String(error?.message ?? error)}</T>
        <Button kind="primary" label="Try again" onPress={() => void retry()} />
      </Card>
    </ScrollView>
  );
}

export default function RootLayout() {
  const scheme = useColorScheme();
  const c = usePalette();
  const { loaded } = useSession();
  const engineUA = useEngineUA();

  useEffect(() => {
    if (loaded) void SplashScreen.hideAsync();
  }, [loaded]);
  // Safety net: never leave anyone on the splash screen.
  useEffect(() => {
    const timer = setTimeout(() => void SplashScreen.hideAsync(), 4000);
    return () => clearTimeout(timer);
  }, []);

  const base = scheme === "dark" ? DarkTheme : DefaultTheme;
  const theme = { ...base, colors: { ...base.colors, primary: c.indigo, background: c.bg, card: c.card, text: c.ink, border: c.line } };

  return (
    <ThemeProvider value={theme}>
      <StatusBar style={scheme === "dark" ? "light" : "dark"} />
      <Stack screenOptions={{ headerTitleStyle: { fontWeight: "700" }, contentStyle: { backgroundColor: c.bg } }}>
        <Stack.Screen name="index" options={{ title: "Zentanee Lister" }} />
        <Stack.Screen name="pair" options={{ title: "Connect this phone" }} />
        <Stack.Screen name="job/[id]" options={{ title: "Post to Marketplace" }} />
        <Stack.Screen name="settings" options={{ title: "Settings" }} />
      </Stack>
      {/* Learns the WebView engine version once, for a current desktop user agent. */}
      {!engineUA && (
        <View style={{ height: 0, width: 0, overflow: "hidden" }} pointerEvents="none">
          <WebView source={{ html: PROBE_HTML }} onMessage={(e) => setEngineUA(e.nativeEvent.data)} />
        </View>
      )}
    </ThemeProvider>
  );
}
