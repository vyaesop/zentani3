// Code injected into Facebook's pages inside the WebView.
//
// Hermes does not keep function source, so this must stay a plain string.
// Rules for editing: ES2017 only, no backticks, no "${" sequences and no
// backslash-u escapes anywhere in this file (tooling has mangled them).
//
// What to look for (labels, options) comes from the server's recipe, so most
// Facebook form changes are fixed there without a new app build. This script
// NEVER clicks Next, Publish or Post: a person does that.
//
// Tested against fixtures in tests/ (node --test), see tests/fill.test.mjs.

export const SCRIPT_VERSION = 9;

export const BRIDGE = String.raw`
(function () {
  var VERSION = 9;
  if (window.__zm && window.__zm.v === VERSION) { return; }
  var zm = { v: VERSION };
  window.__zm = zm;

  function post(o) {
    try {
      window.ReactNativeWebView.postMessage(JSON.stringify(o));
    } catch (e) {
      if (o.type === 'ready' || o.type === 'error') {
        try { location.href = 'zmlog://' + o.type + '?' + encodeURIComponent(JSON.stringify(o).slice(0, 1500)); } catch (e2) {}
      }
    }
  }
  zm.post = post;

  // ---- URL tracking (Facebook is a single-page app) ----
  var lastUrl = location.href;
  function tick() {
    if (location.href !== lastUrl) { lastUrl = location.href; post({ type: 'url', url: lastUrl }); }
  }
  try {
    ['pushState', 'replaceState'].forEach(function (k) {
      var orig = history[k];
      history[k] = function () { var r = orig.apply(this, arguments); setTimeout(tick, 0); return r; };
    });
  } catch (e) { post({ type: 'error', where: 'history-hook', msg: String(e) }); }
  window.addEventListener('popstate', tick);
  setInterval(tick, 1000);

  // ---- helpers ----
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function norm(s) { return String(s || '').replace(/\s+/g, ' ').trim().toLowerCase(); }
  function short(s, n) { return String(s || '').replace(/\s+/g, ' ').trim().slice(0, n || 60); }
  function arr(list) { return Array.prototype.slice.call(list); }
  function rx(list) {
    return (list || []).map(function (s) { try { return new RegExp(s, 'i'); } catch (e) { return null; } }).filter(Boolean);
  }

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) { return false; }
    var r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) { return false; }
    var cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  }
  function isTextual(el) {
    return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable;
  }
  function valueOf(el) {
    if (el.isContentEditable) { return el.innerText; }
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') { return el.value; }
    return el.innerText || el.textContent || '';
  }
  function textOfIds(ids) {
    return ids.split(/\s+/).map(function (id) {
      var n = document.getElementById(id); return n ? n.textContent : '';
    }).join(' ');
  }
  function firstText(node) {
    var w = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    var n;
    while ((n = w.nextNode())) { var s = n.nodeValue.trim(); if (s) { return s; } }
    return '';
  }
  function labelOf(el) {
    var parts = [];
    var a = el.getAttribute('aria-label'); if (a) { parts.push(a); }
    var lb = el.getAttribute('aria-labelledby'); if (lb) { parts.push(textOfIds(lb)); }
    if (el.labels && el.labels.length) { parts.push(firstText(el.labels[0])); }
    var wrap = el.closest('label');
    if (wrap && wrap !== el) { parts.push(firstText(wrap)); }
    if (!isTextual(el) && !parts.length) { parts.push(firstText(el)); }
    var ph = el.getAttribute('placeholder'); if (ph) { parts.push(ph); }
    if (!parts.length) {
      var p = el.parentElement, depth = 0;
      while (p && depth < 3) {
        var t = (p.innerText || '').trim();
        if (t && t.length < 60) { parts.push(t); break; }
        p = p.parentElement; depth++;
      }
    }
    return short(parts.join(' | '), 120);
  }
  // Each label part separately, so "^title" matches "Title | Title".
  function labelParts(el) { return labelOf(el).split(' | '); }
  function matchesAny(res, el) {
    var parts = labelParts(el);
    for (var i = 0; i < res.length; i++) {
      for (var j = 0; j < parts.length; j++) { if (res[i].test(parts[j])) { return true; } }
    }
    return false;
  }

  var FIELD_SEL = 'input:not([type=hidden]):not([type=file]):not([type=checkbox]):not([type=radio]):not([type=search]), textarea, [contenteditable="true"], [role=combobox], [aria-haspopup="listbox"], [aria-haspopup="menu"]';
  function allFields() { return arr(document.querySelectorAll(FIELD_SEL)).filter(isVisible); }

  // kind: 'text' = typeable box, 'select' = dropdown (or typeahead combobox), 'any'
  function findField(res, kind) {
    var fields = allFields();
    for (var j = 0; j < fields.length; j++) {
      var f = fields[j];
      var textual = isTextual(f);
      var combo = f.getAttribute('role') === 'combobox' || f.hasAttribute('aria-haspopup');
      if (kind === 'text' && (!textual || combo)) { continue; }
      if (kind === 'select' && textual && !combo) { continue; }
      if (matchesAny(res, f)) { return f; }
    }
    return null;
  }
  async function waitFor(fn, ms) {
    var end = Date.now() + ms;
    while (Date.now() < end) {
      var v = null;
      try { v = fn(); } catch (e) {}
      if (v) { return v; }
      await sleep(250);
    }
    return null;
  }

  async function typeInto(el, val) {
    el.scrollIntoView({ block: 'center' });
    el.focus();
    await sleep(80);
    if (el.isContentEditable) {
      document.execCommand('selectAll', false, null);
      document.execCommand('insertText', false, val);
    } else {
      if (el.select) { el.select(); }
      var ok = false;
      try { ok = document.execCommand('insertText', false, val); } catch (e) {}
      if (!ok || norm(el.value) !== norm(val)) {
        var proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, val);
        el.dispatchEvent(new Event('input', { bubbles: true }));
      }
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }
    await sleep(200);
  }

  function realClick(el) {
    el.scrollIntoView({ block: 'center' });
    var r = el.getBoundingClientRect();
    var base = { bubbles: true, cancelable: true, view: window, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 };
    ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach(function (t) {
      var isPtr = t.indexOf('pointer') === 0 && window.PointerEvent;
      var init = Object.assign({}, base, isPtr ? { pointerId: 1, isPrimary: true, pointerType: 'mouse' } : {});
      el.dispatchEvent(isPtr ? new PointerEvent(t, init) : new MouseEvent(t, init));
    });
    el.click();
  }

  var OPTION_SEL = '[role=option], [role=menuitem], [role=menuitemradio], [role=radio], [role=listbox] [role=button], [role=dialog] [role=button], [role=menu] [role=button], [role=listbox] [tabindex], [role=dialog] [tabindex]';
  function visibleOptions() {
    return arr(document.querySelectorAll(OPTION_SEL)).filter(isVisible).filter(function (o) {
      return short(o.innerText || o.textContent, 80).length > 0;
    });
  }

  // Picks the first preferred option; the shortest matching text wins so the
  // option itself is chosen, not a list that contains it.
  async function pickFromDropdown(trigger, wanted, searchText) {
    if (isTextual(trigger)) { await typeInto(trigger, searchText); } else { realClick(trigger); }
    var opts = await waitFor(function () { var o = visibleOptions(); return o.length ? o : null; }, 5000) || [];
    var texts = opts.map(function (o) { return short(o.innerText || o.textContent, 60); });
    for (var i = 0; i < wanted.length; i++) {
      var hit = -1, bestLen = 1e9;
      for (var j = 0; j < opts.length; j++) {
        if (wanted[i].test(texts[j]) && texts[j].length < bestLen) { hit = j; bestLen = texts[j].length; }
      }
      if (hit >= 0) {
        realClick(opts[hit]);
        await sleep(700);
        return { picked: texts[hit], options: texts.slice(0, 40) };
      }
    }
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    return { picked: null, options: texts.slice(0, 40) };
  }

  function b64ToFile(img) {
    var bin = atob(img.b64);
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) { bytes[i] = bin.charCodeAt(i); }
    return new File([bytes], img.name, { type: img.mime, lastModified: Date.now() });
  }
  function countThumbs() {
    return document.querySelectorAll('img[src^="blob:"], img[src^="data:image"]').length;
  }
  function photoCountFromText() {
    var m = /photos\D{0,4}(\d+)\s*\/\s*\d+/i.exec(document.body ? document.body.innerText : '');
    return m ? parseInt(m[1], 10) : null;
  }
  function pickFileInput() {
    var inputs = arr(document.querySelectorAll('input[type=file]'));
    return inputs.filter(function (i) { return /image/.test(i.accept || ''); })[0] || inputs[0] || null;
  }
  function giveFiles(input, files) {
    var dt = new DataTransfer();
    files.forEach(function (f) { dt.items.add(f); });
    input.files = dt.files;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }
  async function setPhotos(images) {
    var input = pickFileInput();
    if (!input) { return { status: 'fail', detail: 'no photo upload box found' }; }
    var before = countThumbs();
    var files = images.map(b64ToFile);
    if (input.multiple) {
      giveFiles(input, files);
    } else {
      for (var i = 0; i < files.length; i++) {
        var inp = pickFileInput();
        if (!inp) { break; }
        giveFiles(inp, [files[i]]);
        await sleep(1200);
      }
    }
    await waitFor(function () {
      var n = photoCountFromText();
      return (n !== null && n >= images.length) || countThumbs() - before >= images.length;
    }, 12000);
    var counted = photoCountFromText();
    var added = counted !== null ? counted : countThumbs() - before;
    if (added === images.length) { return { status: 'ok', detail: added + ' photos added' }; }
    if (added > images.length) { return { status: 'check', detail: added + ' photos on the form for ' + images.length + ' sent - remove any duplicate' }; }
    if (added > 0) { return { status: 'check', detail: 'only ' + added + ' of ' + images.length + ' photos showed up' }; }
    return { status: 'check', detail: 'photos handed over but none showed up yet - look at the form' };
  }

  function findButton(res) {
    var buttons = arr(document.querySelectorAll('[role=button], button')).filter(isVisible);
    for (var i = 0; i < buttons.length; i++) {
      var t = short(buttons[i].getAttribute('aria-label') || buttons[i].innerText, 80);
      for (var j = 0; j < res.length; j++) { if (res[j].test(t)) { return buttons[i]; } }
    }
    return null;
  }

  // ---- public: fill a create-listing form ----
  zm.fill = async function (p, recipe) {
    var F = recipe.fields;
    var results = [];
    function rep(field, status, detail) {
      var r = { field: field, status: status, detail: detail || '' };
      results.push(r);
      post({ type: 'step', step: r });
    }
    async function step(name, fn) {
      try { await fn(); } catch (e) { rep(name, 'fail', 'error: ' + (e && e.message ? e.message : String(e))); }
    }
    async function textField(name, rule, value, required) {
      await step(name, async function () {
        if (!value) { return; }
        var res = rx(rule.labels);
        var el = findField(res, 'text');
        if (!el) { if (required) { rep(name, 'fail', 'field not found'); } else { rep(name, 'check', 'no ' + name + ' field on this form'); } return; }
        await typeInto(el, value);
        var v = valueOf(findField(res, 'text') || el);
        rep(name, norm(v) === norm(value) ? 'ok' : 'fail', norm(v) === norm(value) ? '' : 'form shows: ' + short(v));
      });
    }

    var titleRes = rx(F.title.labels);
    var form = await waitFor(function () { return findField(titleRes, 'text'); }, 20000);
    if (!form) {
      rep('form', 'fail', 'the listing form did not appear on ' + location.pathname);
      post({ type: 'fillDone', results: results, inspect: inspect() });
      return;
    }

    await step('photos', async function () {
      var r = await setPhotos(p.images);
      rep('photos', r.status, r.detail);
    });

    await textField('title', F.title, p.title, true);

    await step('price', async function () {
      var res = rx(F.price.labels);
      var el = findField(res, 'text');
      if (!el) { rep('price', 'fail', 'field not found'); return; }
      await typeInto(el, String(p.price));
      var v = valueOf(findField(res, 'text') || el);
      var digits = String(v).replace(/[^0-9]/g, '');
      if (digits.indexOf(String(p.price)) !== 0) { rep('price', 'fail', 'form shows: ' + short(v)); return; }
      var context = labelOf(el) + ' ' + v;
      var bad = rx(F.price.currencyBad).some(function (r) { return r.test(context); });
      var good = rx(F.price.currencyOk).some(function (r) { return r.test(v) || r.test(labelOf(el)); });
      if (bad) { rep('price', 'fail', 'the form is not in birr (' + short(context) + ') - do not publish'); }
      else if (good) { rep('price', 'ok', short(v)); }
      else { rep('price', 'check', 'shows ' + short(v) + ' - make sure the currency is birr'); }
    });

    await step('category', async function () {
      var wanted = rx((recipe.categoryOverrides || {})[norm(p.category)] || F.category.want);
      var el = findField(rx(F.category.labels), 'select');
      if (!el) { rep('category', 'fail', 'field not found'); return; }
      var r = await pickFromDropdown(el, wanted, F.category.search);
      if (r.picked) { rep('category', 'ok', r.picked); }
      else { rep('category', 'fail', 'no matching option. Saw: ' + r.options.join(' / ')); }
    });

    await step('condition', async function () {
      var res = rx(F.condition.labels);
      var el = await waitFor(function () { return findField(res, 'select'); }, 4000);
      if (!el) { rep('condition', 'fail', 'field not found'); return; }
      var r = await pickFromDropdown(el, rx(F.condition.want), F.condition.search);
      if (r.picked) { rep('condition', 'ok', r.picked); }
      else { rep('condition', 'fail', 'no "New" option. Saw: ' + r.options.join(' / ')); }
    });

    // Optional details sit behind "More details" on some layouts.
    await step('more details', async function () {
      if (findField(rx(F.size.labels), 'text')) { return; }
      var more = findButton([/^more details/i]);
      if (more) { realClick(more); await sleep(800); }
    });
    await textField('size', F.size, (p.sizes || []).join(', '), false);
    await textField('colour', F.color, p.color, false);
    await textField('brand', F.brand, p.brand, false);
    await textField('description', F.description, p.description, true);
    await textField('sku', F.sku, p.sku, false);

    await step('location', async function () {
      var el = findField(rx(F.location.labels), 'any');
      rep('location', 'check', el ? 'set to ' + (short(valueOf(el)) || '(empty)') : 'not shown');
    });

    post({ type: 'fillDone', results: results, inspect: inspect() });
  };

  // ---- public: after publishing, find the new listing's id ----
  function itemIdOf(link) {
    var m = /\/marketplace\/item\/(\d+)/.exec(link.getAttribute('href') || '');
    return m ? m[1] : null;
  }
  // Distinct listing ids inside an element: more than one means we left the card.
  function listingCount(el) {
    var ids = {};
    arr(el.querySelectorAll('a[href*="/marketplace/item/"]')).forEach(function (a) { var id = itemIdOf(a); if (id) { ids[id] = 1; } });
    return Object.keys(ids).length;
  }
  zm.findListing = async function (title) {
    var want = norm(title);
    var found = await waitFor(function () {
      var links = arr(document.querySelectorAll('a[href*="/marketplace/item/"]'));
      for (var i = 0; i < links.length; i++) {
        var id = itemIdOf(links[i]);
        if (!id) { continue; }
        var card = links[i];
        for (var k = 0; k < 8 && card && listingCount(card.parentElement || card) <= 1; k++) {
          card = card.parentElement;
          if (card && norm(card.innerText).indexOf(want) >= 0) { return id; }
        }
      }
      return null;
    }, 8000);
    post({ type: 'listingId', id: found });
  };

  // ---- public: on "Your listings", point at the one to mark sold ----
  zm.highlight = async function (title) {
    var want = norm(title);
    var el = await waitFor(function () {
      var nodes = arr(document.querySelectorAll('span, div, a')).filter(function (n) {
        return n.children.length <= 2 && norm(n.innerText) === want && isVisible(n);
      });
      return nodes[0] || null;
    }, 10000);
    if (!el) { post({ type: 'highlight', found: false }); return; }
    var card = el;
    for (var k = 0; k < 8 && card.parentElement; k++) {
      var r = card.parentElement.getBoundingClientRect();
      if (r.height > 260) { break; }
      card = card.parentElement;
    }
    card.scrollIntoView({ block: 'center' });
    card.style.outline = '4px solid #2f2f8f';
    card.style.outlineOffset = '4px';
    card.style.borderRadius = '8px';
    post({ type: 'highlight', found: true });
  };

  // ---- diagnostics ----
  function inspect() {
    return {
      url: location.href,
      title: document.title,
      fields: allFields().slice(0, 40).map(function (f) {
        return { tag: f.tagName.toLowerCase(), role: f.getAttribute('role') || '', label: labelOf(f), value: short(valueOf(f), 40) };
      }),
      files: arr(document.querySelectorAll('input[type=file]')).map(function (i) { return { accept: i.accept, multiple: i.multiple }; }),
      buttons: arr(document.querySelectorAll('[role=button], button')).filter(isVisible).map(function (b) {
        return short(b.getAttribute('aria-label') || b.innerText, 40);
      }).filter(Boolean).slice(0, 40)
    };
  }
  zm.inspect = function () { post({ type: 'inspect', data: inspect() }); };

  post({ type: 'ready', url: location.href });
})();
true;
`;

const NL = String.fromCharCode(10);
const BS = String.fromCharCode(92);
const LS_RE = new RegExp(String.fromCharCode(0x2028), "g");
const PS_RE = new RegExp(String.fromCharCode(0x2029), "g");

/** JSON that is also a safe JS expression (U+2028/2029 escaped). */
function js(value: unknown): string {
  return JSON.stringify(value).replace(LS_RE, BS + "u2028").replace(PS_RE, BS + "u2029");
}

/** Wraps a call so any failure is reported back instead of vanishing. */
function guarded(call: string, where: string): string {
  const report = "function (e) { window.__zm.post({ type: 'error', where: '" + where + "', msg: String(e && e.message || e) }); }";
  return [
    BRIDGE,
    "try { Promise.resolve(" + call + ").catch(" + report + "); }",
    "catch (e) { try { window.__zm.post({ type: 'error', where: '" + where + "-sync', msg: String(e && e.message || e) }); } catch (e2) {} }",
    "true;",
  ].join(NL);
}

export function fillCall(payload: unknown, recipe: unknown): string {
  return guarded("window.__zm.fill(" + js(payload) + ", " + js(recipe) + ")", "fill");
}
export function findListingCall(title: string): string {
  return guarded("window.__zm.findListing(" + js(title) + ")", "findListing");
}
export function highlightCall(title: string): string {
  return guarded("window.__zm.highlight(" + js(title) + ")", "highlight");
}
export const INSPECT_CALL = guarded("window.__zm.inspect()", "inspect");
