from django.db.models.signals import post_delete, post_init, post_save
from django.dispatch import receiver

from store.cache_utils import bump_catalog_version, invalidate_menus
from store.models import BackgroundTask, Brand, Category, Product, ProductImages, ProductSizeStock
from store.services import marketplace
from store.tasks import enqueue
from store.telegram_notify import telegram_autopublish_suspended


def _enqueue_product_post(product):
    enqueue(BackgroundTask.TYPE_TELEGRAM_PRODUCT_POST, {"product_id": product.id})


@receiver(post_save, sender=Category)
@receiver(post_delete, sender=Category)
@receiver(post_save, sender=Brand)
@receiver(post_delete, sender=Brand)
def invalidate_menu_caches(sender, **kwargs):
    invalidate_menus()
    bump_catalog_version()


@receiver(post_save, sender=Product)
@receiver(post_delete, sender=Product)
@receiver(post_save, sender=ProductSizeStock)
@receiver(post_delete, sender=ProductSizeStock)
def invalidate_catalog_caches(sender, **kwargs):
    bump_catalog_version()


@receiver(post_save, sender=Product)
def post_product_to_telegram(sender, instance, **kwargs):
    if telegram_autopublish_suspended():
        return
    if not instance.is_active or instance.is_sold_out:
        return
    _enqueue_product_post(instance)


# ── Facebook Marketplace lister (store.services.marketplace) ───────────────
# Only changes that matter to a Marketplace listing are sent: going live or
# leaving the site, and price/title edits while live. Bulk .update() calls
# bypass these signals; the daily snapshot catches those.

_FINGERPRINT_FIELDS = {"is_active", "is_sold_out", "price", "title"}


def _marketplace_fingerprint(product):
    return (marketplace.is_live(product), product.price, product.title)


@receiver(post_init, sender=Product)
def remember_marketplace_state(sender, instance, **kwargs):
    # Never touch deferred fields here: reading one loads it through a new
    # instance, whose post_init would read it again (infinite recursion with
    # .only()/.defer() querysets). Unknown state just means "send on save".
    if not instance.pk or _FINGERPRINT_FIELDS & instance.get_deferred_fields():
        instance._marketplace_fingerprint = None
        return
    instance._marketplace_fingerprint = _marketplace_fingerprint(instance)


@receiver(post_save, sender=Product)
def sync_product_to_marketplace(sender, instance, created, **kwargs):
    before = getattr(instance, "_marketplace_fingerprint", None)
    after = _marketplace_fingerprint(instance)
    instance._marketplace_fingerprint = after
    if created or before is None:
        if after[0]:
            marketplace.product_changed(instance)
        return
    was_live, is_live_now = before[0], after[0]
    if was_live != is_live_now or (is_live_now and before[1:] != after[1:]):
        marketplace.product_changed(instance)


@receiver(post_delete, sender=Product)
def remove_product_from_marketplace(sender, instance, **kwargs):
    marketplace.product_deleted(instance.pk)


@receiver(post_save, sender=ProductImages)
def post_product_gallery_update_to_telegram(sender, instance, created, **kwargs):
    if telegram_autopublish_suspended():
        return
    if not created or not instance.product:
        return
    product = instance.product
    if not product.is_active or product.is_sold_out:
        return
    _enqueue_product_post(product)
