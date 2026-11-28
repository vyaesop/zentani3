"""Dayven digest endpoint (contract v1): auth gate, date handling, the
response shape and the metric definitions, plus the privacy rule that no
customer detail ever appears in the payload.
"""
import json
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from store.models import (
    BackgroundTask,
    Category,
    Order,
    OrderGroup,
    Product,
    ProductAIDraft,
    SupplierChannel,
    SupplierItem,
    SupplierPost,
    TelegramBotOrder,
    TelegramLink,
)

TOKEN = "digest-test-token"
DAY = "2026-11-28"
# USE_TZ is off: the database holds naive Addis local time.
MORNING = datetime(2026, 11, 28, 9, 30)
NOON = datetime(2026, 11, 28, 12, 0)
LATE = datetime(2026, 11, 28, 23, 45)
YESTERDAY = datetime(2026, 11, 27, 23, 30)
CUSTOMER_NAME = "Selam Testcustomer"
CUSTOMER_PHONE = "+251911000111"
CUSTOMER_ADDRESS = "Bole Road House 42"


def _stamp(model, pk, **fields):
    """Back-date auto_now/auto_now_add columns (update() skips them)."""
    model.objects.filter(pk=pk).update(**fields)


class DigestAuthTests(TestCase):
    url = "/internal/digest"

    @override_settings(DIGEST_TOKEN="")
    def test_unset_token_disables_the_endpoint(self):
        response = self.client.get(self.url, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "digest disabled"})

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_missing_header_is_rejected(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 401)

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_wrong_token_is_rejected_without_echoing_it(self):
        response = self.client.get(self.url, HTTP_AUTHORIZATION="Bearer not-the-token")
        self.assertEqual(response.status_code, 401)
        self.assertNotIn(TOKEN, response.content.decode())

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_non_bearer_scheme_is_rejected(self):
        response = self.client.get(self.url, HTTP_AUTHORIZATION=f"Basic {TOKEN}")
        self.assertEqual(response.status_code, 401)

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_malformed_dates_are_400(self):
        for bad in ("28-11-2026", "2026-13-01", "20261128", "2026-11-28T00:00", "yesterday"):
            with self.subTest(date=bad):
                response = self.client.get(self.url, {"date": bad}, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
                self.assertEqual(response.status_code, 400)

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_writes_are_not_allowed(self):
        response = self.client.post(self.url, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.status_code, 405)

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_route_matches_with_and_without_trailing_slash(self):
        self.assertEqual(reverse("store:digest").rstrip("/"), "/internal/digest")
        for path in ("/internal/digest", "/internal/digest/"):
            with self.subTest(path=path):
                response = self.client.get(path, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
                self.assertEqual(response.status_code, 200)

    @override_settings(DIGEST_TOKEN=TOKEN)
    def test_date_defaults_to_today_in_addis(self):
        # 22:30 UTC on the 27th is already 01:30 on the 28th in Addis.
        with patch("store.digest._addis_today", return_value=date(2026, 11, 28)):
            response = self.client.get(self.url, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.json()["date"], "2026-11-28")


@override_settings(DIGEST_TOKEN=TOKEN, SITE_URL="https://shop.example")
class DigestPayloadTests(TestCase):
    url = "/internal/digest"

    @classmethod
    def setUpTestData(cls):
        cls.category = Category.objects.create(
            title="Digest Tops", slug="digest-tops", is_active=True, is_featured=False
        )
        cls.hoodie = cls._product("Oversized hoodie (black)", "DIG-1", "1500.00", created=MORNING)
        cls.cap = cls._product("Washed cap", "DIG-2", "350.00", created=YESTERDAY)
        cls._product("Hidden draft tee", "DIG-3", "900.00", created=NOON, active=False)

        contact = {"full_name": CUSTOMER_NAME, "phone": CUSTOMER_PHONE, "address": CUSTOMER_ADDRESS}
        # Checkout 1 (today): two lines, confirmed.
        cls.confirmed = cls._group("ZT-261128-CONF", MORNING, total="3430.00", contact=contact)
        line_a = cls._line(cls.confirmed, cls.hoodie, 2, "3000.00", "Accepted", MORNING)
        cls._line(cls.confirmed, cls.cap, 1, "350.00", "Accepted", MORNING)
        # Checkout 2 (today, last minute): still pending.
        cls.pending = cls._group("ZT-261128-PEND", LATE, total="1580.00", contact=contact)
        cls._line(cls.pending, cls.hoodie, 1, "1500.00", "Pending", LATE)
        # Checkout 3 (today): cancelled - not a sale, no revenue.
        cancelled = cls._group("ZT-261128-CANC", NOON, total="430.00", contact=contact)
        cls._line(cancelled, cls.cap, 1, "350.00", "Cancelled", NOON)
        # Checkout 4 (yesterday, 23:30 Addis): outside the day, but still pending now.
        old = cls._group("ZT-261127-OLDP", YESTERDAY, total="430.00", contact=contact)
        cls._line(old, cls.cap, 1, "350.00", "Pending", YESTERDAY)

        # The Control Room records each status change as a customer_order_status task.
        status_task = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_CUSTOMER_ORDER_STATUS,
            payload={"order_id": line_a.pk, "status": "Accepted"},
            status=BackgroundTask.STATUS_DONE,
        )
        _stamp(BackgroundTask, status_task.pk, created_at=NOON, updated_at=NOON)

        # Telegram bot orders: one delivered today, one pending today.
        delivered_bot = TelegramBotOrder.objects.create(
            product=cls.hoodie, product_title=cls.hoodie.title, quantity=1,
            unit_price=Decimal("1500.00"), estimated_total=Decimal("1500.00"),
            customer_full_name=CUSTOMER_NAME, customer_phone=CUSTOMER_PHONE,
            customer_city="Addis Ababa", customer_address=CUSTOMER_ADDRESS,
            telegram_chat_id="5550001", status="Delivered",
        )
        _stamp(TelegramBotOrder, delivered_bot.pk, created_at=MORNING, updated_at=NOON)
        cls.pending_bot = TelegramBotOrder.objects.create(
            product=cls.cap, product_title=cls.cap.title, quantity=1,
            unit_price=Decimal("350.00"), estimated_total=Decimal("350.00"),
            customer_full_name=CUSTOMER_NAME, customer_phone=CUSTOMER_PHONE,
            customer_city="Addis Ababa", customer_address=CUSTOMER_ADDRESS,
            telegram_chat_id="5550002", status="Pending",
        )
        _stamp(TelegramBotOrder, cls.pending_bot.pk, created_at=NOON, updated_at=NOON)

        # Supplier intake ran this morning: one post waiting for a layout, one
        # item waiting for pictures.
        channel = SupplierChannel.objects.create(
            username="secret_supplier_shop", scrape_since=date(2026, 11, 1)
        )
        _stamp(SupplierChannel, channel.pk, last_scraped_at=datetime(2026, 11, 28, 7, 0))
        post = SupplierPost.objects.create(
            channel=channel, message_id=10, posted_at=MORNING,
            caption="Call 0911999999 at secret_supplier_shop", status=SupplierPost.STATUS_SENT,
        )
        _stamp(SupplierPost, post.pk, created_at=datetime(2026, 11, 28, 7, 0))
        listed = SupplierPost.objects.create(
            channel=channel, message_id=11, posted_at=MORNING, status=SupplierPost.STATUS_LISTED,
        )
        _stamp(SupplierPost, listed.pk, created_at=datetime(2026, 11, 28, 7, 0))
        cls.supplier_item = SupplierItem.objects.create(post=listed, position=1, title="Square-neck tee")

        # AI drafts: one ready to publish (inactive product), one already live.
        hidden = Product.objects.get(sku="DIG-3")
        staff = User.objects.create_user(username="digest-staff", password="x", is_staff=True)
        cls.draft = ProductAIDraft.objects.create(
            sku="AI-SRC-1", product=hidden, created_by=staff, pipeline_state=ProductAIDraft.PIPELINE_READY
        )
        ProductAIDraft.objects.create(
            sku="AI-SRC-2", product=cls.hoodie, created_by=staff, pipeline_state=ProductAIDraft.PIPELINE_READY
        )

        # One task failed for good today, one failed last week.
        failed = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_TELEGRAM_PRODUCT_POST, status=BackgroundTask.STATUS_FAILED,
            last_error=f"chat {CUSTOMER_PHONE} not found",
        )
        _stamp(BackgroundTask, failed.pk, created_at=MORNING, updated_at=NOON)
        stale = BackgroundTask.objects.create(
            task_type=BackgroundTask.TYPE_CUSTOMER_BROADCAST, status=BackgroundTask.STATUS_FAILED,
        )
        _stamp(BackgroundTask, stale.pk, created_at=datetime(2026, 11, 20, 9, 0), updated_at=datetime(2026, 11, 20, 9, 0))

        TelegramLink.objects.create(token="t1", chat_id="777")
        TelegramLink.objects.create(token="t2", chat_id="778")
        TelegramLink.objects.create(token="t3", chat_id="")

    @classmethod
    def _product(cls, title, sku, price, *, created, active=True):
        product = Product.objects.create(
            title=title, slug=sku.lower(), sku=sku, short_description=title,
            product_image="product/test.jpg", price=Decimal(price), category=cls.category,
            is_active=active, is_featured=False, is_sold_out=False,
        )
        _stamp(Product, product.pk, created_at=created)
        return product

    @staticmethod
    def _group(number, when, *, total, contact):
        group = OrderGroup.objects.create(number=number, total=Decimal(total), contact=contact)
        _stamp(OrderGroup, group.pk, created_at=when)
        group.refresh_from_db()
        return group

    @staticmethod
    def _line(group, product, quantity, line_total, status, when):
        line = Order.objects.create(
            group=group, product=product, quantity=quantity, status=status,
            price_at_purchase=product.price, line_total=Decimal(line_total),
            guest_contact={"full_name": CUSTOMER_NAME, "phone": CUSTOMER_PHONE},
        )
        _stamp(Order, line.pk, ordered_date=when)
        return line

    def _get(self, **params):
        return self.client.get(self.url, {"date": DAY, **params}, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")

    def _metrics(self, payload):
        return {metric["key"]: metric for metric in payload["metrics"]}

    def test_envelope_shape(self):
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        payload = response.json()
        self.assertEqual(payload["contract"], 1)
        self.assertEqual(payload["venture"], "zentanee")
        self.assertEqual(payload["date"], DAY)
        self.assertRegex(payload["generated_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertIn(payload["status"], ("ok", "warn", "down"))
        self.assertLessEqual(len(payload["headline"]), 60)
        self.assertLessEqual(len(payload["metrics"]), 8)
        self.assertLessEqual(len(payload["events"]), 20)
        self.assertLessEqual(len(payload["items"]), 50)
        for metric in payload["metrics"]:
            self.assertIsInstance(metric["value"], (int, float))
            self.assertTrue(metric["label"])
        for event in payload["events"]:
            self.assertLessEqual(len(event["text"]), 120)

    def test_metric_definitions(self):
        metrics = self._metrics(self._get().json())
        # Site checkouts CONF + PEND (CANC excluded, OLDP is yesterday) + 2 bot orders.
        self.assertEqual(metrics["orders"]["value"], 4)
        # Confirmed merchandise only: 3000 + 350 (CONF) + 1500 (delivered bot order).
        self.assertEqual(metrics["revenue"]["value"], 4850)
        self.assertEqual(metrics["revenue"]["unit"], "ETB")
        # PEND + OLDP + pending bot order, regardless of date.
        self.assertEqual(metrics["pending_confirmation"]["value"], 3)
        # Supplier post awaiting layout + item awaiting pictures + unpublished AI draft.
        self.assertEqual(metrics["pending_products"]["value"], 3)
        self.assertEqual(metrics["failed_tasks"]["value"], 2)
        self.assertEqual(metrics["failed_tasks_today"]["value"], 1)
        # The hoodie is live and created today; the hidden draft product is not live.
        self.assertEqual(metrics["products_published"]["value"], 1)
        self.assertEqual(metrics["bot_subscribers"]["value"], 2)

    def test_status_and_headline(self):
        payload = self._get().json()
        self.assertEqual(payload["status"], "warn")
        self.assertEqual(payload["headline"], "4 sales · 3 to confirm · 2 failed tasks")

    def test_day_is_bounded_in_addis_time(self):
        metrics = self._metrics(self._get(date="2026-11-27").json())
        self.assertEqual(metrics["orders"]["value"], 1)  # OLDP at 23:30 Addis on the 27th.
        self.assertEqual(metrics["revenue"]["value"], 0)  # Still pending.

    def test_events_are_newest_first_in_utc(self):
        events = self._get().json()["events"]
        times = [event["at"] for event in events]
        self.assertEqual(times, sorted(times, reverse=True))
        texts = [event["text"] for event in events]
        # 23:45 Addis = 20:45 UTC the same day.
        self.assertEqual(events[0], {"at": "2026-11-28T20:45:00Z", "text": "Order ZT-261128-PEND placed · 1,580 ETB"})
        self.assertIn("Order ZT-261128-CONF placed · 3,430 ETB", texts)
        self.assertIn("Order ZT-261128-CONF confirmed · 3,430 ETB", texts)
        self.assertIn(f"Telegram order TG-{self.pending_bot.pk} placed · 350 ETB", texts)
        self.assertTrue(any(text.startswith("Telegram order TG-") and " delivered · 1,500 ETB" in text for text in texts))
        self.assertIn("Product published: Oversized hoodie (black)", texts)
        self.assertIn("Supplier intake ran: 2 new posts", texts)
        self.assertIn("Telegram product post: 1 task failed", texts)
        self.assertNotIn("Product published: Hidden draft tee", texts)

    def test_items_list_open_work_by_opaque_id(self):
        items = {item["id"]: item for item in self._get().json()["items"]}
        self.assertEqual(items["ZT-261128-PEND"]["status"], "awaiting confirmation")
        self.assertEqual(items["ZT-261128-PEND"]["title"], "Oversized hoodie (black)")
        self.assertEqual(
            items["ZT-261128-PEND"]["url"], "https://shop.example/dashboard/orders/?q=ZT-261128-PEND"
        )
        self.assertIn("ZT-261127-OLDP", items)
        self.assertEqual(items[f"TG-{self.pending_bot.pk}"]["title"], "Washed cap")
        self.assertEqual(items[f"S-{self.supplier_item.pk}"]["status"], "waiting for pictures")
        self.assertEqual(items[f"AI-{self.draft.pk}"]["status"], "ready to publish")
        self.assertNotIn("ZT-261128-CONF", items)
        self.assertEqual(len(items), 6)

    def test_payload_carries_no_customer_or_supplier_details(self):
        body = self._get().content.decode()
        for secret in (CUSTOMER_NAME, CUSTOMER_PHONE, CUSTOMER_ADDRESS, "Bole", "secret_supplier_shop",
                       "0911999999", "5550001", "AI-SRC", TOKEN):
            self.assertNotIn(secret, body)

    def test_endpoint_is_read_only(self):
        with CaptureQueriesContext(connection) as queries:
            response = self._get()
        self.assertEqual(response.status_code, 200)
        writes = [
            query["sql"] for query in queries.captured_queries
            if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        self.assertEqual(writes, [])

    def test_failing_hard_marks_the_day_down(self):
        for _ in range(2):
            task = BackgroundTask.objects.create(
                task_type=BackgroundTask.TYPE_CUSTOMER_BROADCAST, status=BackgroundTask.STATUS_FAILED,
            )
            _stamp(BackgroundTask, task.pk, updated_at=LATE)
        payload = self._get().json()
        self.assertEqual(payload["status"], "down")
        self.assertEqual(self._metrics(payload)["failed_tasks_today"]["severity"], "bad")

    def test_quiet_day_is_ok(self):
        payload = self._get(date="2026-10-01").json()
        metrics = self._metrics(payload)
        self.assertEqual(metrics["orders"]["value"], 0)
        self.assertEqual(payload["events"], [])
        # Point-in-time counters still report the open work.
        self.assertEqual(metrics["pending_confirmation"]["value"], 3)
        self.assertEqual(payload["status"], "warn")

    def test_database_failure_reports_down(self):
        with patch("store.digest.build_digest", side_effect=DatabaseError("boom")),                 self.assertLogs("store.digest", level="ERROR"):
            response = self._get()
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "down")
        self.assertEqual(payload["metrics"], [])
        self.assertNotIn("boom", json.dumps(payload))


@override_settings(DIGEST_TOKEN=TOKEN)
class DigestEmptyStoreTests(TestCase):
    def test_empty_store_is_ok(self):
        response = self.client.get("/internal/digest", {"date": DAY}, HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["headline"], "0 sales")
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["events"], [])
