// Runs the exact script the app injects (src/lib/inject.ts) with the Worker's
// default recipe against fixtures shaped like Facebook's real pages.
//
//   npm test            (uses Chrome; set CHROME_PATH if it isn't found)

import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { chromium, type Browser, type Page } from "playwright-core";

import { DEFAULT_RECIPE } from "../../worker/src/recipe";
import { INSPECT_CALL, fillCall, findListingCall, highlightCall } from "../src/lib/inject";

const here = path.dirname(fileURLToPath(import.meta.url));
const fixture = (name: string) => pathToFileURL(path.join(here, "fixtures", name)).href;

function chromePath(): string {
  const candidates = [
    process.env.CHROME_PATH,
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ].filter(Boolean) as string[];
  const found = candidates.find((p) => existsSync(p));
  if (!found) throw new Error("Chrome not found; set CHROME_PATH");
  return found;
}

// 1x1 JPEG
const JPEG_B64 =
  "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==";

const product = {
  title: "Black Polka Dot Satin Mini Skirt",
  price: 4500,
  description: "A chic satin-look mini skirt.\n\nSizes: S, M, L\nColour: Black",
  images: [1, 2, 3].map((n) => ({ name: `zentanee-mry904-${n}.jpg`, mime: "image/jpeg", b64: JPEG_B64 })),
  sizes: ["S", "M", "L"],
  color: "Black",
  brand: "",
  sku: "mry904",
  category: "Bottoms",
};

let browser: Browser;
type Msg = { type: string; [k: string]: any };

async function open(name: string): Promise<{ page: Page; msgs: Msg[] }> {
  const page = await browser.newPage({ viewport: { width: 1000, height: 900 } });
  const msgs: Msg[] = [];
  await page.exposeFunction("__rnpost", (s: string) => msgs.push(JSON.parse(s)));
  await page.addInitScript({ content: "window.ReactNativeWebView = { postMessage: function (s) { window.__rnpost(s); } };" });
  page.on("pageerror", (e) => msgs.push({ type: "pageerror", msg: e.message }));
  await page.goto(fixture(name));
  return { page, msgs };
}

async function until(msgs: Msg[], type: string, ms = 30_000): Promise<Msg> {
  const end = Date.now() + ms;
  for (;;) {
    const hit = msgs.find((m) => m.type === type);
    if (hit) return hit;
    if (Date.now() > end) throw new Error(`timed out waiting for ${type}; got ${JSON.stringify(msgs.map((m) => m.type))}`);
    await new Promise((r) => setTimeout(r, 100));
  }
}

before(async () => {
  browser = await chromium.launch({ executablePath: chromePath(), headless: true });
});
after(async () => {
  await browser?.close();
});

describe("fill on the desktop create form", () => {
  it("fills every field, never clicks Next, and reports each step", async () => {
    const { page, msgs } = await open("desktop-create.html");
    await page.evaluate(fillCall(product, DEFAULT_RECIPE));
    const done = await until(msgs, "fillDone");
    const byField = Object.fromEntries((done.results as Array<{ field: string; status: string; detail: string }>).map((r) => [r.field, r]));

    for (const field of ["photos", "title", "price", "category", "condition", "size", "colour", "description", "sku"]) {
      assert.equal(byField[field]?.status, "ok", `${field}: ${JSON.stringify(byField[field])}`);
    }
    assert.equal(byField.location.status, "check");
    assert.equal(byField.brand, undefined, "empty brand is skipped");
    assert.equal(msgs.filter((m) => m.type === "pageerror").length, 0);

    const dom = await page.evaluate(() => ({
      title: (document.getElementById("title") as HTMLInputElement).value,
      price: (document.getElementById("price") as HTMLInputElement).value,
      category: document.getElementById("category-v")!.textContent,
      condition: document.getElementById("condition-v")!.textContent,
      size: (document.getElementById("size") as HTMLInputElement).value,
      description: (document.getElementById("description") as HTMLTextAreaElement).value,
      sku: (document.getElementById("sku") as HTMLInputElement).value,
      photos: (window as any).__photoNames,
      next: !!(window as any).__nextClicked,
    }));
    assert.deepEqual(dom, {
      title: product.title,
      price: "Br4,500",
      category: "Women's clothing & shoes",
      condition: "New",
      size: "S, M, L",
      description: product.description,
      sku: "mry904",
      photos: product.images.map((i) => `${i.name}:image/jpeg`),
      next: false,
    });
    await page.close();
  });

  it("flags a dollar price as do-not-publish", async () => {
    const { page, msgs } = await open("desktop-create.html");
    await page.evaluate(() => {
      const label = document.querySelector("#price")!.closest("label")!.querySelector("span")!;
      label.textContent = "Price ($)";
    });
    await page.evaluate(fillCall({ ...product, images: product.images.slice(0, 1) }, DEFAULT_RECIPE));
    const done = await until(msgs, "fillDone");
    const price = (done.results as Array<{ field: string; status: string; detail: string }>).find((r) => r.field === "price")!;
    assert.equal(price.status, "fail");
    assert.match(price.detail, /not in birr/);
    await page.close();
  });

  it("uses a category override from the recipe", async () => {
    const { page, msgs } = await open("desktop-create.html");
    const recipe = { ...DEFAULT_RECIPE, categoryOverrides: { bottoms: ["men'?s clothing"] } };
    await page.evaluate(fillCall({ ...product, images: product.images.slice(0, 1) }, recipe));
    await until(msgs, "fillDone");
    assert.equal(await page.evaluate(() => document.getElementById("category-v")!.textContent), "Men's clothing & shoes");
    await page.close();
  });

  it("reports a missing form instead of going quiet", async () => {
    const { page, msgs } = await open("selling.html");
    const recipe = { ...DEFAULT_RECIPE };
    await page.evaluate(fillCall(product, recipe).replace("20000", "1500"));
    const done = await until(msgs, "fillDone", 40_000);
    assert.equal(done.results[0].field, "form");
    assert.equal(done.results[0].status, "fail");
    assert.ok(done.inspect, "sends an inspect dump for diagnosis");
    await page.close();
  });

  it("survives a recipe pattern that does not compile", async () => {
    const { page, msgs } = await open("desktop-create.html");
    const recipe = { ...DEFAULT_RECIPE, fields: { ...DEFAULT_RECIPE.fields, size: { labels: ["(broken", "^size\\b"] } } };
    await page.evaluate(fillCall({ ...product, images: product.images.slice(0, 1) }, recipe));
    const done = await until(msgs, "fillDone");
    assert.equal(done.results.find((r: { field: string }) => r.field === "size").status, "ok");
    await page.close();
  });
});

describe("after publishing", () => {
  it("finds the new listing's id by its title", async () => {
    const { page, msgs } = await open("selling.html");
    await page.evaluate(findListingCall("Black Polka Dot Satin Mini Skirt"));
    const msg = await until(msgs, "listingId");
    assert.equal(msg.id, "1234567890123456");
    await page.close();
  });

  it("outlines the listing to mark sold", async () => {
    const { page, msgs } = await open("selling.html");
    await page.evaluate(highlightCall("Black Polka Dot Satin Mini Skirt"));
    const msg = await until(msgs, "highlight");
    assert.equal(msg.found, true);
    const outlined = await page.evaluate(() => [...document.querySelectorAll(".card")].map((c) => (c as HTMLElement).style.outline !== ""));
    assert.deepEqual(outlined, [false, true]);
    await page.close();
  });

  it("inspect works on any page", async () => {
    const { page, msgs } = await open("selling.html");
    await page.evaluate(INSPECT_CALL);
    const msg = await until(msgs, "inspect");
    assert.ok(Array.isArray(msg.data.buttons));
    await page.close();
  });
});

describe("script hygiene", () => {
  it("has no backticks, template holes or backslash-u escapes inside the injected source", () => {
    const src = readFileSync(path.join(here, "../src/lib/inject.ts"), "utf8");
    const bridge = src.slice(src.indexOf("String.raw`") + 11, src.indexOf("`;", src.indexOf("String.raw`")));
    assert.ok(!bridge.includes("${"));
    assert.ok(!bridge.includes("\\u"));
  });
});
