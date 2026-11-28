-- Zentanee Marketplace lister: queue of Facebook Marketplace work.
-- Timestamps are ISO-8601 UTC strings. Product ids are Django Product.pk.

-- Mirror of zentanee products the queue knows about.
CREATE TABLE products (
  id            INTEGER PRIMARY KEY,
  sku           TEXT    NOT NULL,
  title         TEXT    NOT NULL,
  price         INTEGER NOT NULL,
  payload       TEXT    NOT NULL,          -- JSON listing data (see src/types.ts ListingData)
  live          INTEGER NOT NULL,          -- 1 = active and in stock on the site
  first_seen_at TEXT    NOT NULL,
  updated_at    TEXT    NOT NULL
);

-- Phones / browsers allowed to work the queue. Tokens are stored hashed.
CREATE TABLE devices (
  id               TEXT    PRIMARY KEY,
  name             TEXT    NOT NULL,
  platform         TEXT    NOT NULL DEFAULT 'unknown',
  token_hash       TEXT    NOT NULL UNIQUE,
  telegram_user_id INTEGER,
  daily_limit      INTEGER,                -- NULL = use the DAILY_LIMIT default
  created_at       TEXT    NOT NULL,
  last_seen_at     TEXT,
  revoked_at       TEXT
);

-- One-time codes issued by the admin bot's /marketplace command.
CREATE TABLE pairing_codes (
  code_hash        TEXT    PRIMARY KEY,
  telegram_user_id INTEGER,
  label            TEXT    NOT NULL DEFAULT '',
  expires_at       TEXT    NOT NULL,
  used_at          TEXT
);

-- Work items. 'list' jobs are open to any device; 'mark_sold' jobs belong to
-- the device whose Facebook account holds the listing.
CREATE TABLE jobs (
  id          TEXT    PRIMARY KEY,
  product_id  INTEGER NOT NULL,
  kind        TEXT    NOT NULL CHECK (kind IN ('list', 'mark_sold')),
  status      TEXT    NOT NULL CHECK (status IN ('queued', 'claimed', 'done', 'cancelled', 'failed')),
  device_id   TEXT,
  claimed_at  TEXT,
  finished_at TEXT,
  attempts    INTEGER NOT NULL DEFAULT 0,
  note        TEXT,
  created_at  TEXT    NOT NULL,
  updated_at  TEXT    NOT NULL
);
-- At most one open job of each kind per product.
CREATE UNIQUE INDEX jobs_one_open ON jobs (product_id, kind) WHERE status IN ('queued', 'claimed');
CREATE INDEX jobs_status_created ON jobs (status, created_at);

-- What is (or was) on Facebook, and on whose account.
CREATE TABLE listings (
  product_id    INTEGER PRIMARY KEY,
  device_id     TEXT    NOT NULL,
  state         TEXT    NOT NULL CHECK (state IN ('listed', 'sold')),
  listed_at     TEXT    NOT NULL,
  sold_at       TEXT,
  fb_listing_id TEXT,
  listed_price  INTEGER,
  listed_title  TEXT
);
CREATE INDEX listings_device_listed ON listings (device_id, listed_at);

-- Fill telemetry from the app (pruned after 30 days).
CREATE TABLE events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  device_id  TEXT,
  kind       TEXT NOT NULL,
  data       TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX events_created ON events (created_at);

-- Throttle for Telegram alerts.
CREATE TABLE alerts (
  key     TEXT PRIMARY KEY,
  sent_at TEXT NOT NULL
);

-- Small settings, e.g. the fill recipe.
CREATE TABLE config (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
