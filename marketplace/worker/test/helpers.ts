import { env, exports } from "cloudflare:workers";

import { hmacSha256Hex } from "../src/lib";

export const BASE = "https://lister.test";

export function product(id: number, overrides: Record<string, unknown> = {}) {
  return {
    id,
    sku: `SKU${id}`,
    title: `Test skirt ${id}`,
    price: 4500,
    description: "A test product.",
    images: [`https://res.cloudinary.com/demo/image/upload/p${id}.jpg`],
    sizes: ["S", "M"],
    color: "Black",
    material: "Polyester",
    brand: "",
    category: "Bottoms",
    url: `https://zentanee.vercel.app/product/p${id}/`,
    ...overrides,
  };
}

export async function hook(body: unknown, opts: { secret?: string; ts?: number } = {}) {
  const raw = JSON.stringify(body);
  const ts = String(opts.ts ?? Math.floor(Date.now() / 1000));
  const sig = await hmacSha256Hex(opts.secret ?? env.WEBHOOK_SECRET, `${ts}.${raw}`);
  return exports.default.fetch(
    new Request(`${BASE}/v1/hooks/django`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-zent-timestamp": ts, "x-zent-signature": sig },
      body: raw,
    }),
  );
}

export async function api(token: string | null, method: string, path: string, body?: unknown) {
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (token) headers.authorization = `Bearer ${token}`;
  return exports.default.fetch(
    new Request(`${BASE}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) }),
  );
}

/** Issues a pairing code through the Django hook and redeems it. */
export async function pairDevice(name = "Test phone"): Promise<{ token: string; id: string }> {
  const issued = (await (await hook({ event: "pairing.create", telegram_user_id: 1, label: name })).json()) as { code: string };
  const paired = (await (await api(null, "POST", "/v1/pair", { code: issued.code, name, platform: "android" })).json()) as {
    token: string;
    device: { id: string };
  };
  return { token: paired.token, id: paired.device.id };
}

export async function queue(token: string) {
  return (await (await api(token, "GET", "/v1/queue")).json()) as {
    list: Array<{ job: { id: string; product_id: number; status: string }; product: { title: string }; live: boolean }>;
    markSold: Array<{ job: { id: string; product_id: number; status: string } }>;
    pacing: { listedToday: number; dailyLimit: number; canList: boolean; nextAllowedAt: string | null };
  };
}

/** Lets a device list again immediately (pacing is tested separately). */
export async function clearPacing(deviceId: string) {
  await env.DB.prepare(`UPDATE listings SET listed_at = '2000-01-01T00:00:00.000Z' WHERE device_id = ?`).bind(deviceId).run();
}
