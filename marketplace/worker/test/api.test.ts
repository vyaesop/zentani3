import { env, exports } from "cloudflare:workers";
import { describe, expect, it } from "vitest";

import { addisDayStartIso, normalizePairingCode, verifySignature } from "../src/lib";
import { DEFAULT_RECIPE, parseRecipe } from "../src/recipe";
import { BASE, api, clearPacing, hook, pairDevice, product, queue } from "./helpers";

describe("Django webhook signature", () => {
  it("accepts a correctly signed request", async () => {
    const res = await hook({ event: "status" });
    expect(res.status).toBe(200);
  });

  it("rejects a wrong secret", async () => {
    const res = await hook({ event: "status" }, { secret: "nope" });
    expect(res.status).toBe(401);
  });

  it("rejects a stale timestamp (replay)", async () => {
    const res = await hook({ event: "status" }, { ts: Math.floor(Date.now() / 1000) - 3600 });
    expect(res.status).toBe(401);
  });

  it("verifySignature refuses missing parts", async () => {
    expect(await verifySignature("s", undefined, "x", "{}")).toBe(false);
    expect(await verifySignature(undefined, "1", "x", "{}")).toBe(false);
  });

  it("rejects malformed products with 400", async () => {
    const res = await hook({ event: "product.live", product: { id: 1, title: "x" } });
    expect(res.status).toBe(400);
  });
});

describe("pairing", () => {
  it("trades a one-time code for a working token, only once", async () => {
    const issued = (await (await hook({ event: "pairing.create", telegram_user_id: 42, label: "Owner" })).json()) as { code: string };
    expect(issued.code).toMatch(/^[A-Z2-9]{4}-[A-Z2-9]{4}$/);

    const first = await api(null, "POST", "/v1/pair", { code: issued.code.toLowerCase().replace("-", " "), name: "Redmi" });
    expect(first.status).toBe(200);
    const { token } = (await first.json()) as { token: string };

    const me = await api(token, "GET", "/v1/me");
    expect(me.status).toBe(200);
    expect(((await me.json()) as { device: { name: string } }).device.name).toBe("Redmi");

    const second = await api(null, "POST", "/v1/pair", { code: issued.code, name: "Thief" });
    expect(second.status).toBe(400);
  });

  it("refuses expired codes", async () => {
    const issued = (await (await hook({ event: "pairing.create" })).json()) as { code: string };
    await env.DB.prepare(`UPDATE pairing_codes SET expires_at = '2000-01-01T00:00:00.000Z'`).run();
    const res = await api(null, "POST", "/v1/pair", { code: issued.code, name: "Late" });
    expect(res.status).toBe(400);
  });

  it("normalises typed codes", () => {
    expect(normalizePairingCode("abcd efgh")).toBe("ABCD-EFGH");
  });

  it("blocks the device API without a valid token", async () => {
    expect((await api(null, "GET", "/v1/queue")).status).toBe(401);
    expect((await api("made-up", "GET", "/v1/queue")).status).toBe(401);
  });

  it("revoked devices lose access", async () => {
    const { token, id } = await pairDevice();
    await env.DB.prepare(`UPDATE devices SET revoked_at = '2026-01-01T00:00:00.000Z' WHERE id = ?`).bind(id).run();
    expect((await api(token, "GET", "/v1/queue")).status).toBe(401);
  });
});

describe("queue lifecycle", () => {
  it("queues a newly live product once, even if Django repeats itself", async () => {
    const { token } = await pairDevice();
    await hook({ event: "product.live", product: product(1) });
    await hook({ event: "product.live", product: product(1, { price: 5000 }) });
    const q = await queue(token);
    expect(q.list).toHaveLength(1);
    expect(q.list[0].job.product_id).toBe(1);
  });

  it("claim -> complete records the listing and empties the queue", async () => {
    const { token } = await pairDevice();
    await hook({ event: "product.live", product: product(2) });
    const jobId = (await queue(token)).list[0].job.id;

    const claim = await api(token, "POST", `/v1/jobs/${jobId}/claim`);
    expect(claim.status).toBe(200);
    const done = await api(token, "POST", `/v1/jobs/${jobId}/complete`, { fb_listing_id: "1234567890" });
    expect(done.status).toBe(200);
    expect(((await done.json()) as { follow_up: string | null }).follow_up).toBeNull();

    const listing = await env.DB.prepare(`SELECT * FROM listings WHERE product_id = 2`).first<{ state: string; fb_listing_id: string }>();
    expect(listing?.state).toBe("listed");
    expect(listing?.fb_listing_id).toBe("1234567890");
    expect((await queue(token)).list).toHaveLength(0);

    // Completing twice is safe (the phone may retry after a timeout).
    expect((await api(token, "POST", `/v1/jobs/${jobId}/complete`, {})).status).toBe(200);
  });

  it("a second device cannot take a claimed job, or complete it", async () => {
    const a = await pairDevice("A");
    const b = await pairDevice("B");
    await hook({ event: "product.live", product: product(3) });
    const jobId = (await queue(a.token)).list[0].job.id;
    expect((await api(a.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(200);
    expect((await api(b.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(409);
    expect((await api(b.token, "POST", `/v1/jobs/${jobId}/complete`, {})).status).toBe(409);
    // B no longer sees it while A holds it.
    expect((await queue(b.token)).list).toHaveLength(0);
  });

  it("abandoned claims return to the pool after the TTL", async () => {
    const a = await pairDevice("A");
    const b = await pairDevice("B");
    await hook({ event: "product.live", product: product(4) });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await env.DB.prepare(`UPDATE jobs SET claimed_at = '2000-01-01T00:00:00.000Z' WHERE id = ?`).bind(jobId).run();
    expect((await queue(b.token)).list).toHaveLength(1);
    expect((await api(b.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(200);
  });

  it("release puts a job back; release of a gone product cancels it", async () => {
    const { token } = await pairDevice();
    await hook({ event: "product.live", product: product(5) });
    await hook({ event: "product.live", product: product(6) });
    const [j5, j6] = (await queue(token)).list.map((i) => i.job.id);

    await api(token, "POST", `/v1/jobs/${j5}/claim`);
    expect((await api(token, "POST", `/v1/jobs/${j5}/release`)).status).toBe(200);
    expect((await queue(token)).list.map((i) => i.job.status)).toEqual(["queued", "queued"]);

    await api(token, "POST", `/v1/jobs/${j6}/claim`);
    await hook({ event: "product.gone", product_id: 6 });
    // Still claimed while the phone fills it; the queue flags it as no longer live.
    const flagged = (await queue(token)).list.find((i) => i.job.id === j6);
    expect(flagged?.live).toBe(false);
    await api(token, "POST", `/v1/jobs/${j6}/release`);
    const status = await env.DB.prepare(`SELECT status FROM jobs WHERE id = ?`).bind(j6).first<{ status: string }>();
    expect(status?.status).toBe("cancelled");
  });

  it("claiming a second item hands back the first", async () => {
    const { token } = await pairDevice();
    await hook({ event: "product.live", product: product(7) });
    await hook({ event: "product.live", product: product(8) });
    const [j7, j8] = (await queue(token)).list.map((i) => i.job.id);
    await api(token, "POST", `/v1/jobs/${j7}/claim`);
    await api(token, "POST", `/v1/jobs/${j8}/claim`);
    const rows = await env.DB.prepare(`SELECT id, status FROM jobs ORDER BY created_at`).all<{ id: string; status: string }>();
    expect(Object.fromEntries(rows.results.map((r) => [r.id, r.status]))).toEqual({ [j7]: "queued", [j8]: "claimed" });
  });
});

describe("leaving the site", () => {
  it("cancels a queued listing that never went out", async () => {
    const { token } = await pairDevice();
    await hook({ event: "product.live", product: product(10) });
    await hook({ event: "product.gone", product_id: 10 });
    expect((await queue(token)).list).toHaveLength(0);
  });

  it("asks the device that listed it to mark it sold, and nobody else", async () => {
    const a = await pairDevice("A");
    const b = await pairDevice("B");
    await hook({ event: "product.live", product: product(11) });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});

    await hook({ event: "product.gone", product_id: 11 });
    const qa = await queue(a.token);
    expect(qa.markSold).toHaveLength(1);
    expect((await queue(b.token)).markSold).toHaveLength(0);

    const sold = qa.markSold[0].job.id;
    expect((await api(b.token, "POST", `/v1/jobs/${sold}/claim`)).status).toBe(409);
    expect((await api(a.token, "POST", `/v1/jobs/${sold}/claim`)).status).toBe(200);
    expect((await api(a.token, "POST", `/v1/jobs/${sold}/complete`, {})).status).toBe(200);
    const listing = await env.DB.prepare(`SELECT state FROM listings WHERE product_id = 11`).first<{ state: string }>();
    expect(listing?.state).toBe("sold");
  });

  it("restock before marking sold keeps the listing and drops the mark-sold job", async () => {
    const a = await pairDevice();
    await hook({ event: "product.live", product: product(12) });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
    await hook({ event: "product.gone", product_id: 12 });
    expect((await queue(a.token)).markSold).toHaveLength(1);
    await hook({ event: "product.live", product: product(12) });
    const q = await queue(a.token);
    expect(q.markSold).toHaveLength(0);
    expect(q.list).toHaveLength(0); // still listed: no duplicate listing
  });

  it("publishing an item that left mid-fill queues the mark-sold follow-up", async () => {
    const a = await pairDevice();
    await hook({ event: "product.live", product: product(13) });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await hook({ event: "product.gone", product_id: 13 });
    const done = await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
    expect(((await done.json()) as { follow_up: string }).follow_up).toBe("mark_sold");
    expect((await queue(a.token)).markSold).toHaveLength(1);
  });

  it("a sold product that comes back is listed again", async () => {
    const a = await pairDevice();
    await hook({ event: "product.live", product: product(14) });
    let jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
    await hook({ event: "product.gone", product_id: 14 });
    jobId = (await queue(a.token)).markSold[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
    await hook({ event: "product.live", product: product(14) });
    expect((await queue(a.token)).list).toHaveLength(1);
  });
});

describe("snapshot sync", () => {
  it("first snapshot is a baseline: nothing old is queued", async () => {
    const { token } = await pairDevice();
    const res = await hook({ event: "snapshot", products: [product(20), product(21)] });
    const body = (await res.json()) as { baseline: boolean; queued: number };
    expect(body.baseline).toBe(true);
    expect(body.queued).toBe(0);
    expect((await queue(token)).list).toHaveLength(0);
  });

  it("later snapshots queue new products and retire missing ones", async () => {
    const a = await pairDevice();
    await hook({ event: "snapshot", products: [product(30), product(31)] });
    // 31 was listed by hand through a backfill
    await hook({ event: "backfill", product_ids: [31] });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});

    const res = await hook({ event: "snapshot", products: [product(30), product(32)] });
    const body = (await res.json()) as { baseline: boolean; queued: number; gone: number };
    expect(body).toMatchObject({ baseline: false, queued: 1, gone: 1 });
    const q = await queue(a.token);
    expect(q.list.map((i) => i.job.product_id)).toEqual([32]);
    expect(q.markSold.map((i) => i.job.product_id)).toEqual([31]);
  });

  it("edits to an already-live product never re-queue it", async () => {
    const { token } = await pairDevice();
    await hook({ event: "snapshot", products: [product(35)] }); // baseline
    await hook({ event: "product.live", product: product(35, { price: 9999 }) }); // an edit on the site
    await hook({ event: "snapshot", products: [product(35)] });
    expect((await queue(token)).list).toHaveLength(0);
    const stored = await env.DB.prepare(`SELECT price FROM products WHERE id = 35`).first<{ price: number }>();
    expect(stored?.price).toBe(4500); // latest data still recorded
  });

  it("backfill only queues products that are live", async () => {
    await hook({ event: "snapshot", products: [product(40)] });
    const res = await hook({ event: "backfill", product_ids: [40, 999] });
    const body = (await res.json()) as { results: Array<{ productId: number; action: string }> };
    expect(body.results).toEqual([
      { productId: 40, action: "queued", jobId: expect.any(String) },
      { productId: 999, action: "not_live" },
    ]);
  });
});

describe("supplier-photo listings", () => {
  const FILE_ID = "AgACAgQAAxkBAAIBc2Zt_abcdefGHIJKLmnop-1234567";
  const supplier = (id: number, overrides: Record<string, unknown> = {}) =>
    product(id, { source: "supplier", url: "", images: [`${BASE}/photos/tg/${FILE_ID}`], ...overrides });

  it("are queued like site products and kept apart from the site snapshot", async () => {
    const { token } = await pairDevice();
    await hook({ event: "snapshot", products: [product(90)] }); // baseline
    await hook({ event: "product.live", product: supplier(1_000_000_001) });
    const q = await queue(token);
    expect(q.list.map((i) => i.job.product_id)).toEqual([1_000_000_001]);

    // The daily site snapshot doesn't know supplier items and must not retire them.
    const res = await hook({ event: "snapshot", products: [product(90)] });
    expect(((await res.json()) as { gone: number }).gone).toBe(0);
    expect((await queue(token)).list).toHaveLength(1);
    const row = await env.DB.prepare(`SELECT source FROM products WHERE id = 1000000001`).first<{ source: string }>();
    expect(row?.source).toBe("supplier");
  });

  it("supplier items alone don't block the first site baseline", async () => {
    const { token } = await pairDevice();
    await hook({ event: "product.live", product: supplier(1_000_000_002) });
    const res = await hook({ event: "snapshot", products: [product(91)] });
    expect(((await res.json()) as { baseline: boolean }).baseline).toBe(true);
    expect((await queue(token)).list.map((i) => i.job.product_id)).toEqual([1_000_000_002]);
  });

  it("photo route only serves photos of queued supplier items", async () => {
    const get = (path: string) => exports.default.fetch(new Request(`${BASE}${path}`, { redirect: "manual" }));
    expect((await get("/photos/tg/bad!id")).status).toBe(400);
    expect((await get(`/photos/tg/${FILE_ID}`)).status).toBe(404); // not referenced by any product yet
    await hook({ event: "product.live", product: supplier(1_000_000_003) });
    // Known now; the test environment has no bot token, so it stops before calling Telegram.
    expect((await get(`/photos/tg/${FILE_ID}`)).status).toBe(503);
    expect((await get(`/photos/tg/${FILE_ID.slice(0, -3)}`)).status).toBe(404); // prefix of a real id is not enough
  });
});

describe("skipping", () => {
  it("a skipped item leaves everyone's list and is not re-queued by later syncs", async () => {
    const a = await pairDevice("A");
    const b = await pairDevice("B");
    await hook({ event: "product.live", product: product(95) });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    expect((await api(b.token, "POST", `/v1/jobs/${jobId}/skip`, {})).status).toBe(409); // A holds it
    expect((await api(a.token, "POST", `/v1/jobs/${jobId}/skip`, { note: "not our style" })).status).toBe(200);
    expect((await queue(a.token)).list).toHaveLength(0);
    expect((await queue(b.token)).list).toHaveLength(0);
    await hook({ event: "product.live", product: product(95, { price: 4600 }) });
    expect((await queue(a.token)).list).toHaveLength(0);
    const note = await env.DB.prepare(`SELECT note FROM jobs WHERE id = ?`).bind(jobId).first<{ note: string }>();
    expect(note?.note).toBe("skipped on A: not our style");
  });
});

describe("pacing", () => {
  it("enforces the daily limit per device", async () => {
    const a = await pairDevice();
    await env.DB.prepare(`UPDATE devices SET daily_limit = 2 WHERE id = ?`).bind(a.id).run();
    for (const id of [50, 51, 52]) await hook({ event: "product.live", product: product(id) });

    for (let n = 0; n < 2; n++) {
      const jobId = (await queue(a.token)).list[0].job.id;
      expect((await api(a.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(200);
      await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
      await clearPacing(a.id); // skip the minimum gap between the two
    }
    // Both listings happened "today" (at the first instant of the Addis day).
    await env.DB.prepare(`UPDATE listings SET listed_at = ? WHERE device_id = ?`).bind(addisDayStartIso(), a.id).run();
    const q = await queue(a.token);
    expect(q.pacing.listedToday).toBe(2);
    expect(q.pacing.canList).toBe(false);
    const res = await api(a.token, "POST", `/v1/jobs/${q.list[0].job.id}/claim`);
    expect(res.status).toBe(429);
  });

  it("enforces the minimum gap between listings", async () => {
    const a = await pairDevice();
    await hook({ event: "product.live", product: product(60) });
    await hook({ event: "product.live", product: product(61) });
    let jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
    const q = await queue(a.token);
    expect(q.pacing.nextAllowedAt).not.toBeNull();
    jobId = q.list[0].job.id;
    expect((await api(a.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(429);
    await clearPacing(a.id);
    expect((await api(a.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(200);
  });

  it("marking sold is never paced", async () => {
    const a = await pairDevice();
    await hook({ event: "product.live", product: product(70) });
    const jobId = (await queue(a.token)).list[0].job.id;
    await api(a.token, "POST", `/v1/jobs/${jobId}/claim`);
    await api(a.token, "POST", `/v1/jobs/${jobId}/complete`, {});
    await hook({ event: "product.gone", product_id: 70 });
    const sold = (await queue(a.token)).markSold[0].job.id;
    expect((await api(a.token, "POST", `/v1/jobs/${sold}/claim`)).status).toBe(200);
  });

  it("Addis day starts at 21:00 UTC", () => {
    expect(addisDayStartIso(new Date("2026-11-28T10:00:00Z"))).toBe("2026-11-27T21:00:00.000Z");
    expect(addisDayStartIso(new Date("2026-11-28T22:00:00Z"))).toBe("2026-11-28T21:00:00.000Z");
  });
});

describe("failures and telemetry", () => {
  it("failed list jobs go back to the pool and are parked after 3 tries", async () => {
    const a = await pairDevice();
    await hook({ event: "product.live", product: product(80) });
    const jobId = (await queue(a.token)).list[0].job.id;
    for (let attempt = 1; attempt <= 3; attempt++) {
      expect((await api(a.token, "POST", `/v1/jobs/${jobId}/claim`)).status).toBe(200);
      const res = await api(a.token, "POST", `/v1/jobs/${jobId}/fail`, { note: `try ${attempt}` });
      const body = (await res.json()) as { parked: boolean };
      expect(body.parked).toBe(attempt === 3);
    }
    expect((await queue(a.token)).list).toHaveLength(0);
  });

  it("stores fill telemetry and throttles alerts per field", async () => {
    const a = await pairDevice();
    const report = { kind: "fill", job_id: "x", results: [{ field: "category", status: "fail", detail: "no option" }] };
    expect((await api(a.token, "POST", "/v1/events", report)).status).toBe(200);
    expect((await api(a.token, "POST", "/v1/events", report)).status).toBe(200);
    const events = await env.DB.prepare(`SELECT COUNT(*) AS n FROM events`).first<{ n: number }>();
    expect(events?.n).toBe(2);
    const alerts = await env.DB.prepare(`SELECT key FROM alerts`).all<{ key: string }>();
    expect(alerts.results.map((r) => r.key)).toEqual(["fill:category"]);
  });
});

describe("recipe", () => {
  it("serves the default recipe, and a stored one once set", async () => {
    const a = await pairDevice();
    const first = (await (await api(a.token, "GET", "/v1/recipe")).json()) as { version: number };
    expect(first.version).toBe(DEFAULT_RECIPE.version);

    const next = { ...DEFAULT_RECIPE, version: 2 };
    expect((await hook({ event: "recipe.set", recipe: next })).status).toBe(200);
    const second = (await (await api(a.token, "GET", "/v1/recipe")).json()) as { version: number };
    expect(second.version).toBe(2);
  });

  it("rejects a recipe with a broken pattern", async () => {
    const broken = { ...DEFAULT_RECIPE, fields: { ...DEFAULT_RECIPE.fields, title: { labels: ["(unclosed"] } } };
    expect((await hook({ event: "recipe.set", recipe: broken })).status).toBe(400);
    expect(parseRecipe(JSON.stringify(DEFAULT_RECIPE))).not.toBeNull();
  });
});

describe("routing", () => {
  it("unknown API paths are JSON 404s, other paths serve the PWA", async () => {
    const a = await pairDevice();
    expect((await api(a.token, "GET", "/v1/nope")).status).toBe(404);
    const page = await api(null, "GET", "/");
    expect(page.status).toBe(200);
    expect(page.headers.get("content-type")).toContain("text/html");
  });

  it("the APK link redirects to the release asset", async () => {
    // redirect: "manual", or the test runtime follows it to GitHub.
    const res = await exports.default.fetch(new Request(`${BASE}/download/zentanee-lister.apk`, { redirect: "manual" }));
    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toMatch(/^https:\/\/github\.com\/.+\/zentanee-lister\.apk$/);
  });
});
