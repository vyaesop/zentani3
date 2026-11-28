# Facebook Marketplace lister

Gets zentanee products onto Facebook Marketplace with one tap per item, and
marks them sold when they leave the site. Facebook has no listing API, so the
work happens on the team's phones, inside their own Facebook login; a person
always presses Publish.

```
Django (zentanee.vercel.app)              Cloudflare Worker (zent-marketplace)           Phones
──────────────────────────                ─────────────────────────────────────          ──────
product saved live / gone  ──signed──▶   /v1/hooks/django  → D1 queue              ◀──  Android app (marketplace/app)
daily cron: full snapshot  ──signed──▶   jobs: list / mark_sold, pacing, pairing   ◀──  web lister (worker/public, iPhone + PC)
admin bot /marketplace     ──signed──▶   one-time pairing code                     ──▶  Telegram alerts (fill failures, new items)
```

The phones only ever talk to the Worker, so the lister never wakes Neon.

## Pieces

| Path | What |
| --- | --- |
| `store/services/marketplace.py` | Builds listing data, signs and sends events, the snapshot, pairing codes |
| `store/signals.py` | Sends an event when a product goes live, leaves the site, or changes price/title while live |
| `store/tasks.py` | The daily Vercel cron (`vercel-cron` user agent) also sends the snapshot |
| `store/management/commands/marketplace_sync.py` | `--status`, `--snapshot`, `--backfill ID…`, `--backfill-recent N` |
| `store/services/admin_bot.py` | `/marketplace` gives a pairing code, app links and queue counts |
| `marketplace/worker` | Hono API on Workers + D1, and the web lister PWA in `public/` |
| `marketplace/app` | Expo (SDK 58) Android app that fills Facebook's form in a WebView |

## Straight from a supplier post (no website step)

Each supplier review card in the admin bot has **🛍 Marketplace (supplier photos)**.
One tap queues the item with its Gemini title/description, the markup price
(supplier + delivery cover + margin) and the supplier's own photos; no pictures
to make and nothing published on the website.

- Photos are never stored by us. The bot already holds each one as a Telegram
  file id; the Worker's `/photos/tg/<file_id>` fetches it with the bot token
  when a phone downloads it (edge-cached a day). It only serves photos of
  queued supplier items. Resolution is the supplier preview's (~800 px).
- Queue ids for supplier items are `1_000_000_000 + SupplierItem.pk`, and the
  Worker records `source = 'supplier'`, so the daily site snapshot never retires them.
- Suppliers never say when they sell out, so these listings go to Mark sold
  after `SUPPLIER_MARKETPLACE_MAX_DAYS` (14) via the daily intake run, or at once
  with **🛍 Remove from Marketplace** on the card.
- Publishing the same item on the website later does not list it a second time.

## Queue rules (worker/src/queue.ts)

- A product gets one `list` job when it is new to the queue or comes back to the site. Repeated syncs of a live product never re-queue it.
- The very first snapshot is a **baseline**: products already on the site are recorded, not queued. Use `marketplace_sync --backfill…` to post older stock on purpose.
- When a product leaves the site, a queued `list` job is cancelled; if it is on Facebook, the device that listed it gets a `mark_sold` job.
- Pacing per device: `DAILY_LIMIT` (5) per Addis day and `MIN_GAP_MINUTES` (15) between posts. Marking sold is never paced.
- Claims expire after 2 hours. A `list` job that fails 3 times is parked and the owner gets a Telegram alert.

## The fill recipe

What the app looks for on Facebook's form (field labels, the category and
condition options) is data served by `GET /v1/recipe`, defaulting to
`worker/src/recipe.ts`. When Facebook renames something:

1. Fix the pattern in `worker/src/recipe.ts`, bump `version`, run `npm test` in both `worker` and `app`.
2. Deploy the Worker. Phones pick it up within 10 minutes. No app build needed.

Fill failures are reported to `/v1/events` and alert Telegram at most once per field per 12 hours.
The app uses Facebook's **desktop** site: in phase 0 (2026-11-28) the mobile site priced in US dollars,
only reacted to touch and dropped photos, while the desktop form took birr and every field.

## Operating it

Secrets live outside the repo in `C:\Users\PC\.zent-marketplace\`:
`secrets.env` (MARKETPLACE_SYNC_URL/SECRET), `lister-release.keystore` and its password. Back them up;
without the keystore, installed phones cannot be updated.

```bash
# Django side (Vercel env): MARKETPLACE_SYNC_URL, MARKETPLACE_SYNC_SECRET (both from secrets.env)
python manage.py marketplace_sync --status
python manage.py marketplace_sync --snapshot
python manage.py marketplace_sync --backfill-recent 5

# Worker
cd marketplace/worker
npm test                         # 38 API tests in workerd with a local D1
npx wrangler deploy              # API + web lister
npx wrangler d1 migrations apply zent-marketplace --remote   # after adding a migration
npx wrangler secret put WEBHOOK_SECRET                       # also TELEGRAM_BOT_TOKEN, TELEGRAM_ALERT_CHAT_ID

# Android app
cd marketplace/app
npm run typecheck && npx expo lint && npm test
# Windows can't build it (260-char path limit in the native builds): build on GitHub, sign here.
gh workflow run marketplace-apk.yml --repo vyaesop/zentani3
gh run download <run-id> --repo vyaesop/zentani3 -n zentanee-lister-unsigned-arm64-v8a
bash scripts/build-apk.sh app-release.apk   # signs -> app/build/zentanee-lister.apk
# ~30 MB is over the Worker's 25 MB asset limit: publish it as a GitHub release.
gh release create lister-v1.0.0 build/zentanee-lister.apk --repo vyaesop/zentani3
# /download/zentanee-lister.apk on the Worker redirects to APK_URL (wrangler.jsonc).
```

Bump `expo.android.versionCode` in `app.json` for every APK you hand out.

## Using it

1. In the admin bot, send `/marketplace`. It replies with a code that works once, for 15 minutes.
2. Android: install the app from the bot's button, enter the code, log in to Facebook once inside the app.
   Open an item: the form fills itself; check it, tap **Next** and **Publish**, then **Yes, it's posted**.
3. iPhone or computer: open the web lister, enter the code. Each item shows the photos to save and each
   field to copy, with a button to open Marketplace.
4. Items that leave the site show up under **Mark sold**.

## Not done yet

- **iPhone app.** The plan is a free-Apple-ID sideload (SideStore/AltStore, re-signed every 7 days) of an
  unsigned IPA built on GitHub's macOS runners. Until then the iPhone teammate uses the web lister.
- Editing a live Facebook listing when the price changes on the site. The queue keeps the latest data;
  listings already on Facebook keep the price they were posted with.
