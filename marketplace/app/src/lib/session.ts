import * as SecureStore from "expo-secure-store";
import { useEffect, useState } from "react";

const TOKEN_KEY = "lister.token";
const NAME_KEY = "lister.name";

let token: string | null = null;
let loaded = false;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((fn) => fn());

export async function loadSession(): Promise<string | null> {
  if (!loaded) {
    try {
      token = await SecureStore.getItemAsync(TOKEN_KEY);
    } catch {
      token = null;
    }
    loaded = true;
    emit();
  }
  return token;
}

export function currentToken(): string | null {
  return token;
}

export async function saveSession(newToken: string, deviceName: string): Promise<void> {
  token = newToken;
  loaded = true;
  await SecureStore.setItemAsync(TOKEN_KEY, newToken);
  await SecureStore.setItemAsync(NAME_KEY, deviceName);
  emit();
}

export async function clearSession(): Promise<void> {
  token = null;
  loaded = true;
  emit();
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

/** { loaded, token } that re-renders when the session changes. */
export function useSession() {
  const [, force] = useState(0);
  useEffect(() => {
    const fn = () => force((n) => n + 1);
    listeners.add(fn);
    void loadSession();
    return () => {
      listeners.delete(fn);
    };
  }, []);
  return { loaded, token };
}
