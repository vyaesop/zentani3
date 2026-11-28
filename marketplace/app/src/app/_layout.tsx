import { DarkTheme, DefaultTheme, Stack, ThemeProvider } from "expo-router";
import * as SplashScreen from "expo-splash-screen";
import { StatusBar } from "expo-status-bar";
import { useEffect } from "react";
import { View, useColorScheme } from "react-native";
import { WebView } from "react-native-webview";

import { usePalette } from "@/components/ui";
import { useSession } from "@/lib/session";
import { PROBE_HTML, getEngineUA, setEngineUA } from "@/lib/ua";

void SplashScreen.preventAutoHideAsync();

export default function RootLayout() {
  const scheme = useColorScheme();
  const c = usePalette();
  const { loaded } = useSession();

  useEffect(() => {
    if (loaded) void SplashScreen.hideAsync();
  }, [loaded]);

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
      {!getEngineUA() && (
        <View style={{ height: 0, width: 0, overflow: "hidden" }} pointerEvents="none">
          <WebView source={{ html: PROBE_HTML }} onMessage={(e) => setEngineUA(e.nativeEvent.data)} />
        </View>
      )}
    </ThemeProvider>
  );
}
