"""Facebook Marketplace lister sync: what Django tells the Worker queue, when,
and the admin bot's /marketplace pairing command. HTTP is faked; nothing
leaves the process.
"""
import hashlib
import hmac
import json
import os
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from store.models import Category, Product, ProductImages
from store.services import admin_bot, marketplace
from store.services.inventory import reconcile_sold_out, set_product_sizes
from store.tests_supplier_intake import OWNER_ID, FakeBot

SYNC = {"MARKETPLACE_SYNC_URL": "https://lister.example", "MARKETPLACE_SYNC_SECRET": "s3cret"}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWorker:
    """Records signed requests the way the Worker would receive them."""

    def __init__(self, reply=None):
        self.requests = []
        self.reply = reply or {"ok": True}

    def __call__(self, req, timeout=None):
        body = req.data.decode()
        self.requests.append(
            {
                "url": req.full_url,
                "headers": {k.lower(): v for k, v in req.header_items()},
                "body": json.loads(body),
                "raw": body,
                "timeout": timeout,
            }
        )
        reply = self.reply(json.loads(body)) if callable(self.reply) else self.reply
        return FakeResponse(reply)

    def events(self):
        return [r["body"]["event"] for r in self.requests]


def _product(category, **overrides):
    fields = dict(
        title="Polka Dot Skirt",
        slug=f"polka-{overrides.get('sku', 'a').lower()}",
        sku="MRY904",
        short_description="A satin-look mini skirt.",
        product_image="product/skirt-front.jpg",
        price=Decimal("4500.00"),
        category=category,
        color="Black",
        material="Satin",
        is_active=True,
        is_featured=False,
        is_sold_out=False,
    )
    fields.update(overrides)
    return Product.objects.create(**fields)


@override_settings(**SYNC)
class MarketplaceSyncTests(TestCase):
    def setUp(self):
        self.worker = FakeWorker()
        for target, value in (
            ("store.services.marketplace.request.urlopen", self.worker),
            ("store.services.marketplace._cloudinary_cloud_name", lambda: "demo"),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.category = Category.objects.create(title="Bottoms", slug="bottoms", is_active=True, is_featured=False)

    def _create(self, **overrides):
        with self.captureOnCommitCallbacks(execute=True):
            product = _product(self.category, **overrides)
            ProductImages.objects.create(product=product, image="product-images/skirt-back.jpg")
            set_product_sizes(product, ["S", "M", "L"])
        return product

    def test_new_live_product_is_sent_with_listing_data_after_commit(self):
        product = self._create()
        self.assertEqual(self.worker.events(), ["product.live"])
        sent = self.worker.requests[0]["body"]["product"]
        self.assertEqual(sent["id"], product.pk)
        self.assertEqual(sent["price"], 4500)
        self.assertEqual(sent["sizes"], ["S", "M", "L"])
        self.assertEqual(sent["category"], "Bottoms")
        # Gallery pictures saved later in the same transaction are included.
        self.assertEqual(
            sent["images"],
            [
                "https://res.cloudinary.com/demo/image/upload/f_jpg,w_1200,q_82/v1/media/product/skirt-front.jpg",
                "https://res.cloudinary.com/demo/image/upload/f_jpg,w_1200,q_82/v1/media/product-images/skirt-back.jpg",
            ],
        )
        self.assertIn("Sizes: S, M, L", sent["description"])
        self.assertIn("Colour: Black", sent["description"])
        self.assertTrue(sent["description"].endswith(marketplace.LISTING_FOOTER))

    def test_requests_are_signed_like_the_worker_expects(self):
        self._create()
        req = self.worker.requests[0]
        self.assertEqual(req["url"], "https://lister.example/v1/hooks/django")
        ts = req["headers"]["x-zent-timestamp"]
        expected = hmac.new(b"s3cret", f"{ts}.{req['raw']}".encode(), hashlib.sha256).hexdigest()
        self.assertEqual(req["headers"]["x-zent-signature"], expected)

    def test_inactive_product_is_not_sent(self):
        with self.captureOnCommitCallbacks(execute=True):
            _product(self.category, is_active=False)
        self.assertEqual(self.worker.requests, [])

    def test_unpublish_sends_gone(self):
        product = self._create()
        product = Product.objects.get(pk=product.pk)
        with self.captureOnCommitCallbacks(execute=True):
            product.is_active = False
            product.save(update_fields=["is_active", "updated_at"])
        self.assertEqual(self.worker.events(), ["product.live", "product.gone"])
        self.assertEqual(self.worker.requests[-1]["body"]["product_id"], product.pk)

    def test_irrelevant_edits_send_nothing_but_price_edits_do(self):
        product = self._create()
        product = Product.objects.get(pk=product.pk)
        with self.captureOnCommitCallbacks(execute=True):
            product.fit_notes = "Runs small"
            product.save()
        self.assertEqual(len(self.worker.requests), 1)
        with self.captureOnCommitCallbacks(execute=True):
            product.price = Decimal("4800.00")
            product.save()
        self.assertEqual(self.worker.events(), ["product.live", "product.live"])
        self.assertEqual(self.worker.requests[-1]["body"]["product"]["price"], 4800)

    def test_selling_out_through_inventory_update_sends_gone(self):
        product = self._create()
        product = Product.objects.get(pk=product.pk)
        product.size_inventory.update(quantity=0)
        with self.captureOnCommitCallbacks(execute=True):
            reconcile_sold_out(product)
        self.assertEqual(self.worker.events(), ["product.live", "product.gone"])

    def test_deleting_a_product_sends_gone(self):
        product = self._create()
        product_id = product.pk
        with self.captureOnCommitCallbacks(execute=True):
            Product.objects.get(pk=product_id).delete()
        self.assertEqual(self.worker.requests[-1]["body"], {"event": "product.gone", "product_id": product_id})

    def test_rolled_back_saves_send_nothing(self):
        # Scheduled on commit only; the test transaction never commits here.
        with self.captureOnCommitCallbacks(execute=False):
            _product(self.category)
        self.assertEqual(self.worker.requests, [])

    def test_worker_failures_never_break_the_save(self):
        from urllib.error import URLError

        with patch("store.services.marketplace.request.urlopen", side_effect=URLError("down")):
            with self.captureOnCommitCallbacks(execute=True):
                product = _product(self.category)
        self.assertTrue(Product.objects.filter(pk=product.pk).exists())

    def test_products_without_publishable_images_are_skipped(self):
        with patch("store.services.marketplace._cloudinary_cloud_name", lambda: ""):
            with self.captureOnCommitCallbacks(execute=True):
                _product(self.category)
        self.assertEqual(self.worker.requests, [])

    def test_deferred_loads_do_not_recurse_and_saves_still_sync(self):
        # The sitemap loads products with .only("slug", "updated_at"); the
        # post_init hook must not touch the deferred fields (infinite recursion).
        product = self._create()
        partial = Product.objects.only("slug", "updated_at").get(pk=product.pk)
        self.assertEqual(partial.slug, product.slug)
        partial = Product.objects.only("id", "title").get(pk=product.pk)
        with self.captureOnCommitCallbacks(execute=True):
            partial.title = "Renamed Skirt"
            partial.save(update_fields=["title"])
        self.assertEqual(self.worker.requests[-1]["body"]["product"]["title"], "Renamed Skirt")

    def test_snapshot_sends_every_live_product(self):
        live = self._create(sku="LIVE1", slug="live-1")
        self._create(sku="HIDDEN1", slug="hidden-1", is_active=False)
        sold = self._create(sku="SOLD1", slug="sold-1")
        sold.size_inventory.update(quantity=0)
        reconcile_sold_out(Product.objects.get(pk=sold.pk))
        self.worker.requests.clear()
        self.worker.reply = {"ok": True, "received": 1, "queued": 0, "gone": 0, "baseline": True}
        reply = marketplace.send_snapshot()
        self.assertTrue(reply["ok"])
        body = self.worker.requests[0]["body"]
        self.assertEqual(body["event"], "snapshot")
        self.assertEqual([p["id"] for p in body["products"]], [live.pk])

    def test_daily_cron_sends_the_snapshot_but_the_30_minute_sweep_does_not(self):
        self._create()
        self.worker.requests.clear()
        with patch.dict(os.environ, {"RUN_TASKS_SECRET": "drain"}):
            client = Client()
            url = reverse("store:run-tasks")
            client.get(url, HTTP_AUTHORIZATION="Bearer drain", HTTP_USER_AGENT="curl/8")
            self.assertEqual(self.worker.requests, [])
            response = client.get(url, HTTP_AUTHORIZATION="Bearer drain", HTTP_USER_AGENT="vercel-cron/1.0")
        self.assertEqual(self.worker.events(), ["snapshot"])
        self.assertTrue(response.json()["marketplace_snapshot"])

    def test_backfill_recent_command(self):
        older = self._create(sku="OLD1", slug="old-1")
        newer = self._create(sku="NEW1", slug="new-1")
        self.worker.requests.clear()
        self.worker.reply = {"ok": True, "results": [{"productId": newer.pk, "action": "queued"}]}
        call_command("marketplace_sync", "--backfill-recent", "1", stdout=open(os.devnull, "w"))
        self.assertEqual(self.worker.requests[0]["body"], {"event": "backfill", "product_ids": [newer.pk]})
        self.assertNotIn(older.pk, self.worker.requests[0]["body"]["product_ids"])


class MarketplaceDisabledTests(TestCase):
    def test_nothing_is_sent_without_configuration(self):
        category = Category.objects.create(title="Tops", slug="tops", is_active=True, is_featured=False)
        with patch("store.services.marketplace.request.urlopen") as urlopen:
            with self.captureOnCommitCallbacks(execute=True):
                _product(category)
            self.assertIsNone(marketplace.send_snapshot())
        urlopen.assert_not_called()


@override_settings(**SYNC)
class MarketplaceBotCommandTests(TestCase):
    def setUp(self):
        cache.clear()
        self.env = patch.dict(os.environ, {"TELEGRAM_OWNER_USER_ID": str(OWNER_ID)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.bot = FakeBot()

        def worker_reply(body):
            if body["event"] == "pairing.create":
                return {"ok": True, "code": "ABCD-EFGH", "minutes": 15}
            return {"ok": True, "stats": {"waiting": 3, "to_mark_sold": 1, "listed": 7}}

        self.worker = FakeWorker(worker_reply)
        for target, value in (
            ("store.services.admin_bot.admin_bot_api", self.bot),
            ("store.services.admin_bot._admin_bot_settings", lambda: ("token", None)),
            ("store.services.marketplace.request.urlopen", self.worker),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _message(self, text, user_id):
        admin_bot.handle_update({
            "message": {"chat": {"id": user_id, "type": "private"}, "from": {"id": user_id, "first_name": "Ab"}, "text": text}
        })

    def test_owner_gets_a_pairing_code_links_and_queue_counts(self):
        self._message("/marketplace", OWNER_ID)
        self.assertEqual(self.worker.requests[0]["body"]["event"], "pairing.create")
        self.assertEqual(self.worker.requests[0]["body"]["telegram_user_id"], OWNER_ID)
        sent = self.bot.sent(chat_id=OWNER_ID)[-1]
        self.assertIn("Your pairing code: <code>ABCD-EFGH</code>", sent["text"])
        self.assertIn("Waiting to post: 3", sent["text"])
        buttons = [b["url"] for row in sent["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(buttons, ["https://lister.example/download/zentanee-lister.apk", "https://lister.example/"])

    def test_strangers_get_no_code(self):
        self._message("/marketplace", 999)
        self.assertEqual(self.worker.requests, [])

    def test_unreachable_queue_is_reported(self):
        with patch("store.services.marketplace.request.urlopen", side_effect=OSError("down")):
            self._message("/marketplace", OWNER_ID)
        self.assertIn("Couldn't reach", self.bot.sent(chat_id=OWNER_ID)[-1]["text"])


@override_settings(**SYNC, SUPPLIER_MARKETPLACE_MAX_DAYS=14)
class SupplierStraightToMarketplaceTests(TestCase):
    """Supplier posts go to Marketplace with the supplier's own photos, no website step."""

    def setUp(self):
        from datetime import date

        from store.models import SupplierChannel, SupplierItem, SupplierPost, SupplierPostPhoto

        cache.clear()
        self.env = patch.dict(os.environ, {"TELEGRAM_OWNER_USER_ID": str(OWNER_ID)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.bot = FakeBot()
        self.worker = FakeWorker({"ok": True, "result": {"action": "queued"}})
        for target, value in (
            ("store.services.admin_bot.admin_bot_api", self.bot),
            ("store.services.admin_bot._admin_bot_settings", lambda: ("token", None)),
            ("store.services.marketplace.request.urlopen", self.worker),
            ("store.services.marketplace._cloudinary_cloud_name", lambda: "demo"),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.category = Category.objects.create(title="Tops", slug="tops", is_active=True, is_featured=False)
        channel = SupplierChannel.objects.create(
            username="test_wear", title="Test wear", sku_prefix="TST", scrape_since=date(2026, 10, 1)
        )
        post = SupplierPost.objects.create(
            channel=channel, message_id=3047, message_ids=[3047], posted_at=timezone.now(), caption="Tee 870",
            sent_at=timezone.now(),
        )
        for position, file_id in enumerate(["FILEIDzero_aaaaaaaaaaaaaaa", "FILEIDone_bbbbbbbbbbbbbbbb", ""]):
            SupplierPostPhoto.objects.create(
                post=post, position=position, source_url=f"https://cdn.example/{position}.jpg", telegram_file_id=file_id
            )
        self.item = SupplierItem.objects.create(
            post=post, position=0, title="Square-Neck Tee", color="Baby pink", sizes="S, M",
            supplier_price=Decimal("870"), price=Decimal("1700"), category=self.category,
            copy={"short_description": "A soft, double-lined tee.", "material": "Cotton"},
            photo_positions=[1, 0, 2],
        )
        self.SupplierItem = SupplierItem

    def test_queue_sends_supplier_photos_from_telegram_with_the_markup_price(self):
        marketplace.queue_supplier_item(self.item)
        body = self.worker.requests[0]["body"]
        self.assertEqual(body["event"], "product.live")
        sent = body["product"]
        self.assertEqual(sent["id"], marketplace.SUPPLIER_ID_OFFSET + self.item.pk)
        self.assertEqual(sent["source"], "supplier")
        self.assertEqual(sent["price"], 1700)
        self.assertEqual(sent["sku"], "TST-3047")
        self.assertEqual(sent["sizes"], ["S", "M"])
        self.assertEqual(sent["category"], "Tops")
        # In the item's photo order; the photo without a Telegram file id is left out.
        self.assertEqual(
            sent["images"],
            [
                "https://lister.example/photos/tg/FILEIDone_bbbbbbbbbbbbbbbb",
                "https://lister.example/photos/tg/FILEIDzero_aaaaaaaaaaaaaaa",
            ],
        )
        self.assertIn("Material: Cotton", sent["description"])
        self.item.refresh_from_db()
        self.assertTrue(self.item.on_marketplace)

    def test_refuses_without_a_price_or_twice(self):
        self.item.price = None
        with self.assertRaisesMessage(marketplace.SupplierListingError, "Set the price first"):
            marketplace.queue_supplier_item(self.item)
        self.assertEqual(self.worker.requests, [])
        self.item.price = Decimal("1700")
        marketplace.queue_supplier_item(self.item)
        with self.assertRaisesMessage(marketplace.SupplierListingError, "already on the Marketplace queue"):
            marketplace.queue_supplier_item(self.item)

    def test_unreachable_queue_leaves_the_item_untouched(self):
        with patch("store.services.marketplace.request.urlopen", side_effect=OSError("down")):
            with self.assertRaises(marketplace.SupplierListingError):
                marketplace.queue_supplier_item(self.item)
        self.item.refresh_from_db()
        self.assertIsNone(self.item.marketplace_at)

    def test_remove_sends_gone_for_the_supplier_id(self):
        marketplace.queue_supplier_item(self.item)
        marketplace.remove_supplier_item(self.item)
        self.assertEqual(
            self.worker.requests[-1]["body"],
            {"event": "product.gone", "product_id": marketplace.SUPPLIER_ID_OFFSET + self.item.pk},
        )
        self.item.refresh_from_db()
        self.assertFalse(self.item.on_marketplace)

    def test_publishing_it_on_the_site_later_does_not_list_it_twice(self):
        marketplace.queue_supplier_item(self.item)
        self.worker.requests.clear()
        with self.captureOnCommitCallbacks(execute=True):
            product = _product(self.category, sku="TST-3047", slug="square-neck-tee")
            self.item.product = product
            self.item.save(update_fields=["product"])
        self.assertEqual(self.worker.requests, [])
        self.assertNotIn(product.pk, [p.pk for p in marketplace.live_products_queryset()])

    def test_old_supplier_listings_retire_after_the_set_days(self):
        from datetime import timedelta

        marketplace.queue_supplier_item(self.item, now=timezone.now() - timedelta(days=13))
        self.assertEqual(marketplace.retire_old_supplier_listings(), 0)
        self.item.marketplace_at = timezone.now() - timedelta(days=15)
        self.item.save(update_fields=["marketplace_at"])
        self.assertEqual(marketplace.retire_old_supplier_listings(), 1)
        self.assertEqual(self.worker.requests[-1]["body"]["event"], "product.gone")

    def test_bot_card_button_queues_and_removes(self):
        markup = admin_bot.item_card_markup(self.item)
        buttons = {b.get("callback_data") for row in markup["inline_keyboard"] for b in row}
        self.assertIn(f"M:{self.item.pk}", buttons)

        admin_bot.handle_update({
            "callback_query": {"id": "cb", "data": f"M:{self.item.pk}", "from": {"id": OWNER_ID}, "message": {"chat": {"id": OWNER_ID}, "message_id": 1}}
        })
        self.item.refresh_from_db()
        self.assertTrue(self.item.on_marketplace)
        answers = [p["text"] for name, p, _ in self.bot.calls if name == "answerCallbackQuery"]
        self.assertIn("Queued for Facebook Marketplace", answers[-1])
        self.assertIn("On the Facebook Marketplace queue", admin_bot.item_card_text(self.item))
        buttons = {b.get("callback_data") for row in admin_bot.item_card_markup(self.item)["inline_keyboard"] for b in row}
        self.assertIn(f"MX:{self.item.pk}", buttons)

        admin_bot.handle_update({
            "callback_query": {"id": "cb", "data": f"MX:{self.item.pk}", "from": {"id": OWNER_ID}, "message": {"chat": {"id": OWNER_ID}, "message_id": 1}}
        })
        self.item.refresh_from_db()
        self.assertFalse(self.item.on_marketplace)


@override_settings(**SYNC, SUPPLIER_AUTO_MARKETPLACE=True)
class SupplierAutoQueueTests(TestCase):
    """New supplier posts go to the lister app on their own; old open ones via a backfill."""

    def setUp(self):
        from datetime import date

        from store.models import SupplierChannel

        cache.clear()
        self.env = patch.dict(os.environ, {"TELEGRAM_OWNER_USER_ID": str(OWNER_ID)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.bot = FakeBot()
        self.worker = FakeWorker({"ok": True, "result": {"action": "queued"}})
        for target, value in (
            ("store.services.admin_bot.admin_bot_api", self.bot),
            ("store.services.admin_bot._admin_bot_settings", lambda: ("token", None)),
            ("store.services.marketplace.request.urlopen", self.worker),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        Category.objects.create(title="Tops", slug="tops", is_active=True, is_featured=False)
        self.channel = SupplierChannel.objects.create(
            username="test_wear", title="Test wear", sku_prefix="TST", scrape_since=date(2026, 10, 1)
        )
        self.seq = 4000

    def _post(self, entries, layout_guess="single", *, sent_days_ago=1):
        from datetime import timedelta

        from store.models import SupplierPost, SupplierPostPhoto, TelegramBotMessage
        from store.tests_supplier_intake import _entry  # noqa: F401 (shape reference)

        self.seq += 1
        post = SupplierPost.objects.create(
            channel=self.channel, message_id=self.seq, message_ids=[self.seq],
            posted_at=timezone.now() - timedelta(days=sent_days_ago), caption="Tee 870",
            photo_urls=[f"https://cdn.example/{i}.jpg" for i in range(2)],
            status=SupplierPost.STATUS_SENT, sent_at=timezone.now() - timedelta(days=sent_days_ago),
            analysis={"is_product_post": True, "layout_guess": layout_guess, "items": entries},
        )
        for position in range(2):
            SupplierPostPhoto.objects.create(
                post=post, position=position, source_url=f"https://cdn.example/{position}.jpg",
                telegram_file_id=f"FILE{self.seq}x{position}_aaaaaaaaaaaaaaaa",
            )
        TelegramBotMessage.objects.create(chat_id=OWNER_ID, message_id=self.seq, kind=TelegramBotMessage.KIND_POST, post=post)
        return post

    def _entries(self, *colours, price="870"):
        from store.tests_supplier_intake import _entry

        return [_entry(colour, [i], price=price) for i, colour in enumerate(colours)]

    def test_queue_supplier_post_uses_the_layout_guess_and_queues_each_item(self):
        post = self._post(self._entries("Baby pink", "Brown"), layout_guess="colours")
        queued, problems = marketplace.queue_supplier_post(post)
        self.assertEqual((queued, problems), (2, []))
        post.refresh_from_db()
        self.assertEqual(post.status, "listed")
        self.assertEqual(post.layout, "colours")
        bodies = [r["body"] for r in self.worker.requests]
        self.assertEqual([b["event"] for b in bodies], ["product.live", "product.live"])
        self.assertEqual([b["product"]["color"] for b in bodies], ["Baby pink", "Brown"])
        # The existing summary message is edited, not a new message sent.
        edits = [p for name, p, _ in self.bot.calls if name == "editMessageText"]
        self.assertIn("Sent to the Marketplace lister app (2 items)", edits[-1]["text"])
        self.assertEqual(edits[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], f"LC:{post.pk}")
        self.assertEqual([p for name, p, _ in self.bot.calls if name == "sendMessage"], [])

    def test_items_without_a_price_stay_for_the_bot(self):
        post = self._post([dict(self._entries("Pink")[0], supplier_price=None)])
        queued, problems = marketplace.queue_supplier_post(post)
        self.assertEqual(queued, 0)
        self.assertIn("Set the price first", problems[0])

    def test_new_reviews_are_queued_automatically_only_when_enabled(self):
        from store.services import supplier_intake as intake

        post = self._post(self._entries("Pink"))
        intake._auto_queue_for_marketplace(post)
        self.assertEqual(len(self.worker.requests), 1)
        other = self._post(self._entries("Blue"))
        with override_settings(SUPPLIER_AUTO_MARKETPLACE=False):
            intake._auto_queue_for_marketplace(other)
        self.assertEqual(len(self.worker.requests), 1)

    def test_auto_queue_failures_never_break_the_intake(self):
        from store.services import supplier_intake as intake

        post = self._post(self._entries("Pink"))
        with patch("store.services.marketplace.queue_supplier_post", side_effect=RuntimeError("boom")):
            intake._auto_queue_for_marketplace(post)  # no exception

    def test_supplier_backfill_command_takes_only_open_posts_in_the_window(self):
        recent = self._post(self._entries("Pink"))
        too_old = self._post(self._entries("Grey"), sent_days_ago=12)
        handled = self._post(self._entries("Green"))
        handled.status = "skipped"
        handled.save(update_fields=["status"])
        out = open(os.devnull, "w")
        call_command("marketplace_sync", "--supplier-backfill", stdout=out)
        sent_titles = [r["body"]["product"]["color"] for r in self.worker.requests]
        self.assertEqual(sent_titles, ["Pink"])
        recent.refresh_from_db()
        too_old.refresh_from_db()
        self.assertEqual((recent.status, too_old.status), ("listed", "sent"))

    def test_item_cards_button_sends_the_cards_on_request(self):
        post = self._post(self._entries("Pink"))
        marketplace.queue_supplier_post(post)
        admin_bot.handle_update({
            "callback_query": {"id": "cb", "data": f"LC:{post.pk}", "from": {"id": OWNER_ID}, "message": {"chat": {"id": OWNER_ID}, "message_id": 1}}
        })
        cards = [p for name, p, _ in self.bot.calls if name == "sendMessage"]
        self.assertEqual(len(cards), 1)
        buttons = {b.get("callback_data") for row in cards[0]["reply_markup"]["inline_keyboard"] for b in row}
        self.assertIn(f"MX:{post.items.get().pk}", buttons)
