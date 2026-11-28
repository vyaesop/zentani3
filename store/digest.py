"""Read-only daily digest for Dayven, the owner's planner app (contract v1).

`GET /internal/digest?date=YYYY-MM-DD` with `Authorization: Bearer
<DIGEST_TOKEN>` answers "how did the store do on this Addis day, and is it
healthy right now?". Dayven calls it about once an hour and keeps the last
answer of each day. The endpoint only reads: no writes, no enqueues, no
outbound sends.

Privacy: aggregates, order numbers and product titles only. Customer names,
phones, addresses, supplier channel names, captions and task error text never
leave this module.

Definitions (all day-bounded counts use the Addis day 00:00-24:00, UTC+3):
- orders: checkouts placed that day and not cancelled. A site checkout is one
  OrderGroup (legacy lines without a group count one each); each Telegram bot
  order counts once.
- revenue: merchandise value (ETB, delivery fees excluded) of the orders placed
  that day that staff have confirmed by phone, i.e. lines/bot orders now in
  Accepted, Packed, On The Way or Delivered. Pending and Cancelled are left out.
- pending_confirmation (now): site checkouts with a Pending line plus Pending
  Telegram bot orders, any date.
- pending_products (now): supplier items waiting for pictures, supplier posts
  waiting for a layout choice in the admin bot, and AI drafts not yet published.
- failed_tasks (now): BackgroundTask rows in the failed state (they stay failed
  until retried from the Control Room).
- failed_tasks_today: tasks that gave up on that day (failed, updated that day).
- products_published: products created that day that are live now.
- bot_subscribers (now): distinct Telegram chats linked to the customer bot.
"""
import hmac
import logging
import re
from collections import OrderedDict
from datetime import date as date_cls
from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal

from django.conf import settings
from django.db import DatabaseError, connection
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.utils.http import urlencode

logger = logging.getLogger(__name__)

CONTRACT_VERSION = 1
VENTURE = "zentanee"

# Africa/Addis_Ababa is UTC+3 all year (no DST); a fixed offset needs no tzdata.
ADDIS_TZ = dt_timezone(timedelta(hours=3), "Africa/Addis_Ababa")

MAX_METRICS = 8
MAX_EVENTS = 20
MAX_ITEMS = 50
MAX_EVENT_TEXT = 120
MAX_HEADLINE = 60

# Lines/bot orders past the confirmation call. Revenue counts only these.
CONFIRMED_STATUSES = ("Accepted", "Packed", "On The Way", "Delivered")
# Status changes worth an event, from the customer_order_status task rows the
# Control Room writes on every change (Order lines carry no status timestamp).
STATUS_EVENT_WORDS = {"Accepted": "confirmed", "Delivered": "delivered"}
# This many tasks giving up within one day means something is broken, not noisy.
FAILED_TASKS_DOWN_THRESHOLD = 3

DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ── Time helpers ───────────────────────────────────────────────────────────

def _addis_today():
    return datetime.now(dt_timezone.utc).astimezone(ADDIS_TZ).date()


def _day_bounds(day):
    """[start, end) of the Addis day in the form the ORM compares against.

    With USE_TZ off (this project) Django stores naive Addis local time, so the
    bounds are naive local midnights; with USE_TZ on they are aware datetimes.
    """
    start = datetime.combine(day, time.min)
    if settings.USE_TZ:
        start = start.replace(tzinfo=ADDIS_TZ)
    return start, start + timedelta(days=1)


def _iso_utc(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=ADDIS_TZ)
    return value.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── Formatting helpers ─────────────────────────────────────────────────────

def _number(value):
    value = Decimal(value or 0)
    if value == value.to_integral_value():
        return int(value)
    return float(round(value, 2))


def _etb(value):
    return f"{Decimal(value or 0):,.0f} ETB"


def _plural(count, word, plural=None):
    return f"{count} {word if count == 1 else (plural or word + 's')}"


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _dashboard_url(name, query=None, **kwargs):
    base = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
    if not base:
        return None
    url = base + reverse(name, kwargs=kwargs or None)
    if query:
        url += "?" + urlencode(query)
    return url


def _line_value(line):
    if line.line_total is not None:
        return line.line_total
    if line.price_at_purchase is not None:
        return line.price_at_purchase * line.quantity
    return Decimal("0")


# ── Digest builder ─────────────────────────────────────────────────────────

def _site_order_keys(lines):
    """One key per checkout: the group id, or the line id for legacy lines."""
    return {("g", line.group_id) if line.group_id else ("l", line.pk) for line in lines}


def build_digest(day):
    from store.models import (
        BackgroundTask,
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

    start, end = _day_bounds(day)

    def day_filter(field):
        return {f"{field}__gte": start, f"{field}__lt": end}

    # Orders and revenue placed on `day`.
    day_lines = list(
        Order.objects.filter(**day_filter("ordered_date")).only(
            "id", "group_id", "status", "line_total", "price_at_purchase", "quantity", "ordered_date"
        )
    )
    live_lines = [line for line in day_lines if line.status != "Cancelled"]
    day_bot_orders = list(
        TelegramBotOrder.objects.filter(**day_filter("created_at")).only("id", "status", "estimated_total")
    )
    site_orders = len(_site_order_keys(live_lines))
    bot_orders = sum(1 for order in day_bot_orders if order.status != "Cancelled")
    revenue = sum(
        (_line_value(line) for line in live_lines if line.status in CONFIRMED_STATUSES), Decimal("0")
    ) + sum(
        (order.estimated_total or Decimal("0") for order in day_bot_orders if order.status in CONFIRMED_STATUSES),
        Decimal("0"),
    )

    # Open work right now.
    pending_lines = list(
        Order.objects.filter(status="Pending")
        .select_related("group", "product")
        .order_by("ordered_date", "id")
    )
    pending_bot_orders = list(TelegramBotOrder.objects.filter(status="Pending").order_by("created_at", "id"))
    pending_confirmation = len(_site_order_keys(pending_lines)) + len(pending_bot_orders)

    pending_supplier_items = list(
        SupplierItem.objects.filter(status=SupplierItem.STATUS_PENDING).order_by("created_at", "id")
    )
    pending_supplier_posts = list(
        SupplierPost.objects.filter(status=SupplierPost.STATUS_SENT)
        .only("id", "sent_at", "created_at")
        .order_by("created_at", "id")
    )
    pending_drafts = list(
        ProductAIDraft.objects.filter(
            pipeline_state__in=ProductAIDraft.ACTIVE_QUEUE_STATES
            + (ProductAIDraft.PIPELINE_READY, ProductAIDraft.PIPELINE_MANUAL_REVIEW)
        )
        .exclude(product__is_active=True)
        .select_related("product")
        .order_by("created_at", "id")
    )
    pending_products = len(pending_supplier_items) + len(pending_supplier_posts) + len(pending_drafts)

    failed_tasks = BackgroundTask.objects.filter(status=BackgroundTask.STATUS_FAILED).count()
    failed_today = list(
        BackgroundTask.objects.filter(status=BackgroundTask.STATUS_FAILED, **day_filter("updated_at")).only(
            "id", "task_type", "updated_at"
        )
    )

    published_today = list(
        Product.objects.filter(is_active=True, **day_filter("created_at")).only("id", "title", "created_at")
    )
    bot_subscribers = (
        TelegramLink.objects.exclude(chat_id="").values("chat_id").distinct().count()
    )

    orders_total = site_orders + bot_orders

    # Status: down = broken now, warn = look today.
    if len(failed_today) >= FAILED_TASKS_DOWN_THRESHOLD:
        status = "down"
    elif pending_confirmation or failed_tasks:
        status = "warn"
    else:
        status = "ok"

    metrics = [
        {"key": "orders", "label": "Sales", "value": orders_total},
        {"key": "revenue", "label": "Revenue", "value": _number(revenue), "unit": "ETB"},
        {
            "key": "pending_confirmation",
            "label": "Awaiting confirmation",
            "value": pending_confirmation,
            "severity": "warn" if pending_confirmation else "ok",
        },
        {
            "key": "pending_products",
            "label": "Products pending",
            "value": pending_products,
            "severity": "warn" if pending_products else "ok",
        },
        {
            "key": "failed_tasks",
            "label": "Failed tasks",
            "value": failed_tasks,
            "severity": "bad" if failed_tasks else "ok",
        },
        {
            "key": "failed_tasks_today",
            "label": "Tasks failed today",
            "value": len(failed_today),
            "severity": "bad" if len(failed_today) >= FAILED_TASKS_DOWN_THRESHOLD else ("warn" if failed_today else "ok"),
        },
        {"key": "products_published", "label": "New products", "value": len(published_today)},
        {"key": "bot_subscribers", "label": "Bot subscribers", "value": bot_subscribers},
    ][:MAX_METRICS]

    headline_parts = [_plural(orders_total, "sale")]
    if pending_confirmation:
        headline_parts.append(f"{pending_confirmation} to confirm")
    if failed_tasks:
        headline_parts.append(_plural(failed_tasks, "failed task"))
    if pending_products:
        headline_parts.append(_plural(pending_products, "product") + " pending")
    headline = " · ".join(headline_parts[:3])
    if len(headline) > MAX_HEADLINE:
        headline = " · ".join(headline_parts[:2])
    headline = _clip(headline, MAX_HEADLINE)

    # ── Events on `day` ────────────────────────────────────────────────────
    events = []

    def add_event(at, text):
        if at is not None:
            events.append((at, _clip(text, MAX_EVENT_TEXT)))

    for group in OrderGroup.objects.filter(**day_filter("created_at")).prefetch_related("lines"):
        total = group.total or sum((_line_value(line) for line in group.lines.all()), Decimal("0"))
        add_event(group.created_at, f"Order {group.number} placed · {_etb(total)}")
    for line in day_lines:
        if not line.group_id:
            add_event(line.ordered_date, f"Order line #{line.pk} placed · {_etb(_line_value(line))}")
    for order in TelegramBotOrder.objects.filter(**day_filter("created_at")).only("id", "created_at", "estimated_total"):
        add_event(order.created_at, f"Telegram order TG-{order.pk} placed · {_etb(order.estimated_total)}")

    # Site status changes: newest change per (checkout, status).
    status_changes = OrderedDict()
    for task in (
        BackgroundTask.objects.filter(
            task_type=BackgroundTask.TYPE_CUSTOMER_ORDER_STATUS, **day_filter("created_at")
        )
        .only("payload", "created_at")
        .order_by("created_at", "id")
    ):
        payload = task.payload or {}
        if payload.get("status") in STATUS_EVENT_WORDS and payload.get("order_id"):
            status_changes[(payload["order_id"], payload["status"])] = task.created_at
    if status_changes:
        lines_by_id = {
            line.pk: line
            for line in Order.objects.filter(pk__in={order_id for order_id, _ in status_changes}).select_related("group")
        }
        seen = {}
        for (order_id, new_status), at in status_changes.items():
            line = lines_by_id.get(order_id)
            if line is None:
                continue
            key = (("g", line.group_id) if line.group_id else ("l", line.pk), new_status)
            if key not in seen or at > seen[key][0]:
                seen[key] = (at, line)
        for (_, new_status), (at, line) in seen.items():
            if line.group_id:
                label, value = f"Order {line.group.number}", line.group.total or _line_value(line)
            else:
                label, value = f"Order line #{line.pk}", _line_value(line)
            add_event(at, f"{label} {STATUS_EVENT_WORDS[new_status]} · {_etb(value)}")

    # Telegram bot orders keep only their latest status and its updated_at.
    for order in TelegramBotOrder.objects.filter(
        status__in=tuple(STATUS_EVENT_WORDS), **day_filter("updated_at")
    ).only("id", "status", "updated_at", "estimated_total"):
        add_event(
            order.updated_at,
            f"Telegram order TG-{order.pk} {STATUS_EVENT_WORDS[order.status]} · {_etb(order.estimated_total)}",
        )

    for product in published_today:
        add_event(product.created_at, f"Product published: {product.title}")

    intake_runs = list(
        SupplierChannel.objects.filter(**day_filter("last_scraped_at")).values_list("last_scraped_at", flat=True)
    )
    if intake_runs:
        new_posts = SupplierPost.objects.filter(**day_filter("created_at")).count()
        add_event(max(intake_runs), f"Supplier intake ran: {_plural(new_posts, 'new post')}")

    task_labels = dict(BackgroundTask.TASK_TYPE_CHOICES)
    failed_by_type = {}
    for task in failed_today:
        count, latest = failed_by_type.get(task.task_type, (0, task.updated_at))
        failed_by_type[task.task_type] = (count + 1, max(latest, task.updated_at))
    for task_type, (count, latest) in failed_by_type.items():
        label = task_labels.get(task_type, task_type)
        add_event(latest, f"{label}: {_plural(count, 'task')} failed")

    events.sort(key=lambda event: event[0], reverse=True)
    events = [{"at": _iso_utc(at), "text": text} for at, text in events[:MAX_EVENTS]]

    # ── Open work ──────────────────────────────────────────────────────────
    items = []
    pending_groups = OrderedDict()
    for line in pending_lines:
        key = ("g", line.group_id) if line.group_id else ("l", line.pk)
        pending_groups.setdefault(key, []).append(line)
    for (kind, _), lines in pending_groups.items():
        first = lines[0]
        titles = ", ".join(
            f"{line.product.title} ×{line.quantity}" if line.quantity > 1 else line.product.title for line in lines
        )
        if kind == "g":
            order_id, query = first.group.number, {"q": first.group.number}
        else:
            order_id, query = f"L-{first.pk}", {"status": "Pending"}
        items.append({
            "id": order_id,
            "title": _clip(titles, MAX_EVENT_TEXT),
            "status": "awaiting confirmation",
            "url": _dashboard_url("store:dashboard-orders", query),
        })
    for order in pending_bot_orders:
        items.append({
            "id": f"TG-{order.pk}",
            "title": _clip(order.product_title, MAX_EVENT_TEXT),
            "status": "awaiting confirmation",
            "url": _dashboard_url("store:dashboard-telegram-orders", {"status": "Pending"}),
        })
    for item in pending_supplier_items:
        items.append({
            "id": f"S-{item.pk}",
            "title": _clip(item.title, MAX_EVENT_TEXT),
            "status": "waiting for pictures",
        })
    for post in pending_supplier_posts:
        items.append({
            "id": f"SP-{post.pk}",
            "title": "Supplier post",
            "status": "waiting for a layout",
        })
    for draft in pending_drafts:
        if draft.pipeline_state == ProductAIDraft.PIPELINE_MANUAL_REVIEW:
            draft_status = "manual review"
        elif draft.pipeline_state == ProductAIDraft.PIPELINE_READY:
            draft_status = "ready to publish"
        else:
            draft_status = "in AI queue"
        items.append({
            "id": f"AI-{draft.pk}",
            "title": _clip(draft.product.title if draft.product_id else f"AI draft #{draft.pk}", MAX_EVENT_TEXT),
            "status": draft_status,
            "url": (
                _dashboard_url("store:dashboard-product-edit", product_id=draft.product_id)
                if draft.product_id else _dashboard_url("store:dashboard-ai-queue")
            ),
        })
    items = [{key: value for key, value in item.items() if value is not None} for item in items[:MAX_ITEMS]]

    return {
        "status": status,
        "headline": headline,
        "metrics": metrics,
        "events": events,
        "items": items,
    }


# ── Endpoint ───────────────────────────────────────────────────────────────

def _envelope(day, body):
    return {
        "contract": CONTRACT_VERSION,
        "venture": VENTURE,
        "date": day.isoformat(),
        "generated_at": datetime.now(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **body,
    }


def _bearer_token(request):
    authorization = request.headers.get("Authorization", "").strip()
    if authorization[:7].lower() != "bearer ":
        return ""
    return authorization[7:].strip()


def digest_endpoint(request):
    """Dayven digest (contract v1). Off (503) until DIGEST_TOKEN is set."""
    if request.method not in ("GET", "HEAD"):
        return HttpResponse(status=405)

    expected = (getattr(settings, "DIGEST_TOKEN", "") or "").strip()
    if not expected:
        return JsonResponse({"error": "digest disabled"}, status=503)
    provided = _bearer_token(request)
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        return JsonResponse({"error": "unauthorized"}, status=401)

    raw_date = (request.GET.get("date") or "").strip()
    if raw_date:
        try:
            if not DATE_PATTERN.match(raw_date):
                raise ValueError(raw_date)
            day = date_cls.fromisoformat(raw_date)
        except ValueError:
            return JsonResponse({"error": "date must be YYYY-MM-DD"}, status=400)
    else:
        day = _addis_today()

    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        body = build_digest(day)
    except DatabaseError:
        logger.exception("Digest could not read the database.")
        body = {
            "status": "down",
            "headline": "Database unreachable",
            "metrics": [],
            "events": [],
            "items": [],
        }
    return JsonResponse(_envelope(day, body), json_dumps_params={"ensure_ascii": False})
