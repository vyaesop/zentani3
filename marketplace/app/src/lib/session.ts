import * as SecureStore from "expo-secure-store";
import { useEffect, useSyncExternalStore } from "react";

const TOKEN_KEY = "lister.token";
const NAME_KEY = "lister.name";

// An external store read through useSyncExternalStore. Components must never
// read these module variables directly during render: the React Compiler
// treats such reads as constant and would cache the first value forever (the
// 1.0.0 APK stayed on the splash screen because of exactly that).
type Snapshot = { loaded: boolean; token: string | null };
let snapshot: Snapshot = { loaded: false, token: null };
let loading: Promise<string | null> | null = null;
const listeners = new Set<() => void>();

function setSnapshot(next: Snapshot) {
  snapshot = next;
  listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

const getSnapshot = () => snapshot;

export function loadSession(): Promise<string | null> {
  if (snapshot.loaded) return Promise.resolve(snapshot.token);
  loading ??= (async () => {
    let token: string | null = null;
    try {
      token = await SecureStore.getItemAsync(TOKEN_KEY);
    } catch {
      token = null;
    }
    setSnapshot({ loaded: true, token });
    return token;
  })();
  return loading;
}

/** For non-React code (the API client). */
export function currentToken(): string | null {
  return snapshot.token;
}

export async function saveSession(newToken: string, deviceName: string): Promise<void> {
  await SecureStore.setItemAsync(TOKEN_KEY, newToken);
  await SecureStore.setItemAsync(NAME_KEY, deviceName);
  setSnapshot({ loaded: true, token: newToken });
}

export async function clearSession(): Promise<void> {
  setSnapshot({ loaded: true, token: null });
  try {
    await SecureStore.deleteItemAsync(TOKEN_KEY);
  } catch {
    /* already gone */
  }
}

export async function savedDeviceName(): Promise<string | null> {
  try {
    return await SecureStore.getItemAsync(NAME_KEY);
  } catch {
    return null;
  }
}

/** { loaded, token }, re-rendering whenever the session changes. */
export function useSession(): Snapshot {
  const current = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  useEffect(() => {
    void loadSession();
  }, []);
  return current;
}
