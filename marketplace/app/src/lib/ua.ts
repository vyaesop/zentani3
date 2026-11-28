// Facebook's desktop site is the form that takes birr, all photos and plain
// labels (phase 0, 2026-11-28). Present a plain desktop Chrome user agent built
// from the phone's real WebView engine version, so it never looks stale.
//
// The engine version is an external store read with useSyncExternalStore; never
// read it directly during render (the React Compiler would cache it).

import { useSyncExternalStore } from "react";

let engineUA: string | null = null;
const listeners = new Set<() => void>();

export function setEngineUA(ua: string) {
  if (engineUA === ua) return;
  engineUA = ua;
  listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

const getEngineUA = () => engineUA;

export function useEngineUA(): string | null {
  return useSyncExternalStore(subscribe, getEngineUA, getEngineUA);
}

export function desktopUA(ua: string | null): string {
  const major = ua?.match(/Chrome\/(\d+)/)?.[1] ?? "143";
  return `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Safari/537.36`;
}

export const PROBE_HTML =
  "<html><body><script>window.ReactNativeWebView.postMessage(navigator.userAgent)</script></body></html>";
