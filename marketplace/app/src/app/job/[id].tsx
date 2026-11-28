// One queue item: post it to Marketplace (list) or mark it sold (mark_sold).
//
// Facebook runs inside a WebView with a desktop user agent. For a listing, the
// app fills the form automatically as soon as it appears; the person checks it
// and taps Next and Publish in Facebook themselves. When the page lands on
// "Your listings", the app asks "Did it publish?" and records it.

import { Stack, router, useLocalSearchParams } from "expo-router";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, Alert, Pressable, ScrollView, StyleSheet, View } from "react-native";
import { WebView as RawWebView, type WebViewMessageEvent, type WebViewProps } from "react-native-webview";

import { Button, Card, T, usePalette } from "@/components/ui";
import { ApiError, api, cachedItem, errorMessage, fetchQueue, fetchRecipe, report, type QueueItem, type Recipe } from "@/lib/api";
import { downloadImages, type ImagePayload } from "@/lib/images";
import { BRIDGE, SCRIPT_VERSION, fillCall, findListingCall, highlightCall } from "@/lib/inject";
import { desktopUA, useEngineUA } from "@/lib/ua";

// v14's typings omit `ref`; at runtime the component forwards one.
type WebViewHandle = { injectJavaScript: (script: string) => void };
const WebView = RawWebView as unknown as React.ComponentType<WebViewProps & { ref?: React.Ref<WebViewHandle> }>;

type Step = { field: string; status: "ok" | "fail" | "check"; detail: string };

const LOGIN_URL = /\/login|checkpoint|two_step|\/recover|\/r\.php|\/reg\//i;

function useDesktopUA(): string {
  return desktopUA(useEngineUA());
}

function claimMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 429) {
    const pacing = error.body?.pacing as { listedToday?: number; dailyLimit?: number } | undefined;
    return pacing && pacing.listedToday !== undefined && pacing.listedToday >= (pacing.dailyLimit ?? 0)
      ? "You've reached today's posting limit. More tomorrow."
      : "Too soon after your last post. Facebook flags fast posting, so wait a little.";
  }
  return errorMessage(error);
}

export default function JobScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const c = usePalette();
  const ua = useDesktopUA();
  const web = useRef<WebViewHandle>(null);

  const [item, setItem] = useState<QueueItem | null>(() => cachedItem(id) ?? null);
  const [problem, setProblem] = useState<string | null>(null);
  const [recipe, setRecipe] = useState<Recipe | null>(null);
  const [images, setImages] = useState<ImagePayload[] | null>(null);
  const [photoNote, setPhotoNote] = useState<string | null>(null);
  const [source, setSource] = useState<{ uri: string; n: number } | null>(null);
  const [pageUrl, setPageUrl] = useState("");
  const [pageReady, setPageReady] = useState(false);
  const [steps, setSteps] = useState<Step[]>([]);
  const [filling, setFilling] = useState(false);
  const [askPublished, setAskPublished] = useState(false);
  const [saving, setSaving] = useState(false);
  const [highlighted, setHighlighted] = useState<boolean | null>(null);
  const [panelOpen, setPanelOpen] = useState(true);
  const [filled, setFilled] = useState(false); // render copy of filledOnce

  const claimed = useRef(false);
  const finished = useRef(false);
  const filledOnce = useRef(false);
  const autoFilled = useRef(false);
  const redirects = useRef(0);
  const listingIdWaiter = useRef<((id: string | null) => void) | null>(null);

  const isList = item?.job.kind === "list";
  const onCreateForm = pageUrl.includes("/marketplace/create");
  const onLogin = LOGIN_URL.test(pageUrl);

  // ── claim, recipe, photos ────────────────────────────────────────────────
  useEffect(() => {
    let alive = true;
    (async () => {
      let it = cachedItem(id);
      if (!it) {
        try {
          await fetchQueue();
        } catch {
          /* handled below */
        }
        it = cachedItem(id);
      }
      if (!alive) return;
      if (!it) return setProblem("This item is no longer in the queue.");
      setItem(it);
      try {
        await api("POST", `/v1/jobs/${id}/claim`);
        claimed.current = true;
      } catch (e) {
        if (alive) setProblem(claimMessage(e));
        return;
      }
      let r: Recipe;
      try {
        r = await fetchRecipe();
      } catch (e) {
        if (alive) setProblem(errorMessage(e));
        return;
      }
      if (!alive) return;
      setRecipe(r);
      setSource({ uri: it.job.kind === "list" ? r.createUrl : r.sellingUrl, n: 0 });
      if (it.job.kind === "list") {
        setPhotoNote(`Downloading photos 0/${it.product.images.length}`);
        downloadImages(it.product.sku, it.product.images, (done) => alive && setPhotoNote(`Downloading photos ${done}/${it.product.images.length}`))
          .then((imgs) => {
            if (!alive) return;
            setImages(imgs);
            setPhotoNote(null);
          })
          .catch(() => alive && setPhotoNote("Photos didn't download. Check your internet, then go back and open the item again."));
      }
    })();
    return () => {
      alive = false;
      // Leaving without finishing hands the item back to the pool.
      if (claimed.current && !finished.current) api("POST", `/v1/jobs/${id}/release`).catch(() => {});
    };
  }, [id]);

  const go = useCallback((uri: string) => setSource((s) => ({ uri, n: (s?.n ?? 0) + 1 })), []);

  const runFill = useCallback(() => {
    if (!item || !recipe || !images) return;
    filledOnce.current = true;
    setFilled(true);
    setSteps([]);
    setFilling(true);
    setPanelOpen(true);
    const p = item.product;
    web.current?.injectJavaScript(
      fillCall(
        { title: p.title, price: p.price, description: p.description, images, sizes: p.sizes, color: p.color, brand: p.brand, sku: p.sku, category: p.category },
        recipe,
      ),
    );
    setTimeout(() => setFilling(false), 90_000);
  }, [item, recipe, images]);

  // Fill automatically the first time the form and the photos are both ready.
  useEffect(() => {
    if (isList && pageReady && onCreateForm && images && recipe && !autoFilled.current) {
      autoFilled.current = true;
      runFill();
    }
  }, [isList, pageReady, onCreateForm, images, recipe, runFill]);

  const publishedPage = useCallback(
    (url: string) => !!recipe && recipe.publishedUrlPatterns.some((p) => new RegExp(p, "i").test(url)),
    [recipe],
  );

  const onUrl = useCallback(
    (url: string) => {
      setPageUrl(url);
      if (!recipe || !item) return;
      if (LOGIN_URL.test(url)) return; // let them log in
      if (item.job.kind === "list") {
        if (filledOnce.current && publishedPage(url)) {
          setAskPublished(true);
          return;
        }
        // After logging in Facebook lands on the feed: bring them back to the form.
        if (!url.includes("/marketplace/create") && !filledOnce.current && redirects.current < 3) {
          redirects.current++;
          go(recipe.createUrl);
        }
      } else if (!url.includes("/marketplace/you/selling") && redirects.current < 3) {
        redirects.current++;
        go(recipe.sellingUrl);
      }
    },
    [recipe, item, publishedPage, go],
  );

  const onMessage = (event: WebViewMessageEvent) => {
    let msg: any;
    try {
      msg = JSON.parse(event.nativeEvent.data);
    } catch {
      return;
    }
    switch (msg.type) {
      case "ready":
        setPageReady(true);
        onUrl(msg.url);
        if (item?.job.kind === "mark_sold" && String(msg.url).includes("/marketplace/you/selling")) {
          web.current?.injectJavaScript(highlightCall(item.product.title));
        }
        break;
      case "url":
        onUrl(msg.url);
        break;
      case "step":
        setSteps((s) => [...s, msg.step]);
        break;
      case "fillDone": {
        setFilling(false);
        const results = msg.results as Step[];
        const failed = results.some((r) => r.status === "fail");
        report("fill", {
          job_id: id,
          script_version: SCRIPT_VERSION,
          recipe_version: recipe?.version,
          results,
          ...(failed ? { inspect: msg.inspect } : {}),
        });
        break;
      }
      case "listingId":
        listingIdWaiter.current?.(msg.id ?? null);
        break;
      case "highlight":
        setHighlighted(!!msg.found);
        break;
      case "error":
        setSteps((s) => [...s, { field: `error (${msg.where})`, status: "fail", detail: String(msg.msg) }]);
        setFilling(false);
        break;
    }
  };

  // ── finishing ────────────────────────────────────────────────────────────
  const complete = async (fbListingId: string | null) => {
    setSaving(true);
    try {
      const reply = await api<{ follow_up: string | null }>("POST", `/v1/jobs/${id}/complete`, { fb_listing_id: fbListingId });
      finished.current = true;
      report(isList ? "published" : "marked_sold", { job_id: id, fb_listing_id: fbListingId });
      if (reply.follow_up === "mark_sold") {
        Alert.alert("Saved", "This item left the zentanee site while you were posting. It is now under Mark sold.");
      }
      router.back();
    } catch (e) {
      Alert.alert("Couldn't save", `${errorMessage(e)} Facebook already has the listing, so try Save again.`);
    } finally {
      setSaving(false);
    }
  };

  const confirmPublished = async () => {
    if (!item) return;
    setSaving(true);
    const listingId = await new Promise<string | null>((resolve) => {
      const timer = setTimeout(() => resolve(null), 9000);
      listingIdWaiter.current = (value) => {
        clearTimeout(timer);
        resolve(value);
      };
      web.current?.injectJavaScript(findListingCall(item.product.title));
    });
    listingIdWaiter.current = null;
    await complete(listingId);
  };

  const fail = () => {
    const send = (note: string) => {
      api("POST", `/v1/jobs/${id}/fail`, { note: `${note} | url ${pageUrl.slice(0, 120)}` })
        .catch(() => {})
        .finally(() => {
          finished.current = true;
          router.back();
        });
    };
    Alert.alert("What went wrong?", "This helps fix it. The item goes back to the queue.", [
      { text: "The form didn't fill right", onPress: () => send("form did not fill right") },
      { text: "Facebook blocked or warned me", onPress: () => send("facebook blocked or warned") },
      { text: "Something else", onPress: () => send("other") },
      { text: "Cancel", style: "cancel" },
    ]);
  };

  const skip = () => {
    Alert.alert(
      "Skip this item?",
      "It leaves the list on every phone and won't come back. Use this for posts you don't want to sell.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Skip it",
          style: "destructive",
          onPress: () => {
            api("POST", `/v1/jobs/${id}/skip`, {})
              .then(() => {
                finished.current = true;
                router.back();
              })
              .catch((e) => Alert.alert("Couldn't skip", errorMessage(e)));
          },
        },
      ],
    );
  };

  // ── render ───────────────────────────────────────────────────────────────
  const title = item?.product.title ?? "Marketplace";

  if (problem) {
    return (
      <View style={styles.center}>
        <Stack.Screen options={{ title }} />
        <Card>
          <T>{problem}</T>
          <Button label="Back to the queue" onPress={() => router.back()} />
        </Card>
      </View>
    );
  }
  if (!item || !source) {
    return (
      <View style={styles.center}>
        <Stack.Screen options={{ title }} />
        <ActivityIndicator color={c.indigo} />
        <T kind="muted">Getting it ready…</T>
      </View>
    );
  }

  let status: string;
  if (onLogin) status = "Log in to Facebook below. The app comes back to the form after.";
  else if (!isList) {
    status =
      highlighted === true
        ? "The listing is outlined below. Tap ⋯ on it and choose Mark as sold, then tap Done."
        : highlighted === false
          ? `Find "${item.product.title}" in your listings, tap ⋯ and choose Mark as sold. Then tap Done.`
          : "Opening your Marketplace listings…";
  } else if (askPublished) status = "Did Facebook publish it?";
  else if (photoNote) status = photoNote;
  else if (filling) status = "Filling the form…";
  else if (filled) status = "Check the form, then tap Next and Publish in Facebook.";
  else status = "Opening the Marketplace form…";

  const okCount = steps.filter((s) => s.status === "ok").length;

  return (
    <View style={{ flex: 1 }}>
      <Stack.Screen options={{ title: isList ? title : "Mark sold" }} />
      <View style={[styles.status, { backgroundColor: c.indigoSoft }]}>
        {(filling || (!!photoNote && !photoNote.startsWith("Photos didn't"))) && <ActivityIndicator color={c.indigo} />}
        <T style={{ flex: 1, fontWeight: "600", color: c.indigo }}>{status}</T>
      </View>
      {isList && !item.live && (
        <Card tone="accent" style={{ margin: 10 }}>
          <T>{"This item just left the zentanee site. Don't publish it; tap Not now."}</T>
        </Card>
      )}

      <WebView
        key={`web-${source.n}`}
        ref={web}
        source={{ uri: source.uri }}
        userAgent={ua}
        injectedJavaScript={BRIDGE}
        onMessage={onMessage}
        onNavigationStateChange={(s) => !s.loading && onUrl(s.url)}
        onShouldStartLoadWithRequest={(req) => /^(https?|about|blob|data):/i.test(req.url)}
        javaScriptEnabled
        domStorageEnabled
        thirdPartyCookiesEnabled
        setSupportMultipleWindows={false}
        originWhitelist={["*"]}
        setDisplayZoomControls={false}
        style={{ flex: 1 }}
      />

      <View style={[styles.panel, { backgroundColor: c.card, borderColor: c.line }]}>
        {askPublished ? (
          <View style={styles.actions}>
            <Button style={{ flex: 1 }} kind="primary" label="Yes, it's posted" onPress={confirmPublished} busy={saving} />
            <Button style={{ flex: 1 }} label="Not yet" onPress={() => setAskPublished(false)} />
          </View>
        ) : isList ? (
          <>
            {steps.length > 0 && (
              <Pressable onPress={() => setPanelOpen((o) => !o)} style={styles.panelHead}>
                <T kind="h2">{`Checklist · ${okCount}/${steps.length} ok`}</T>
                <T kind="muted">{panelOpen ? "Hide" : "Show"}</T>
              </Pressable>
            )}
            {panelOpen && steps.length > 0 && (
              <ScrollView style={{ maxHeight: 180 }}>
                {steps.map((s, i) => (
                  <View key={i} style={styles.step}>
                    <T style={{ width: 20, fontWeight: "800", color: s.status === "ok" ? c.green : s.status === "fail" ? c.ink : c.indigo }}>
                      {s.status === "ok" ? "✓" : s.status === "fail" ? "✗" : "?"}
                    </T>
                    <View style={{ flex: 1 }}>
                      <T style={{ fontWeight: "600", textTransform: "capitalize" }}>{s.field}</T>
                      {!!s.detail && <T kind="muted">{s.detail}</T>}
                    </View>
                  </View>
                ))}
              </ScrollView>
            )}
            <View style={styles.actions}>
              <Button style={{ flex: 1 }} small label="Fill again" onPress={runFill} disabled={!images || !onCreateForm || filling} />
              <Button style={{ flex: 1 }} small label="Couldn't post" onPress={fail} />
              <Button style={{ flex: 1 }} small label="Not now" onPress={() => router.back()} />
            </View>
            <View style={styles.actions}>
              <Button style={{ flex: 1 }} small kind="ghost" label="Skip this item" onPress={skip} />
              {filled && !filling && (
                <Button style={{ flex: 1 }} small kind="ghost" label="I published it already" onPress={() => setAskPublished(true)} />
              )}
            </View>
          </>
        ) : (
          <View style={styles.actions}>
            <Button style={{ flex: 1 }} kind="primary" label="Done, marked sold" onPress={() => complete(null)} busy={saving} />
            <Button style={{ flex: 1 }} label="Not now" onPress={() => router.back()} />
          </View>
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  center: { flex: 1, padding: 16, gap: 12, justifyContent: "center" },
  status: { flexDirection: "row", alignItems: "center", gap: 10, paddingHorizontal: 14, paddingVertical: 10 },
  panel: { borderTopWidth: 1, paddingHorizontal: 12, paddingTop: 8, paddingBottom: 12, gap: 8 },
  panelHead: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingVertical: 4 },
  step: { flexDirection: "row", gap: 8, paddingVertical: 4 },
  actions: { flexDirection: "row", gap: 8 },
});
