-- Where a queued product comes from:
--   'site'     a zentanee website product (Django Product.pk)
--   'supplier' a supplier post sent straight to Marketplace with the supplier's
--              photos (id = 1_000_000_000 + SupplierItem.pk)
-- The daily site snapshot only ever retires 'site' products.
ALTER TABLE products ADD COLUMN source TEXT NOT NULL DEFAULT 'site';
