export interface Env {
  DB: D1Database;
  ASSETS: Fetcher;
  /** Shared with Django (MARKETPLACE_SYNC_SECRET); signs /v1/hooks/django. */
  WEBHOOK_SECRET: string;
  /** Admin bot token, for failure alerts and "new item" pings. Optional. */
  TELEGRAM_BOT_TOKEN?: string;
  TELEGRAM_ALERT_CHAT_ID?: string;
  /** Listings per device per Addis day, unless the device has its own. */
  DAILY_LIMIT: string;
  /** Minimum minutes between two listings from the same device. */
  MIN_GAP_MINUTES: string;
  /** "1" to ping Telegram when a new item joins the queue. */
  NOTIFY_NEW_JOBS: string;
  /** Where /download/zentanee-lister.apk redirects (a GitHub release asset). */
  APK_URL?: string;
}

/** What the phone needs to fill a Marketplace listing. Built by Django. */
export interface ListingData {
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
  /** "site" (Django Product) or "supplier" (supplier photos, no website product). */
  source: "site" | "supplier";
}

export interface Device {
  id: string;
  name: string;
  platform: string;
  telegram_user_id: number | null;
  daily_limit: number | null;
  last_seen_at: string | null;
}

export type JobKind = "list" | "mark_sold";
export type JobStatus = "queued" | "claimed" | "done" | "cancelled" | "failed";

export interface JobRow {
  id: string;
  product_id: number;
  kind: JobKind;
  status: JobStatus;
  device_id: string | null;
  claimed_at: string | null;
  finished_at: string | null;
  attempts: number;
  note: string | null;
  created_at: string;
  updated_at: string;
}

export interface Pacing {
  listedToday: number;
  dailyLimit: number;
  minGapMinutes: number;
  nextAllowedAt: string | null;
  canList: boolean;
}

export type AppEnv = { Bindings: Env; Variables: { device: Device } };
