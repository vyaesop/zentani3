// Zentanee Lister (web). Same queue as the Android app, for iPhone and
// computers: it can't fill Facebook's form for you, so it hands you each
// piece to copy and the photos to save, then records what you posted.

const TOKEN_KEY = "zl.token";
const NAME_KEY = "zl.name";
const FB_CREATE = "https://www.facebook.com/marketplace/create/item";
const FB_SELLING = "https://www.facebook.com/marketplace/you/selling";

const view = document.getElementById("view");
const titleEl = document.getElementById("title");
const backBtn = document.getElementById("back");
const settingsBtn = document.getElementById("settings-btn");
const toastEl = document.getElementById("toast");

// replaceChildren() turns null into the text "null": drop empty slots first.
function show(...nodes) { view.replaceChildren(...nodes.flat().filter((n) => n != null && n !== false)); }

const store = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } },
  del(key) { try { localStorage.removeItem(key); } catch { /* private mode */ } },
};

let state = { tab: "list", queue: null };

// ── tiny DOM helper: never uses innerHTML for data ─────────────────────────
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}

let toastTimer;
function toast(message) {
  toastEl.textContent = message;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (toastEl.hidden = true), 2600);
}

function money(n) { return `${Number(n).toLocaleString("en-US")} Br`; }

// ── API ────────────────────────────────────────────────────────────────────
class ApiError extends Error {
  constructor(status, body) { super(body?.error || `HTTP ${status}`); this.status = status; this.body = body; }
}

async function api(method, path, body) {
  const token = store.get(TOKEN_KEY);
  const res = await fetch(path, {
    method,
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty */ }
  if (res.status === 401 && path !== "/v1/pair") {
    store.del(TOKEN_KEY);
    route("pair");
    throw new ApiError(401, data);
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

// ── screens ────────────────────────────────────────────────────────────────
function setChrome(title, { back = null, settings = false } = {}) {
  titleEl.textContent = title;
  document.title = `${title} · Zentanee Lister`;
  backBtn.hidden = !back;
  backBtn.onclick = back;
  settingsBtn.hidden = !settings;
}

function renderPair() {
  setChrome("Connect");
  show(document.getElementById("pair-tpl").content.cloneNode(true));
  const form = document.getElementById("pair-form");
  form.name.value = store.get(NAME_KEY) || "";
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const name = form.name.value.trim();
      const reply = await api("POST", "/v1/pair", { code: form.code.value, name, platform: /iphone|ipad/i.test(navigator.userAgent) ? "ios" : "web" });
      store.set(TOKEN_KEY, reply.token);
      store.set(NAME_KEY, name);
      toast("Connected");
      route("queue");
    } catch (error) {
      toast(error.status === 400 ? "That code didn't work. Ask the bot for a new one." : "Couldn't connect. Check your internet.");
      button.disabled = false;
    }
  });
}

function paceLine(p) {
  if (!p) return null;
  let note;
  if (p.listedToday >= p.dailyLimit) note = "Daily limit reached. More tomorrow.";
  else if (p.nextAllowedAt) note = `Next post after ${new Date(p.nextAllowedAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
  else note = h("span", { class: "ok", text: "Ready to post" });
  return h("div", { class: "card pace" }, h("span", {}, "Posted today ", h("b", { text: `${p.listedToday}/${p.dailyLimit}` })), h("span", {}, note));
}

async function renderQueue() {
  setChrome("Lister", { settings: true });
  if (!state.queue) show(h("p", { class: "muted empty", text: "Loading…" }));
  try {
    state.queue = await api("GET", "/v1/queue");
  } catch (error) {
    if (error.status === 401) return;
    show(h("div", { class: "card empty" }, h("p", { text: "Couldn't load the queue." }), h("button", { onclick: renderQueue, text: "Try again" })));
    return;
  }
  const q = state.queue;
  const items = state.tab === "list" ? q.list : q.markSold;
  const tabs = h(
    "div",
    { class: "tabs", role: "tablist" },
    h("button", { role: "tab", "aria-selected": String(state.tab === "list"), onclick: () => { state.tab = "list"; renderQueue(); } }, `To post (${q.list.length})`),
    h("button", { role: "tab", "aria-selected": String(state.tab === "sold"), onclick: () => { state.tab = "sold"; renderQueue(); } }, `Mark sold (${q.markSold.length})`),
  );
  const list = items.length
    ? items.map((it) =>
        h(
          "button",
          { class: "item", onclick: () => route(state.tab === "list" ? "post" : "sold", it.job.id) },
          h("img", { src: it.product.images[0], alt: "", loading: "lazy" }),
          h(
            "div",
            {},
            h("div", { class: "t", text: it.product.title }),
            h("div", { class: "muted", text: `${money(it.product.price)} · ${it.product.sku}` }),
            it.job.status === "claimed" ? h("span", { class: "badge", text: "In progress" }) : null,
            it.product.source === "supplier" ? h("span", { class: "badge", text: "Supplier photos" }) : null,
            !it.live && state.tab === "list" ? h("span", { class: "badge sold", text: "Left the site" }) : null,
          ),
        ),
      )
    : [h("div", { class: "card empty" }, h("p", { class: "muted", text: state.tab === "list" ? "Nothing waiting to post." : "Nothing to mark sold." }))];
  show(paceLine(q.pacing), tabs, ...list, h("button", { class: "ghost small", onclick: renderQueue, text: "Refresh" }));
}

function findItem(jobId) {
  const q = state.queue;
  return q && [...q.list, ...q.markSold].find((it) => it.job.id === jobId);
}

async function copy(label, text) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${label} copied`);
  } catch {
    // Older iOS: select a hidden textarea and copy.
    const ta = h("textarea", { readonly: true, style: "position:fixed;opacity:0" });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    toast(ok ? `${label} copied` : "Copy failed; select the text instead");
  }
}

async function savePhotos(product) {
  try {
    const files = await Promise.all(
      product.images.map(async (url, i) => {
        const blob = await (await fetch(url)).blob();
        return new File([blob], `${product.sku}-${i + 1}.jpg`, { type: blob.type || "image/jpeg" });
      }),
    );
    if (navigator.canShare && navigator.canShare({ files })) {
      await navigator.share({ files }); // iPhone: "Save N Images"
      return;
    }
    for (const file of files) {
      const a = h("a", { href: URL.createObjectURL(file), download: file.name });
      document.body.append(a);
      a.click();
      a.remove();
    }
    toast("Photos downloaded");
  } catch (error) {
    if (error?.name !== "AbortError") toast("Couldn't save photos. Press and hold each photo to save it.");
  }
}

function copyRow(label, value, { clamp = false } = {}) {
  return h(
    "div",
    { class: "copyrow" },
    h("div", {}, h("div", { class: "k", text: label }), h("div", { class: clamp ? "v clamp" : "v", text: value || "—" })),
    value ? h("button", { class: "small", onclick: () => copy(label, value), text: "Copy" }) : null,
  );
}

async function claim(jobId) {
  try {
    await api("POST", `/v1/jobs/${jobId}/claim`);
    return true;
  } catch (error) {
    if (error.status === 429) toast(error.body?.pacing?.listedToday >= error.body?.pacing?.dailyLimit ? "Daily limit reached" : "Too soon after the last post. Try a bit later.");
    else if (error.status === 409) toast("Someone else is posting this one");
    else toast("Couldn't start. Check your internet.");
    return false;
  }
}

async function renderPost(jobId) {
  const it = findItem(jobId);
  if (!it) return route("queue");
  const p = it.product;
  const leave = async () => { await api("POST", `/v1/jobs/${jobId}/release`).catch(() => {}); route("queue"); };
  setChrome(p.title, { back: leave });
  show(h("p", { class: "muted empty", text: "Getting it ready…" }));
  if (!(await claim(jobId))) return route("queue");

  const sizeText = p.sizes.join(", ");
  show(
    !it.live ? h("div", { class: "card warn" }, h("p", { text: "This item just left the site. Don't post it." })) : null,
    h("div", { class: "card" },
      h("div", { class: "photos" }, p.images.map((src) => h("img", { src, alt: "" }))),
      h("button", { onclick: () => savePhotos(p) }, `Save ${p.images.length} photos`),
    ),
    h("div", { class: "card" },
      h("h2", { text: "How to post" }),
      h("ol", { class: "steps" },
        h("li", { text: "Save the photos." }),
        h("li", { text: "Open Marketplace and start an \"Item for sale\"." }),
        h("li", { text: "Add the photos, then copy each field below into the form." }),
        h("li", { text: "Category: Women's clothing & shoes. Condition: New." }),
        h("li", { text: "Publish on Facebook, then come back and tap \"I posted it\"." }),
      ),
      h("a", { class: "button primary", href: FB_CREATE, target: "_blank", rel: "noopener" }, "Open Facebook Marketplace"),
    ),
    h("div", { class: "card" },
      copyRow("Title", p.title),
      copyRow("Price", String(p.price)),
      copyRow("Description", p.description, { clamp: true }),
      copyRow("Size", sizeText),
      copyRow("Colour", p.color),
      copyRow("SKU (only you see it)", p.sku),
    ),
    h("div", { class: "actions" },
      h("button", { class: "primary", onclick: () => finish(jobId, "Marked as posted") }, "I posted it"),
      h("div", { class: "row2" },
        h("button", { onclick: () => fail(jobId) }, "Couldn't post"),
        h("button", { onclick: leave }, "Not now"),
      ),
      h("button", { class: "ghost small", onclick: () => skip(jobId) }, "Skip this item (not for us)"),
    ),
  );
}

async function skip(jobId) {
  if (!confirm("Skip this item? It leaves the list on every device and won't come back.")) return;
  try {
    await api("POST", `/v1/jobs/${jobId}/skip`, {});
    toast("Skipped");
    state.queue = null;
    route("queue");
  } catch {
    toast("Couldn't skip. Check your internet.");
  }
}

async function renderSold(jobId) {
  const it = findItem(jobId);
  if (!it) return route("queue");
  const p = it.product;
  const leave = async () => { await api("POST", `/v1/jobs/${jobId}/release`).catch(() => {}); route("queue"); };
  setChrome("Mark sold", { back: leave });
  if (!(await claim(jobId))) return route("queue");
  show(
    h("div", { class: "card" },
      h("div", { class: "photos" }, h("img", { src: p.images[0], alt: "" })),
      h("h2", { text: p.title }),
      h("p", { class: "muted", text: "This item left the zentanee site (sold out or unpublished). Mark it sold on Facebook so buyers stop messaging." }),
      h("ol", { class: "steps" },
        h("li", { text: "Open your Marketplace listings." }),
        h("li", { text: "Find this item, tap ⋯ and choose Mark as sold." }),
        h("li", { text: "Come back and tap Done." }),
      ),
      h("a", { class: "button primary", href: FB_SELLING, target: "_blank", rel: "noopener" }, "Open my listings"),
    ),
    h("div", { class: "row2" },
      h("button", { class: "primary", onclick: () => finish(jobId, "Marked sold") }, "Done"),
      h("button", { onclick: leave }, "Not now"),
    ),
  );
}

async function finish(jobId, message) {
  try {
    const reply = await api("POST", `/v1/jobs/${jobId}/complete`, {});
    toast(reply.follow_up === "mark_sold" ? "Saved. It already left the site, so mark it sold next." : message);
    state.queue = null;
    route("queue");
  } catch {
    toast("Couldn't save. Check your internet and try again.");
  }
}

async function fail(jobId) {
  const note = prompt("What went wrong? (helps fix it)") ?? "";
  try {
    await api("POST", `/v1/jobs/${jobId}/fail`, { note: note || "web: couldn't post" });
  } catch { /* the claim expires on its own */ }
  state.queue = null;
  route("queue");
}

function renderSettings() {
  setChrome("Settings", { back: () => route("queue") });
  show(
    h("div", { class: "card" },
      h("h2", { text: store.get(NAME_KEY) || "This device" }),
      h("p", { class: "muted", text: "Connected to the zentanee lister queue." }),
      h("button", { onclick: () => { if (confirm("Disconnect this device?")) { store.del(TOKEN_KEY); route("pair"); } } }, "Disconnect"),
    ),
    h("div", { class: "card" },
      h("h2", { text: "Android phone?" }),
      h("p", { class: "muted", text: "The Android app fills Facebook's form for you; you only check it and tap Publish." }),
      h("a", { class: "button", href: "/download/zentanee-lister.apk" }, "Download the Android app"),
    ),
  );
}

// ── routing ────────────────────────────────────────────────────────────────
function route(name, arg) {
  const hash = arg ? `#${name}/${arg}` : `#${name}`;
  if (location.hash !== hash) history.pushState(null, "", hash);
  render();
}

function render() {
  window.scrollTo(0, 0);
  const [name, arg] = location.hash.slice(1).split("/");
  if (!store.get(TOKEN_KEY)) return renderPair();
  if (name === "post" && arg) return renderPost(arg);
  if (name === "sold" && arg) return renderSold(arg);
  if (name === "settings") return renderSettings();
  return renderQueue();
}

settingsBtn.addEventListener("click", () => route("settings"));
window.addEventListener("popstate", render);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && (location.hash === "" || location.hash === "#queue") && store.get(TOKEN_KEY)) renderQueue();
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
render();
