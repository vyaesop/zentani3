import type { ReactNode } from "react";
import { ActivityIndicator, Pressable, StyleSheet, Text, View, useColorScheme, type StyleProp, type ViewStyle } from "react-native";

// Zentanee palette: ink, indigo accent, green for success. No red or yellow.
const LIGHT = {
  ink: "#16161f",
  muted: "#5d5d6e",
  line: "#dcdce6",
  bg: "#f6f6fa",
  card: "#ffffff",
  indigo: "#2f2f8f",
  indigoSoft: "#e8e8f8",
  onIndigo: "#ffffff",
  green: "#1d6b46",
  greenSoft: "#e3f2ea",
};
const DARK: typeof LIGHT = {
  ink: "#ececf4",
  muted: "#a4a4b8",
  line: "#34344a",
  bg: "#101018",
  card: "#1a1a26",
  indigo: "#9d9dff",
  indigoSoft: "#26264a",
  onIndigo: "#10101a",
  green: "#7fd6a8",
  greenSoft: "#173327",
};
export type Palette = typeof LIGHT;

export function usePalette(): Palette {
  return useColorScheme() === "dark" ? DARK : LIGHT;
}

export function Card({ children, style, tone }: { children: ReactNode; style?: StyleProp<ViewStyle>; tone?: "accent" | "success" }) {
  const c = usePalette();
  const bg = tone === "accent" ? c.indigoSoft : tone === "success" ? c.greenSoft : c.card;
  return <View style={[styles.card, { backgroundColor: bg, borderColor: tone ? bg : c.line }, style]}>{children}</View>;
}

export function Button({
  label,
  onPress,
  kind = "secondary",
  disabled,
  busy,
  small,
  style,
}: {
  label: string;
  onPress: () => void;
  kind?: "primary" | "secondary" | "ghost";
  disabled?: boolean;
  busy?: boolean;
  small?: boolean;
  style?: StyleProp<ViewStyle>;
}) {
  const c = usePalette();
  const primary = kind === "primary";
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: !!(disabled || busy) }}
      onPress={onPress}
      disabled={disabled || busy}
      style={({ pressed }) => [
        styles.button,
        small && styles.small,
        {
          backgroundColor: primary ? c.indigo : kind === "ghost" ? "transparent" : c.card,
          borderColor: kind === "ghost" ? "transparent" : c.indigo,
          opacity: disabled ? 0.5 : pressed ? 0.75 : 1,
        },
        style,
      ]}
    >
      {busy ? (
        <ActivityIndicator color={primary ? c.onIndigo : c.indigo} />
      ) : (
        <Text style={[styles.buttonText, small && { fontSize: 14 }, { color: primary ? c.onIndigo : c.indigo }]}>{label}</Text>
      )}
    </Pressable>
  );
}

export function T({
  children,
  kind = "body",
  style,
  numberOfLines,
}: {
  children: ReactNode;
  kind?: "title" | "h2" | "body" | "muted" | "label" | "success";
  style?: StyleProp<import("react-native").TextStyle>;
  numberOfLines?: number;
}) {
  const c = usePalette();
  const color = kind === "muted" || kind === "label" ? c.muted : kind === "success" ? c.green : c.ink;
  return (
    <Text numberOfLines={numberOfLines} style={[styles[kind], { color }, style]}>
      {children}
    </Text>
  );
}

export function Badge({ label, tone = "accent" }: { label: string; tone?: "accent" | "success" }) {
  const c = usePalette();
  return (
    <View style={[styles.badge, { backgroundColor: tone === "success" ? c.greenSoft : c.indigoSoft }]}>
      <Text style={[styles.badgeText, { color: tone === "success" ? c.green : c.indigo }]}>{label}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  card: { borderWidth: 1, borderRadius: 14, padding: 16, gap: 10 },
  button: { minHeight: 48, borderRadius: 10, borderWidth: 1, paddingHorizontal: 16, alignItems: "center", justifyContent: "center" },
  small: { minHeight: 38, paddingHorizontal: 12 },
  buttonText: { fontSize: 16, fontWeight: "600" },
  title: { fontSize: 22, fontWeight: "700" },
  h2: { fontSize: 17, fontWeight: "700" },
  body: { fontSize: 15, lineHeight: 21 },
  muted: { fontSize: 14, lineHeight: 20 },
  label: { fontSize: 12, fontWeight: "700", textTransform: "uppercase", letterSpacing: 0.4 },
  success: { fontSize: 14, fontWeight: "600" },
  badge: { alignSelf: "flex-start", borderRadius: 99, paddingHorizontal: 8, paddingVertical: 2 },
  badgeText: { fontSize: 12, fontWeight: "700" },
});
