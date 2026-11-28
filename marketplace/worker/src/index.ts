// Zentanee Marketplace lister API.
//
//   /v1/hooks/django   Django -> queue (HMAC signed): product changes, pairing codes
//   /v1/pair           phone/browser trades a one-time code for a device token
//   /v1/*              device API (Bearer token): queue, claim, complete, telemetry
//   everything else    the companion PWA (static assets in ./public)

import { Hono, type Context } from "hono";

import { newPairingCode, normalizePairingCode, nowIso, randomToken, sha256Hex, verifySignature } from "./lib";
import {
  claimJob,
  completeJob,
  failJob,
  pacingFor,
  productGone,
  productLive,
  queueFor,
  releaseJob,
  skipJob,
  stats,
  upsertProduct,
} from "./queue";
import { DEFAULT_RECIPE, parseRecipe, type Recipe } from "./recipe";
import { escapeHtml, sendAlert, sendThrottledAlert } from "./telegram";
import type { AppEnv, Device, Env } from "./types";
import { BadRequest, parseListingData } from "./validate";

const PAIRING_TTL_MINUTES = 15;
const KEY_FIELDS = new Set(["form", "photos", "title", "price", "category", "condition", "description"]);

const app = new Hono<AppEnv>();

app.onError((err, c) => {
  if (err instanceof BadRequest) return c.json({ error: "bad_request", detail: err.message }, 400);
  console.error("unhandled", err);
  return c.json({ error: "internal" }, 500);
});

async function readJson(c: Context<AppEnv>): Promise<Record<string, unknown>> {
  try {
    const body = await c.req.json();
    if (body && typeof body === "object" && !Array.isArray(body)) return body as Record<string, unknown>;
  } catch {
    /* fall through */
  }
  throw new BadRequest("body must be a JSON object");
}

async function currentRecipe(env: Env): Promise<Recipe> {
  const row = await env.DB.prepare(`SELECT value FROM config WHERE key = 'recipe'`).first<{ value: string }>();
  return parseRecipe(row?.value) ?? DEFAULT_RECIPE;
}

// ── Django webhook ─────────────────────────────────────────────────────────

app.post("/v1/hooks/django", async (c) => {
  const raw = await c.req.text();
  const ok = await verifySignature(
    c.env.WEBHOOK_SECRET,
    c.req.header("x-zent-timestamp"),
    c.req.header("x-zent-signature"),
    raw,
  );
  if (!ok) return c.json({ error: "bad_signature" }, 401);

  let body: Record<string, unknown>;
  try {
    body = JSON.parse(raw);
  } catch {
    throw new BadRequest("body must be JSON");
  }

  switch (body.event) {
    case "product.live": {
      const product = parseListingData(body.product);
      const result = await upsertProduct(c.env, product, true);
      // Supplier items are queued in bulk by the intake; only website products ping.
      if (result.action === "queued" && c.env.NOTIFY_NEW_JOBS === "1" && product.source === "site") {
        c.executionCtx.waitUntil(
          sendAlert(c.env, `🛍 New for Facebook Marketplace: <b>${escapeHtml(product.title)}</b> (${product.price.toLocaleString("en-US")} Br). Open the lister app to post it.`),
        );
      }
      return c.json({ ok: true, result });
    }

    case "product.gone": {
      const id = Number(body.product_id);
      if (!Number.isInteger(id) || id <= 0) throw new BadRequest("product_id must be a positive integer");
      await productGone(c.env, id);
      return c.json({ ok: true });
    }

    case "snapshot": {
      // The full list of live products: catches changes the event hooks missed.
      if (!Array.isArray(body.products)) throw new BadRequest("products must be an array");
      const products = body.products.map(parseListingData);
      const known = await c.env.DB.prepare(`SELECT COUNT(*) AS n FROM products WHERE source = 'site'`).first<{ n: number }>();
      // First sync ever: remember what is already on the site without queueing
      // all of it. Older products go out only via an explicit backfill.
      const baseline = (known?.n ?? 0) === 0 && body.baseline_if_empty !== false;
      const results = [];
      for (const product of products) results.push(await upsertProduct(c.env, product, true, { baseline }));
      const liveIds = new Set(products.map((p) => p.id));
      // Only website products: supplier-photo listings are managed by their own events.
      const { results: wasLive } = await c.env.DB.prepare(`SELECT id FROM products WHERE live = 1 AND source = 'site'`).all<{
        id: number;
      }>();
      let gone = 0;
      for (const { id } of wasLive) {
        if (!liveIds.has(id)) {
          await productGone(c.env, id);
          gone++;
        }
      }
      const queued = results.filter((r) => r.action === "queued").length;
      c.executionCtx.waitUntil(prune(c.env)); // the snapshot is daily: housekeeping rides along
      return c.json({ ok: true, baseline, received: products.length, queued, gone });
    }

    case "backfill": {
      // Queue specific already-known products (e.g. older stock) on purpose.
      if (!Array.isArray(body.product_ids)) throw new BadRequest("product_ids must be an array");
      const out = [];
      for (const raw of body.product_ids.slice(0, 200)) {
        const id = Number(raw);
        if (!Number.isInteger(id)) continue;
        const live = await c.env.DB.prepare(`SELECT live FROM products WHERE id = ?`).bind(id).first<{ live: number }>();
        if (live?.live !== 1) {
          out.push({ productId: id, action: "not_live" });
          continue;
        }
        out.push(await productLive(c.env, id, { force: true }));
      }
      return c.json({ ok: true, results: out });
    }

    case "pairing.create": {
      const code = newPairingCode();
      const expiresAt = new Date(Date.now() + PAIRING_TTL_MINUTES * 60_000).toISOString();
      const telegramUserId = Number.isInteger(body.telegram_user_id) ? (body.telegram_user_id as number) : null;
      const label = typeof body.label === "string" ? body.label.slice(0, 80) : "";
      await c.env.DB.prepare(`INSERT INTO pairing_codes (code_hash, telegram_user_id, label, expires_at) VALUES (?, ?, ?, ?)`)
        .bind(await sha256Hex(code), telegramUserId, label, expiresAt)
        .run();
      return c.json({ ok: true, code, expires_at: expiresAt, minutes: PAIRING_TTL_MINUTES });
    }

    case "recipe.set": {
      const json = JSON.stringify(body.recipe ?? null);
      if (!parseRecipe(json)) throw new BadRequest("recipe is invalid or has a pattern that does not compile");
      await c.env.DB.prepare(
        `INSERT INTO config (key, value, updated_at) VALUES ('recipe', ?1, ?2)
         ON CONFLICT(key) DO UPDATE SET value = ?1, updated_at = ?2`,
      )
        .bind(json, nowIso())
        .run();
      return c.json({ ok: true });
    }

    case "status":
      return c.json({ ok: true, stats: await stats(c.env) });

    default:
      throw new BadRequest("unknown event");
  }
});

// ── Pairing ────────────────────────────────────────────────────────────────

app.post("/v1/pair", async (c) => {
  const body = await readJson(c);
  const code = normalizePairingCode(String(body.code ?? ""));
  const name = String(body.name ?? "").trim().slice(0, 60) || "Phone";
  const platform = ["android", "ios", "web"].includes(String(body.platform)) ? String(body.platform) : "unknown";
  if (!/^[A-Z0-9]{4}-[A-Z0-9]{4}$/.test(code)) return c.json({ error: "bad_code" }, 400);

  const now = nowIso();
  const codeHash = await sha256Hex(code);
  // Single use: only the request that flips used_at wins.
  const used = await c.env.DB.prepare(
    `UPDATE pairing_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?`,
  )
    .bind(now, codeHash, now)
    .run();
  if (used.meta.changes !== 1) return c.json({ error: "bad_code" }, 400);

  const pairing = await c.env.DB.prepare(`SELECT telegram_user_id FROM pairing_codes WHERE code_hash = ?`)
    .bind(codeHash)
    .first<{ telegram_user_id: number | null }>();
  const token = randomToken();
  const id = crypto.randomUUID();
  await c.env.DB.prepare(
    `INSERT INTO devices (id, name, platform, token_hash, telegram_user_id, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(id, name, platform, await sha256Hex(token), pairing?.telegram_user_id ?? null, now, now)
    .run();
  c.executionCtx.waitUntil(sendAlert(c.env, `📱 New lister device paired: <b>${escapeHtml(name)}</b> (${platform}).`));
  return c.json({ ok: true, token, device: { id, name, platform } });
});

// ── Device API ─────────────────────────────────────────────────────────────

app.use("/v1/*", async (c, next) => {
  const path = new URL(c.req.url).pathname;
  if (path === "/v1/pair" || path === "/v1/hooks/django" || path === "/v1/health") return next();
  const auth = c.req.header("authorization") ?? "";
  const token = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
  if (!token) return c.json({ error: "unauthorized" }, 401);
  const device = await c.env.DB.prepare(
    `SELECT id, name, platform, telegram_user_id, daily_limit, last_seen_at FROM devices WHERE token_hash = ? AND revoked_at IS NULL`,
  )
    .bind(await sha256Hex(token))
    .first<Device>();
  if (!device) return c.json({ error: "unauthorized" }, 401);
  const lastSeen = device.last_seen_at ? Date.parse(device.last_seen_at) : 0;
  if (Date.now() - lastSeen > 5 * 60_000) {
    c.executionCtx.waitUntil(
      c.env.DB.prepare(`UPDATE devices SET last_seen_at = ? WHERE id = ?`).bind(nowIso(), device.id).run(),
    );
  }
  c.set("device", device);
  await next();
});

app.get("/v1/health", (c) => c.json({ ok: true }));

app.get("/v1/me", async (c) => {
  const device = c.get("device");
  return c.json({ device, pacing: await pacingFor(c.env, device) });
});

app.get("/v1/queue", async (c) => {
  const device = c.get("device");
  const [queue, pacing] = await Promise.all([queueFor(c.env, device), pacingFor(c.env, device)]);
  return c.json({ ...queue, pacing });
});

app.get("/v1/recipe", async (c) => c.json(await currentRecipe(c.env)));

app.post("/v1/jobs/:id/claim", async (c) => {
  const outcome = await claimJob(c.env, c.get("device"), c.req.param("id"));
  if (!outcome.ok) return c.json({ error: outcome.error, pacing: outcome.pacing }, outcome.status);
  return c.json({ ok: true, job: outcome.job });
});

app.post("/v1/jobs/:id/release", async (c) => {
  const released = await releaseJob(c.env, c.get("device"), c.req.param("id"));
  return released ? c.json({ ok: true }) : c.json({ error: "not_claimed" }, 409);
});

app.post("/v1/jobs/:id/complete", async (c) => {
  const body = await readJson(c);
  const fbListingId = typeof body.fb_listing_id === "string" ? body.fb_listing_id : null;
  const outcome = await completeJob(c.env, c.get("device"), c.req.param("id"), { fbListingId });
  if (!outcome.ok) return c.json({ error: outcome.error }, outcome.status);
  return c.json({ ok: true, follow_up: outcome.followUp });
});

// "Not for us": drops a list job for everyone (e.g. a supplier post you won't sell).
app.post("/v1/jobs/:id/skip", async (c) => {
  const body = await readJson(c).catch(() => ({}) as Record<string, unknown>);
  const outcome = await skipJob(c.env, c.get("device"), c.req.param("id"), String(body.note ?? "").slice(0, 200));
  if (!outcome.ok) return c.json({ error: outcome.error }, outcome.status);
  return c.json({ ok: true });
});

app.post("/v1/jobs/:id/fail", async (c) => {
  const body = await readJson(c);
  const note = String(body.note ?? "").slice(0, 500) || "no reason given";
  const device = c.get("device");
  const outcome = await failJob(c.env, device, c.req.param("id"), note);
  if (!outcome) return c.json({ error: "not_claimed" }, 409);
  if (outcome.parked) {
    c.executionCtx.waitUntil(
      sendAlert(c.env, `⚠️ A Marketplace item failed 3 times and was set aside. Last error from <b>${escapeHtml(device.name)}</b>: ${escapeHtml(note)}`),
    );
  }
  return c.json({ ok: true, parked: outcome.parked });
});

app.post("/v1/events", async (c) => {
  const body = await readJson(c);
  const device = c.get("device");
  const kind = String(body.kind ?? "").slice(0, 40);
  if (!kind) throw new BadRequest("kind is required");
  await c.env.DB.prepare(`INSERT INTO events (device_id, kind, data, created_at) VALUES (?, ?, ?, ?)`)
    .bind(device.id, kind, JSON.stringify(body).slice(0, 20_000), nowIso())
    .run();

  if (kind === "fill" && Array.isArray(body.results)) {
    for (const result of body.results as Array<Record<string, unknown>>) {
      const field = String(result.field ?? "");
      if (result.status !== "fail" || !KEY_FIELDS.has(field)) continue;
      c.executionCtx.waitUntil(
        sendThrottledAlert(
          c.env,
          `fill:${field}`,
          `⚠️ Marketplace lister: the <b>${escapeHtml(field)}</b> step failed on ${escapeHtml(device.name)}.\n${escapeHtml(String(result.detail ?? "")).slice(0, 600)}\n\nFacebook may have changed its form. The recipe can be fixed without a new app build.`,
          12,
        ),
      );
    }
  }
  return c.json({ ok: true });
});

app.all("/v1/*", (c) => c.json({ error: "not_found" }, 404));

// Supplier photos, straight from Telegram. Django never stores them: the admin
// bot holds each one as a file id, and this fetches it with the bot token when
// a phone downloads it. Only photos of queued supplier products are served,
// never any other file the bot can see. Cached at the edge for a day.
app.get("/photos/tg/:fileId", async (c) => {
  const fileId = c.req.param("fileId");
  if (!/^[A-Za-z0-9_-]{20,250}$/.test(fileId)) return c.text("bad photo id", 400);

  const cache = caches.default;
  const cacheKey = new Request(new URL(c.req.url).toString(), { method: "GET" });
  const hit = await cache.match(cacheKey);
  if (hit) return hit;

  const known = await c.env.DB.prepare(`SELECT 1 AS ok FROM products WHERE source = 'supplier' AND instr(payload, ?) > 0 LIMIT 1`)
    .bind(`/photos/tg/${fileId}"`)
    .first();
  if (!known) return c.text("not found", 404);
  const token = c.env.TELEGRAM_BOT_TOKEN;
  if (!token) return c.text("photos unavailable", 503);

  const info = (await (await fetch(`https://api.telegram.org/bot${token}/getFile?file_id=${encodeURIComponent(fileId)}`)).json()) as {
    ok: boolean;
    result?: { file_path?: string };
  };
  if (!info.ok || !info.result?.file_path) return c.text("photo no longer on Telegram", 404);
  const file = await fetch(`https://api.telegram.org/file/bot${token}/${info.result.file_path}`);
  if (!file.ok || !file.body) return c.text("photo download failed", 502);

  const type = file.headers.get("content-type") ?? "";
  const response = new Response(file.body, {
    headers: {
      "content-type": type.startsWith("image/") ? type : "image/jpeg",
      "cache-control": "public, max-age=86400",
      "access-control-allow-origin": "*",
    },
  });
  c.executionCtx.waitUntil(cache.put(cacheKey, response.clone()));
  return response;
});

// The APK (about 30 MB) is over the 25 MB static asset limit, so it lives on a
// GitHub release and this stable link (used by the bot and the PWA) redirects.
app.get("/download/zentanee-lister.apk", (c) =>
  c.env.APK_URL ? c.redirect(c.env.APK_URL, 302) : c.text("The Android app isn't published yet.", 404),
);

// Everything else is the PWA.
app.all("*", (c) => c.env.ASSETS.fetch(c.req.raw));

/** Drops 30-day-old telemetry and day-old expired pairing codes. */
export async function prune(env: Env): Promise<void> {
  const monthAgo = new Date(Date.now() - 30 * 86_400_000).toISOString();
  const dayAgo = new Date(Date.now() - 86_400_000).toISOString();
  await env.DB.batch([
    env.DB.prepare(`DELETE FROM events WHERE created_at < ?`).bind(monthAgo),
    env.DB.prepare(`DELETE FROM pairing_codes WHERE expires_at < ?`).bind(dayAgo),
  ]);
}

export default {
  fetch: app.fetch,
} satisfies ExportedHandler<Env>;
