// Queue rules. All state lives in D1; every function takes the Env.
//
//  product goes live   -> one open 'list' job (unless it is already listed)
//  product leaves site -> queued 'list' job cancelled; if it is on Facebook,
//                         a 'mark_sold' job for the device that listed it
//  product comes back  -> an open 'mark_sold' job is cancelled (still listed)
//
// A claimed 'list' job is never cancelled under a phone that is filling it:
// completing it records the listing and, if the product left meanwhile,
// immediately queues the 'mark_sold' follow-up.

import { addisDayStartIso, intFrom, nowIso } from "./lib";
import type { Device, Env, JobRow, ListingData, Pacing } from "./types";

/** Claims older than this are treated as abandoned. */
export const CLAIM_TTL_MS = 2 * 60 * 60 * 1000;
export const MAX_LIST_ATTEMPTS = 3;

export interface UpsertResult {
  productId: number;
  action: "queued" | "already_listed" | "already_queued" | "baseline" | "relisted_kept" | "gone" | "unchanged";
  jobId?: string;
}

const staleCutoff = () => new Date(Date.now() - CLAIM_TTL_MS).toISOString();

async function insertJob(env: Env, productId: number, kind: "list" | "mark_sold", deviceId: string | null): Promise<string | null> {
  const id = crypto.randomUUID();
  const now = nowIso();
  // The partial unique index makes this a no-op when an open job exists.
  const result = await env.DB.prepare(
    `INSERT OR IGNORE INTO jobs (id, product_id, kind, status, device_id, created_at, updated_at)
     VALUES (?, ?, ?, 'queued', ?, ?, ?)`,
  )
    .bind(id, productId, kind, deviceId, now, now)
    .run();
  return result.meta.changes === 1 ? id : null;
}

/**
 * Records the product and reacts to *transitions* only: a list job is created
 * when the product is new to the queue or comes back after leaving. Repeated
 * syncs of a product that is already live (edits, daily snapshots) never
 * re-queue it, so baseline items, parked failures and finished work stay put.
 */
export async function upsertProduct(
  env: Env,
  product: ListingData,
  live: boolean,
  opts: { baseline?: boolean } = {},
): Promise<UpsertResult> {
  const now = nowIso();
  const before = await env.DB.prepare(`SELECT live FROM products WHERE id = ?`).bind(product.id).first<{ live: number }>();
  await env.DB.prepare(
    `INSERT INTO products (id, sku, title, price, payload, live, first_seen_at, updated_at, source)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET sku = excluded.sku, title = excluded.title, price = excluded.price,
       payload = excluded.payload, live = excluded.live, updated_at = excluded.updated_at, source = excluded.source`,
  )
    .bind(product.id, product.sku, product.title, product.price, JSON.stringify(product), live ? 1 : 0, now, now, product.source)
    .run();

  if (!live) {
    await productGone(env, product.id);
    return { productId: product.id, action: "gone" };
  }
  if (opts.baseline) return { productId: product.id, action: "baseline" };
  if (before?.live === 1) return { productId: product.id, action: "unchanged" };
  return productLive(env, product.id);
}

/** The product is on the site and buyable. */
export async function productLive(env: Env, productId: number, opts: { force?: boolean } = {}): Promise<UpsertResult> {
  const listing = await env.DB.prepare(`SELECT state FROM listings WHERE product_id = ?`)
    .bind(productId)
    .first<{ state: string }>();
  if (listing?.state === "listed") {
    // Back in stock before anyone marked it sold: keep the Facebook listing.
    await env.DB.prepare(
      `UPDATE jobs SET status = 'cancelled', note = 'product is back on the site', updated_at = ?, finished_at = ?
       WHERE product_id = ? AND kind = 'mark_sold' AND status = 'queued'`,
    )
      .bind(nowIso(), nowIso(), productId)
      .run();
    return { productId, action: opts.force ? "already_listed" : "relisted_kept" };
  }
  const jobId = await insertJob(env, productId, "list", null);
  return jobId ? { productId, action: "queued", jobId } : { productId, action: "already_queued" };
}

/** The product left the site (unpublished, sold out or deleted). */
export async function productGone(env: Env, productId: number): Promise<void> {
  const now = nowIso();
  await env.DB.batch([
    env.DB.prepare(`UPDATE products SET live = 0, updated_at = ? WHERE id = ?`).bind(now, productId),
    env.DB.prepare(
      `UPDATE jobs SET status = 'cancelled', note = 'product left the site', updated_at = ?, finished_at = ?
       WHERE product_id = ? AND kind = 'list' AND status = 'queued'`,
    ).bind(now, now, productId),
  ]);
  const listing = await env.DB.prepare(`SELECT device_id, state FROM listings WHERE product_id = ?`)
    .bind(productId)
    .first<{ device_id: string; state: string }>();
  if (listing?.state === "listed") await insertJob(env, productId, "mark_sold", listing.device_id);
}

export async function isLive(env: Env, productId: number): Promise<boolean> {
  const row = await env.DB.prepare(`SELECT live FROM products WHERE id = ?`).bind(productId).first<{ live: number }>();
  return row?.live === 1;
}

export async function pacingFor(env: Env, device: Device, at: Date = new Date()): Promise<Pacing> {
  const dailyLimit = device.daily_limit ?? intFrom(env.DAILY_LIMIT, 5);
  const minGapMinutes = intFrom(env.MIN_GAP_MINUTES, 15);
  const row = await env.DB.prepare(
    `SELECT
       (SELECT COUNT(*) FROM listings WHERE device_id = ?1 AND listed_at >= ?2) AS today,
       (SELECT MAX(listed_at) FROM listings WHERE device_id = ?1) AS last`,
  )
    .bind(device.id, addisDayStartIso(at))
    .first<{ today: number; last: string | null }>();
  const listedToday = row?.today ?? 0;
  let nextAllowedAt: string | null = null;
  if (row?.last) {
    const next = new Date(new Date(row.last).getTime() + minGapMinutes * 60_000);
    if (next > at) nextAllowedAt = next.toISOString();
  }
  return {
    listedToday,
    dailyLimit,
    minGapMinutes,
    nextAllowedAt,
    canList: listedToday < dailyLimit && nextAllowedAt === null,
  };
}

export interface QueueItem {
  job: JobRow;
  product: ListingData;
  live: boolean;
}

/** Work visible to one device: open list jobs plus its own mark-sold jobs. */
export async function queueFor(env: Env, device: Device): Promise<{ list: QueueItem[]; markSold: QueueItem[] }> {
  const { results } = await env.DB.prepare(
    `SELECT j.*, p.payload AS payload, p.live AS live
       FROM jobs j JOIN products p ON p.id = j.product_id
      WHERE (j.kind = 'list' AND (j.status = 'queued' OR (j.status = 'claimed' AND (j.device_id = ?1 OR j.claimed_at < ?2))))
         OR (j.kind = 'mark_sold' AND j.device_id = ?1 AND j.status IN ('queued', 'claimed'))
      ORDER BY j.created_at ASC
      LIMIT 100`,
  )
    .bind(device.id, staleCutoff())
    .all<JobRow & { payload: string; live: number }>();

  const items = results.map(({ payload, live, ...job }) => ({
    job: job as JobRow,
    product: JSON.parse(payload) as ListingData,
    live: live === 1,
  }));
  return {
    list: items.filter((i) => i.job.kind === "list"),
    markSold: items.filter((i) => i.job.kind === "mark_sold"),
  };
}

export type ClaimOutcome =
  | { ok: true; job: JobRow }
  | { ok: false; status: 404 | 409 | 429; error: string; pacing?: Pacing };

export async function claimJob(env: Env, device: Device, jobId: string): Promise<ClaimOutcome> {
  const job = await env.DB.prepare(`SELECT * FROM jobs WHERE id = ?`).bind(jobId).first<JobRow>();
  if (!job) return { ok: false, status: 404, error: "not_found" };

  if (job.kind === "list") {
    const pacing = await pacingFor(env, device);
    const alreadyMine = job.status === "claimed" && job.device_id === device.id;
    if (!pacing.canList && !alreadyMine) return { ok: false, status: 429, error: "pace", pacing };
  }

  const now = nowIso();
  // One list item in hand at a time: hand back any other one this device holds.
  if (job.kind === "list") {
    await env.DB.prepare(
      `UPDATE jobs SET status = 'queued', device_id = NULL, claimed_at = NULL, updated_at = ?
       WHERE kind = 'list' AND status = 'claimed' AND device_id = ? AND id != ?`,
    )
      .bind(now, device.id, jobId)
      .run();
  }

  const result = await env.DB.prepare(
    `UPDATE jobs SET status = 'claimed', device_id = ?1, claimed_at = ?2, updated_at = ?2,
            attempts = CASE WHEN status = 'claimed' AND device_id = ?1 THEN attempts ELSE attempts + 1 END
      WHERE id = ?3
        AND (status = 'queued' OR (status = 'claimed' AND (device_id = ?1 OR claimed_at < ?4)))
        AND (kind = 'list' OR device_id = ?1)`,
  )
    .bind(device.id, now, jobId, staleCutoff())
    .run();
  if (result.meta.changes !== 1) {
    return { ok: false, status: 409, error: job.status === "cancelled" ? "cancelled" : "taken" };
  }
  const claimed = await env.DB.prepare(`SELECT * FROM jobs WHERE id = ?`).bind(jobId).first<JobRow>();
  return { ok: true, job: claimed as JobRow };
}

export async function releaseJob(env: Env, device: Device, jobId: string): Promise<boolean> {
  const job = await env.DB.prepare(`SELECT * FROM jobs WHERE id = ? AND device_id = ? AND status = 'claimed'`)
    .bind(jobId, device.id)
    .first<JobRow>();
  if (!job) return false;
  const now = nowIso();
  if (job.kind === "list") {
    const live = await isLive(env, job.product_id);
    await env.DB.prepare(
      live
        ? `UPDATE jobs SET status = 'queued', device_id = NULL, claimed_at = NULL, updated_at = ?1 WHERE id = ?2`
        : `UPDATE jobs SET status = 'cancelled', note = 'product left the site', updated_at = ?1, finished_at = ?1 WHERE id = ?2`,
    )
      .bind(now, jobId)
      .run();
  } else {
    await env.DB.prepare(`UPDATE jobs SET status = 'queued', claimed_at = NULL, updated_at = ? WHERE id = ?`)
      .bind(now, jobId)
      .run();
  }
  return true;
}

export type CompleteOutcome =
  | { ok: true; followUp: "mark_sold" | null }
  | { ok: false; status: 404 | 409; error: string };

export async function completeJob(
  env: Env,
  device: Device,
  jobId: string,
  info: { fbListingId?: string | null },
): Promise<CompleteOutcome> {
  const job = await env.DB.prepare(`SELECT * FROM jobs WHERE id = ?`).bind(jobId).first<JobRow>();
  if (!job) return { ok: false, status: 404, error: "not_found" };
  if (job.status === "done" && job.device_id === device.id) return { ok: true, followUp: null }; // retry-safe
  if (job.status !== "claimed" || job.device_id !== device.id) return { ok: false, status: 409, error: "not_claimed" };

  const now = nowIso();
  const fbId = info.fbListingId && /^\d{5,25}$/.test(info.fbListingId) ? info.fbListingId : null;
  const finish = env.DB.prepare(`UPDATE jobs SET status = 'done', finished_at = ?, updated_at = ? WHERE id = ?`).bind(
    now,
    now,
    jobId,
  );

  if (job.kind === "list") {
    const product = await env.DB.prepare(`SELECT price, title, live FROM products WHERE id = ?`)
      .bind(job.product_id)
      .first<{ price: number; title: string; live: number }>();
    await env.DB.batch([
      env.DB.prepare(
        `INSERT INTO listings (product_id, device_id, state, listed_at, fb_listing_id, listed_price, listed_title)
         VALUES (?, ?, 'listed', ?, ?, ?, ?)
         ON CONFLICT(product_id) DO UPDATE SET device_id = excluded.device_id, state = 'listed',
           listed_at = excluded.listed_at, sold_at = NULL, fb_listing_id = excluded.fb_listing_id,
           listed_price = excluded.listed_price, listed_title = excluded.listed_title`,
      ).bind(job.product_id, device.id, now, fbId, product?.price ?? null, product?.title ?? null),
      finish,
    ]);
    if (product && product.live !== 1) {
      await insertJob(env, job.product_id, "mark_sold", device.id);
      return { ok: true, followUp: "mark_sold" };
    }
    return { ok: true, followUp: null };
  }

  await env.DB.batch([
    env.DB.prepare(`UPDATE listings SET state = 'sold', sold_at = ? WHERE product_id = ?`).bind(now, job.product_id),
    finish,
  ]);
  return { ok: true, followUp: null };
}

/** The phone could not finish. List jobs go back to the pool; after
 *  MAX_LIST_ATTEMPTS they are parked as failed so they stop bouncing. */
export async function failJob(env: Env, device: Device, jobId: string, note: string): Promise<{ parked: boolean } | null> {
  const job = await env.DB.prepare(`SELECT * FROM jobs WHERE id = ? AND device_id = ? AND status = 'claimed'`)
    .bind(jobId, device.id)
    .first<JobRow>();
  if (!job) return null;
  const now = nowIso();
  const parked = job.kind === "list" && job.attempts >= MAX_LIST_ATTEMPTS;
  if (job.kind === "list") {
    await env.DB.prepare(
      parked
        ? `UPDATE jobs SET status = 'failed', claimed_at = NULL, note = ?1, updated_at = ?2, finished_at = ?2 WHERE id = ?3`
        : `UPDATE jobs SET status = 'queued', device_id = NULL, claimed_at = NULL, note = ?1, updated_at = ?2 WHERE id = ?3`,
    )
      .bind(note.slice(0, 500), now, jobId)
      .run();
  } else {
    await env.DB.prepare(`UPDATE jobs SET status = 'queued', claimed_at = NULL, note = ?, updated_at = ? WHERE id = ?`)
      .bind(note.slice(0, 500), now, jobId)
      .run();
  }
  return { parked };
}

export async function stats(env: Env) {
  const row = await env.DB.prepare(
    `SELECT
       (SELECT COUNT(*) FROM jobs WHERE kind = 'list' AND status IN ('queued', 'claimed')) AS waiting,
       (SELECT COUNT(*) FROM jobs WHERE kind = 'mark_sold' AND status IN ('queued', 'claimed')) AS to_mark_sold,
       (SELECT COUNT(*) FROM jobs WHERE kind = 'list' AND status = 'failed') AS failed,
       (SELECT COUNT(*) FROM listings WHERE state = 'listed') AS listed,
       (SELECT COUNT(*) FROM listings WHERE listed_at >= ?) AS listed_today,
       (SELECT COUNT(*) FROM devices WHERE revoked_at IS NULL) AS devices`,
  )
    .bind(addisDayStartIso())
    .first();
  return row;
}

/** Drop a list job for everyone. Allowed while it is queued, or claimed by this device. */
export async function skipJob(
  env: Env,
  device: Device,
  jobId: string,
  note: string,
): Promise<{ ok: true } | { ok: false; status: 404 | 409; error: string }> {
  const job = await env.DB.prepare(`SELECT * FROM jobs WHERE id = ?`).bind(jobId).first<JobRow>();
  if (!job || job.kind !== "list") return { ok: false, status: 404, error: "not_found" };
  const now = nowIso();
  const result = await env.DB.prepare(
    `UPDATE jobs SET status = 'cancelled', note = ?1, updated_at = ?2, finished_at = ?2
      WHERE id = ?3 AND (status = 'queued' OR (status = 'claimed' AND (device_id = ?4 OR claimed_at < ?5)))`,
  )
    .bind(`skipped on ${device.name}${note ? `: ${note}` : ""}`.slice(0, 500), now, jobId, device.id, staleCutoff())
    .run();
  return result.meta.changes === 1 ? { ok: true } : { ok: false, status: 409, error: "taken" };
}
