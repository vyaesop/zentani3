import { API_BASE } from "./config";
import { clearSession, currentToken } from "./session";

export interface Product {
  id: number;
  sku: string;
  title: string;
  price: number;
  description: string;
  images: string[];
  sizes: string[];
  color: string;
  material: string;
  brand: string;
  category: string;
  url: string;
  /** "supplier": straight from a supplier's Telegram post, with their photos. */
  source?: "site" | "supplier";
}

export interface Job {
  id: string;
  product_id: number;
  kind: "list" | "mark_sold";
  status: "queued" | "claimed" | "done" | "cancelled" | "failed";
  device_id: string | null;
  attempts: number;
  note: string | null;
}

export interface QueueItem {
  job: Job;
  product: Product;
  live: boolean;
}

export interface Pacing {
  listedToday: number;
  dailyLimit: number;
  minGapMinutes: number;
  nextAllowedAt: string | null;
  canList: boolean;
}

export interface Queue {
  list: QueueItem[];
  markSold: QueueItem[];
  pacing: Pacing;
}

/** Fill instructions served by the Worker (src/recipe.ts there). */
export interface Recipe {
  version: number;
  createUrl: string;
  sellingUrl: string;
  fields: Record<string, { labels: string[]; want?: string[]; search?: string; currencyOk?: string[]; currencyBad?: string[] }>;
  categoryOverrides: Record<string, string[]>;
  publishedUrlPatterns: string[];
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public body: Record<string, unknown> | null,
  ) {
    super(typeof body?.error === "string" ? body.error : `HTTP ${status}`);
  }
}

const TIMEOUT_MS = 20_000;

export async function api<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  const token = currentToken();
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    });
  } catch {
    throw new ApiError(0, { error: "network" });
  } finally {
    clearTimeout(timer);
  }
  let data: Record<string, unknown> | null = null;
  try {
    data = (await res.json()) as Record<string, unknown>;
  } catch {
    /* empty body */
  }
  if (res.status === 401 && path !== "/v1/pair") {
    await clearSession(); // the root layout sends the user back to pairing
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data as T;
}

// ── small caches shared by screens ─────────────────────────────────────────

let lastQueue: Queue | null = null;
export async function fetchQueue(): Promise<Queue> {
  lastQueue = await api<Queue>("GET", "/v1/queue");
  return lastQueue;
}
export function cachedItem(jobId: string): QueueItem | undefined {
  return lastQueue ? [...lastQueue.list, ...lastQueue.markSold].find((i) => i.job.id === jobId) : undefined;
}

let recipeCache: { recipe: Recipe; at: number } | null = null;
export async function fetchRecipe(): Promise<Recipe> {
  if (recipeCache && Date.now() - recipeCache.at < 10 * 60_000) return recipeCache.recipe;
  const recipe = await api<Recipe>("GET", "/v1/recipe");
  recipeCache = { recipe, at: Date.now() };
  return recipe;
}

/** Fire-and-forget telemetry; never throws. */
export function report(kind: string, data: Record<string, unknown>): void {
  api("POST", "/v1/events", { kind, ...data }).catch(() => {});
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 0) return "No internet connection. Try again.";
    if (error.status === 429) return "You've reached the posting pace for now. Try again later.";
    if (error.status === 409) return "Someone else is already working on this item.";
    if (error.status === 401) return "This phone was disconnected. Pair it again.";
  }
  return "Something went wrong. Try again.";
}
