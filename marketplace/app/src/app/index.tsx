import { Image } from "expo-image";
import { Redirect, Stack, router, useFocusEffect } from "expo-router";
import { useCallback, useState } from "react";
import { FlatList, Pressable, RefreshControl, StyleSheet, View } from "react-native";

import { Badge, Button, Card, T, usePalette } from "@/components/ui";
import { errorMessage, fetchQueue, type Pacing, type Queue, type QueueItem } from "@/lib/api";
import { useSession } from "@/lib/session";

type Tab = "list" | "sold";

function PaceCard({ pacing }: { pacing: Pacing }) {
  let note: string;
  let ready = false;
  if (pacing.listedToday >= pacing.dailyLimit) note = "Daily limit reached. More tomorrow.";
  else if (pacing.nextAllowedAt) {
    note = `Next post after ${new Date(pacing.nextAllowedAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
  } else {
    note = "Ready to post";
    ready = true;
  }
  return (
    <Card style={styles.pace}>
      <T>
        Posted today <T style={{ fontWeight: "700" }}>{`${pacing.listedToday}/${pacing.dailyLimit}`}</T>
      </T>
      <T kind={ready ? "success" : "muted"}>{note}</T>
    </Card>
  );
}

function Row({ item, tab }: { item: QueueItem; tab: Tab }) {
  const c = usePalette();
  return (
    <Pressable
      accessibilityRole="button"
      onPress={() => router.push({ pathname: "/job/[id]", params: { id: item.job.id } })}
      style={({ pressed }) => [styles.row, { backgroundColor: c.card, borderColor: c.line, opacity: pressed ? 0.8 : 1 }]}
    >
      <Image source={item.product.images[0]} style={[styles.thumb, { backgroundColor: c.line }]} contentFit="cover" transition={150} />
      <View style={{ flex: 1, gap: 4 }}>
        <T style={{ fontWeight: "600" }} numberOfLines={2}>
          {item.product.title}
        </T>
        <T kind="muted">{`${item.product.price.toLocaleString("en-US")} Br · ${item.product.sku}`}</T>
        <View style={{ flexDirection: "row", gap: 6 }}>
          {item.job.status === "claimed" && <Badge label="In progress" />}
          {item.product.source === "supplier" && <Badge label="Supplier photos" />}
          {tab === "list" && !item.live && <Badge label="Left the site" tone="success" />}
        </View>
      </View>
    </Pressable>
  );
}

export default function QueueScreen() {
  const { loaded, token } = useSession();
  const [queue, setQueue] = useState<Queue | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [tab, setTab] = useState<Tab>("list");

  const load = useCallback(async () => {
    try {
      setQueue(await fetchQueue());
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useFocusEffect(
    useCallback(() => {
      if (token) void load();
    }, [token, load]),
  );

  if (!loaded) return null;
  if (!token) return <Redirect href="/pair" />;

  const items = queue ? (tab === "list" ? queue.list : queue.markSold) : [];

  return (
    <>
      <Stack.Screen options={{ headerRight: () => <Button small kind="ghost" label="Settings" onPress={() => router.push("/settings")} /> }} />
      <FlatList
        contentContainerStyle={styles.list}
        data={items}
        keyExtractor={(item) => item.job.id}
        renderItem={({ item }) => <Row item={item} tab={tab} />}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={async () => {
              setRefreshing(true);
              await load();
              setRefreshing(false);
            }}
          />
        }
        ListHeaderComponent={
          <View style={{ gap: 12 }}>
            {error && (
              <Card tone="accent">
                <T>{error}</T>
                <Button small label="Try again" onPress={load} />
              </Card>
            )}
            {queue && <PaceCard pacing={queue.pacing} />}
            <View style={styles.tabs}>
              <Button
                style={{ flex: 1 }}
                kind={tab === "list" ? "primary" : "secondary"}
                label={`To post${queue ? ` (${queue.list.length})` : ""}`}
                onPress={() => setTab("list")}
              />
              <Button
                style={{ flex: 1 }}
                kind={tab === "sold" ? "primary" : "secondary"}
                label={`Mark sold${queue ? ` (${queue.markSold.length})` : ""}`}
                onPress={() => setTab("sold")}
              />
            </View>
          </View>
        }
        ListEmptyComponent={
          queue ? (
            <Card style={{ alignItems: "center" }}>
              <T kind="muted">{tab === "list" ? "Nothing waiting to post. Pull down to refresh." : "Nothing to mark sold."}</T>
            </Card>
          ) : undefined
        }
      />
    </>
  );
}

const styles = StyleSheet.create({
  list: { padding: 16, gap: 12 },
  pace: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingVertical: 12 },
  tabs: { flexDirection: "row", gap: 10 },
  row: { flexDirection: "row", gap: 12, alignItems: "center", borderWidth: 1, borderRadius: 14, padding: 10 },
  thumb: { width: 72, height: 90, borderRadius: 8 },
});
