"""Facebook Marketplace lister sync.

Zentanee tells the lister queue (a Cloudflare Worker, see marketplace/README.md)
which products are live, so the lister app on the team's phones can post them
to Facebook Marketplace and mark them sold when they leave the site.

Two paths keep the queue right:
  * events: a product save that changes whether it is live (or its price or
    title while live) sends one signed request after the transaction commits;
  * snapshot: the daily Vercel cron sends the full list of live products, which
    catches the bulk `.update()` paths that bypass model signals.
The Worker is idempotent and only queues work on transitions, so repeats are
harmless. Every call is best-effort: a failure is logged and never breaks the
save, the bot or the cron that triggered it.

Nothing here runs unless MARKETPLACE_SYNC_URL and MARKETPLACE_SYNC_SECRET are set.
"""
import hashlib
import hmac
import json
import logging
import time
from urllib import error, request

from django.conf import settings
from django.db import transaction

from store.telegram_notify import _cloudinary_cloud_name, _normalized_media_name, product_site_url

logger = logging.getLogger(__name__)

EVENT_TIMEOUT_SECONDS = 4
SNAPSHOT_TIMEOUT_SECONDS = 25
MAX_IMAGES = 10
# Real JPEG bytes at a size Facebook accepts quickly.
CLOUDINARY_TRANSFORM = "f_jpg,w_1200,q_82"
LISTING_FOOTER = "Delivery available in Addis Ababa. Message us to order."


def is_enabled():
    return bool(getattr(settings, "MARKETPLACE_SYNC_URL", "") and getattr(settings, "MARKETPLACE_SYNC_SECRET", ""))


def is_live(product):
    return bool(product.is_active and not product.is_sold_out)


def _image_url(field_file):
    name = getattr(field_file, "name", "") or ""
    if not name:
        return None
    cloud_name = _cloudinary_cloud_name()
    normalized = _normalized_media_name(name)
    if cloud_name and normalized:
        return f"https://res.cloudinary.com/{cloud_name}/image/upload/{CLOUDINARY_TRANSFORM}/v1/media/{normalized}"
    try:
        url = field_file.url
    except ValueError:
        return None
    return url if url.startswith("https://") else None


def image_urls(product):
    urls = []
    for candidate in [product.product_image] + [img.image for img in product.p_images.all()]:
        url = _image_url(candidate)
        if url and url not in urls:
            urls.append(url)
        if len(urls) >= MAX_IMAGES:
            break
    return urls


def compose_description(summary, sizes, color, material):
    lines = [(summary or "").strip(), ""]
    if sizes:
        lines.append("Sizes: " + ", ".join(sizes))
    if (color or "").strip():
        lines.append("Colour: " + color.strip())
    if (material or "").strip():
        lines.append("Material: " + material.strip())
    lines += ["", LISTING_FOOTER]
    return "\n".join(lines).strip()


def listing_description(product, sizes):
    return compose_description(product.short_description or product.title, sizes, product.color, product.material)


def listing_data(product):
    """What the phone needs to fill a Marketplace listing for this product."""
    sizes = [size for size in (product.available_sizes or "").split(",") if size.strip()]
    brand = product.display_brand
    return {
        "id": product.pk,
        "sku": product.sku,
        "title": product.title,
        "price": int(product.price),
        "description": listing_description(product, sizes),
        "images": image_urls(product),
        "sizes": sizes,
        "color": product.color or "",
        "material": product.material or "",
        "brand": brand.title if brand else "",
        "category": product.category.title if product.category_id else "",
        "url": product_site_url(product),
        "source": "site",
    }


def _on_marketplace_from_supplier(product):
    """A site product whose supplier item already went to Marketplace with the
    supplier's photos: listing it again would make a duplicate."""
    return product.supplier_items.filter(marketplace_at__isnull=False, marketplace_removed_at__isnull=True).exists()


def signature(secret, timestamp, body):
    """hex(HMAC-SHA256(secret, "<timestamp>.<body>")), as the Worker verifies it."""
    return hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()


def _post(payload, *, timeout=EVENT_TIMEOUT_SECONDS):
    """Sends one signed event. Returns the decoded JSON reply, or None on any failure."""
    if not is_enabled():
        return None
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    timestamp = str(int(time.time()))
    url = settings.MARKETPLACE_SYNC_URL.rstrip("/") + "/v1/hooks/django"
    req = request.Request(
        url,
        data=body.encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "zentanee-marketplace-sync/1",
            "X-Zent-Timestamp": timestamp,
            "X-Zent-Signature": signature(settings.MARKETPLACE_SYNC_SECRET, timestamp, body),
        },
    )
    try:
        with request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace") if hasattr(exc, "read") else ""
        logger.warning("Marketplace sync %s rejected: HTTP %s %s", payload.get("event"), exc.code, detail)
    except (error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("Marketplace sync %s failed: %s", payload.get("event"), exc)
    return None


def _product_for_sync(product_id):
    from store.models import Product

    return (
        Product.objects.select_related("category", "brand")
        .prefetch_related("p_images", "size_inventory")
        .filter(pk=product_id)
        .first()
    )


def send_product_state(product_id):
    """Reports the product's current state (live -> listing data, else gone)."""
    product = _product_for_sync(product_id)
    if product is None or not is_live(product):
        return _post({"event": "product.gone", "product_id": product_id})
    if _on_marketplace_from_supplier(product):
        return None
    data = listing_data(product)
    if not data["images"]:
        logger.warning("Marketplace sync skipped product %s: it has no publishable images", product_id)
        return None
    return _post({"event": "product.live", "product": data})


def product_changed(product):
    """Schedules a state report for after the current transaction commits."""
    if not is_enabled() or not getattr(product, "pk", None):
        return
    product_id = product.pk
    transaction.on_commit(lambda: send_product_state(product_id))


def product_deleted(product_id):
    if not is_enabled():
        return
    transaction.on_commit(lambda: _post({"event": "product.gone", "product_id": product_id}))


def live_products_queryset():
    from store.models import Product, SupplierItem

    on_marketplace_from_supplier = SupplierItem.objects.filter(
        marketplace_at__isnull=False, marketplace_removed_at__isnull=True, product__isnull=False
    ).values("product_id")
    return (
        Product.objects.filter(is_active=True)
        .exclude(is_sold_out=True)
        # Already on Marketplace with the supplier's photos (see _on_marketplace_from_supplier).
        .exclude(pk__in=on_marketplace_from_supplier)
        .select_related("category", "brand")
        .prefetch_related("p_images", "size_inventory")
        .order_by("pk")
    )


def send_snapshot():
    """Sends every live product; the Worker queues new ones and retires missing ones."""
    if not is_enabled():
        return None
    products = [data for data in (listing_data(p) for p in live_products_queryset()) if data["images"]]
    return _post({"event": "snapshot", "products": products}, timeout=SNAPSHOT_TIMEOUT_SECONDS)


def backfill(product_ids):
    """Queues specific already-live products (older stock) for listing."""
    return _post({"event": "backfill", "product_ids": [int(pk) for pk in product_ids]})


def create_pairing_code(telegram_user_id, label):
    return _post({"event": "pairing.create", "telegram_user_id": telegram_user_id, "label": label[:80]})


def queue_status():
    reply = _post({"event": "status"})
    return (reply or {}).get("stats")


def app_links():
    """Where the team gets the lister: the PWA and the Android download."""
    base = (getattr(settings, "MARKETPLACE_SYNC_URL", "") or "").rstrip("/")
    if not base:
        return None
    return {"pwa": base + "/", "android": base + "/download/zentanee-lister.apk"}


# ── Straight from a supplier post (supplier photos, no website product) ──────

# Worker product ids for supplier items live far above Django Product ids so
# the two can never collide in the queue.
SUPPLIER_ID_OFFSET = 1_000_000_000
MAX_SUPPLIER_PHOTOS = 10


class SupplierListingError(Exception):
    """A supplier item can't go to Marketplace yet; the message says why."""


def supplier_listing_id(item):
    return SUPPLIER_ID_OFFSET + item.pk


def supplier_photo_urls(item):
    """The item's supplier photos, served by the Worker straight from Telegram.

    Supplier photos are never stored by us: the admin bot already holds each
    one as a Telegram file id, and the Worker fetches it with the bot token
    when a phone downloads it.
    """
    base = settings.MARKETPLACE_SYNC_URL.rstrip("/")
    photos = {photo.position: photo for photo in item.post.photos.all()}
    positions = list(item.photo_positions or []) or sorted(photos)
    urls = []
    for position in positions:
        photo = photos.get(position)
        if photo is not None and photo.telegram_file_id:
            urls.append(f"{base}/photos/tg/{photo.telegram_file_id}")
    return urls[:MAX_SUPPLIER_PHOTOS]


def supplier_listing_data(item):
    from store.services.inventory import parse_size_list
    from store.services.supplier_intake import sku_base

    copy = item.copy or {}
    sizes = parse_size_list(item.sizes)
    return {
        "id": supplier_listing_id(item),
        "sku": sku_base(item),
        "title": item.title,
        "price": int(item.price),
        "description": compose_description(copy.get("short_description") or item.title, sizes, item.color, copy.get("material")),
        "images": supplier_photo_urls(item),
        "sizes": sizes,
        "color": item.color or "",
        "material": copy.get("material") or "",
        "brand": "",
        "category": item.category.title if item.category_id else "",
        "url": "",
        "source": "supplier",
    }


def queue_supplier_item(item, *, now=None):
    """Send one supplier item to the Marketplace queue. Raises SupplierListingError."""
    from django.utils import timezone

    if not is_enabled():
        raise SupplierListingError("The Marketplace lister isn't set up on the server.")
    if item.on_marketplace:
        raise SupplierListingError("It's already on the Marketplace queue.")
    if item.product_id and item.product.is_active:
        raise SupplierListingError("It's live on the site, so it goes to Marketplace from there.")
    if item.price is None:
        raise SupplierListingError("Set the price first (Edit).")
    data = supplier_listing_data(item)
    if not data["images"]:
        raise SupplierListingError("Its supplier photos aren't on Telegram any more.")
    reply = _post({"event": "product.live", "product": data})
    if not reply or not reply.get("ok"):
        raise SupplierListingError("Couldn't reach the Marketplace queue. Try again in a minute.")
    item.marketplace_at = now or timezone.now()
    item.marketplace_removed_at = None
    item.save(update_fields=["marketplace_at", "marketplace_removed_at", "updated_at"])
    return reply.get("result") or {}


def remove_supplier_item(item, *, now=None):
    """Take a supplier item off Marketplace: queued -> cancelled, listed -> mark sold."""
    from django.utils import timezone

    if not item.on_marketplace:
        raise SupplierListingError("It isn't on Marketplace.")
    reply = _post({"event": "product.gone", "product_id": supplier_listing_id(item)})
    if not reply or not reply.get("ok"):
        raise SupplierListingError("Couldn't reach the Marketplace queue. Try again in a minute.")
    item.marketplace_removed_at = now or timezone.now()
    item.save(update_fields=["marketplace_removed_at", "updated_at"])


def retire_old_supplier_listings(*, now=None):
    """Supplier stock vanishes without notice: retire supplier-photo listings
    after SUPPLIER_MARKETPLACE_MAX_DAYS. Returns how many were retired."""
    from datetime import timedelta

    from django.utils import timezone

    from store.models import SupplierItem

    if not is_enabled():
        return 0
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.SUPPLIER_MARKETPLACE_MAX_DAYS)
    retired = 0
    for item in SupplierItem.objects.filter(marketplace_at__lt=cutoff, marketplace_removed_at__isnull=True):
        try:
            remove_supplier_item(item, now=now)
            retired += 1
        except SupplierListingError as exc:
            logger.warning("Could not retire supplier listing %s: %s", item.pk, exc)
    return retired


def queue_supplier_post(post, *, now=None):
    """The automatic path: list a reviewed supplier post with Gemini's layout
    guess and queue every item that has a price. Telegram gets no new
    messages; the post's summary is edited to say where it went.

    Returns (queued_count, problems) where problems are "title: reason" strings.
    Raises IntakeError if the post was already handled.
    """
    from store.models import SupplierPost
    from store.services import admin_bot
    from store.services import supplier_intake as intake

    layout = (post.analysis or {}).get("layout_guess")
    if layout not in (SupplierPost.LAYOUT_SINGLE, SupplierPost.LAYOUT_COLOURS, SupplierPost.LAYOUT_SEPARATE):
        layout = SupplierPost.LAYOUT_SINGLE
    post, items = intake.choose_layout(post, layout, None)
    queued, problems = 0, []
    for item in items:
        try:
            queue_supplier_item(item, now=now)
            queued += 1
        except SupplierListingError as exc:
            problems.append(f"{item.title}: {exc}")
    admin_bot.refresh_post_summaries(post)
    return queued, problems


def open_supplier_posts():
    """Reviewed posts nobody acted on yet, still inside the review window."""
    from datetime import timedelta

    from django.utils import timezone

    from store.models import SupplierPost

    cutoff = timezone.now() - timedelta(days=settings.SUPPLIER_REVIEW_EXPIRY_DAYS)
    return SupplierPost.objects.filter(status=SupplierPost.STATUS_SENT, sent_at__gte=cutoff).select_related("channel")
