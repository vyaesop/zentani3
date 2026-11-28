import { nowIso } from "./lib";
import type { Env } from "./types";

const escapeHtml = (value: string) => value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

export { escapeHtml };

/** Sends to the owner's alert chat. Never throws: alerts must not break the API. */
export async function sendAlert(env: Env, html: string): Promise<boolean> {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_ALERT_CHAT_ID) return false;
  try {
    const response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        chat_id: env.TELEGRAM_ALERT_CHAT_ID,
        text: html.slice(0, 4000),
        parse_mode: "HTML",
        link_preview_options: { is_disabled: true },
      }),
    });
    return response.ok;
  } catch (error) {
    console.error("telegram alert failed", error);
    return false;
  }
}

/** Sends at most once per `windowHours` for the same key. */
export async function sendThrottledAlert(env: Env, key: string, html: string, windowHours: number): Promise<boolean> {
  const cutoff = new Date(Date.now() - windowHours * 3_600_000).toISOString();
  const now = nowIso();
  // Claim the slot first so concurrent requests don't both send.
  const claimed = await env.DB.prepare(
    `INSERT INTO alerts (key, sent_at) VALUES (?1, ?2)
     ON CONFLICT(key) DO UPDATE SET sent_at = ?2 WHERE alerts.sent_at < ?3`,
  )
    .bind(key, now, cutoff)
    .run();
  if (claimed.meta.changes !== 1) return false;
  return sendAlert(env, html);
}
