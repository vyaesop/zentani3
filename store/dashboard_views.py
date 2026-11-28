from datetime import timedelta
from decimal import Decimal
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .ai_enrichment import (
    draft_to_product_initial,
    gemini_is_configured,
)
from .dashboard_forms import (
    ColorVariantForm,
    DashboardProductForm,
    ProductAIDraftForm,
    ProductImageFormSet,
    decorate_dashboard_formset,
)
from .models import (
    STATUS_CHOICES,
    AffiliateCommission,
    BackgroundTask,
    Brand,
    Category,
    Order,
    Product,
    ProductAIDraft,
    ProductColorGroup,
    ProductEvent,
    ProductImages,
    ProductReview,
    ProductSizeStock,
    RestockRequest,
    SearchLog,
    TelegramBotOrder,
    TelegramLink,
)
from .services import color_variants, marketplace
from .services.checkout import cancel_order_line
from .services.enrichment import mark_draft_manual_review
from .services.inventory import default_stock_per_size, parse_size_list, set_product_sizes
from .tasks import enqueue, execute as execute_task, has_active_task, retry_task
from .telegram_notify import (
    notify_customer_delivery_status,
    suspend_telegram_autopublish,
)


STATUS_VALUES = {value for value, _ in STATUS_CHOICES}
AI_DRAFT_SESSION_KEY = "dashboard_product_ai_draft_id"
AI_QUEUE_LIMIT = 20
LOW_STOCK_THRESHOLD = 3


def _apply_order_status(order, new_status):
    """Move one line to `new_status` with the side effects that status implies.

    Cancelled returns units to inventory; Delivered issues the review invite.
    Returns True when the status actually changed.
    """
    if order.status == new_status:
        return False
    if new_status == "Cancelled":
        cancel_order_line(order)
    else:
        order.status = new_status
        order.save(update_fields=["status"])
    enqueue(
        BackgroundTask.TYPE_CUSTOMER_ORDER_STATUS,
        {"order_id": order.id, "status": new_status},
    )
    if new_status == "Delivered":
        enqueue(BackgroundTask.TYPE_CUSTOMER_REVIEW_INVITE, {"order_id": order.id})
    return True


def _funnel_stats(now, days):
    since = now - timedelta(days=days)
    counts = dict(
        ProductEvent.objects.filter(created_at__gte=since)
        .values_list("event_type")
        .annotate(n=Count("id"))
        .values_list("event_type", "n")
    )
    views = counts.get(ProductEvent.EVENT_VIEW, 0)
    adds = counts.get(ProductEvent.EVENT_ADD_TO_CART, 0)
    purchases = counts.get(ProductEvent.EVENT_PURCHASE, 0)

    def _rate(part, whole):
        return round(part * 100 / whole, 1) if whole else 0.0

    return {
        "days": days,
        "views": views,
        "adds": adds,
        "purchases": purchases,
        "add_rate": _rate(adds, views),
        "purchase_rate": _rate(purchases, views),
    }


def staff_required(view_func):
    @wraps(view_func)
    @login_required(login_url="store:login")
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_staff:
            messages.error(request, "Staff access is required to open the Zentanee control room.")
            return redirect("store:home")
        return view_func(request, *args, **kwargs)

    return _wrapped


def _dashboard_context(request, *, section, title, intro, **extra):
    context = {
        "dashboard_section": section,
        "dashboard_page_title": title,
        "dashboard_page_intro": intro,
        "dashboard_today": timezone.now(),
        "status_choices": STATUS_CHOICES,
        "legacy_admin_url": reverse("admin:index"),
        "storefront_url": reverse("store:home"),
    }
    context.update(extra)
    return context


def _query_string_without(request, *keys):
    params = request.GET.copy()
    for key in keys:
        params.pop(key, None)
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else ""


def _absolute_affiliate_pattern(product):
    next_path = f"/product/{product.slug}/"
    relative = f"/ref/{{affiliate_code}}/?next={next_path}"
    site_url = getattr(settings, "SITE_URL", "").rstrip("/")
    if site_url:
        return {
            "relative": relative,
            "absolute": f"{site_url}{relative}",
        }
    return {"relative": relative, "absolute": ""}




def _save_bulk_gallery_images(product, uploaded_files):
    """Attach any number of gallery images selected in a single multi-file picker.

    Lets staff pick several photos at once instead of clicking "Add image" for
    each one. Non-image uploads are skipped so a stray file can't break the save.
    """
    created = 0
    for uploaded in uploaded_files or []:
        if not uploaded:
            continue
        content_type = getattr(uploaded, "content_type", "") or ""
        if content_type and not content_type.startswith("image/"):
            continue
        ProductImages.objects.create(product=product, image=uploaded)
        created += 1
    return created


def _size_preset_options(limit=12):
    """Size sets the merchandiser has used before, newest first - offered as
    datalist suggestions on the AI intake so common sets are one tap."""
    from store.constants import size_sort_key

    presets = []
    seen = set()

    def _add(value):
        cleaned = (value or "").strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            presets.append(cleaned)

    for value in (
        ProductAIDraft.objects.exclude(sizes="")
        .order_by("-updated_at")
        .values_list("sizes", flat=True)[:60]
    ):
        _add(value)

    grouped = {}
    for product_id, size in ProductSizeStock.objects.values_list("product_id", "size"):
        if size and size.strip():
            grouped.setdefault(product_id, []).append(size)
    for sizes in grouped.values():
        _add(", ".join(sorted(sizes, key=size_sort_key)))

    return presets[:limit]


def _store_draft_gallery_uploads(draft, uploaded_files):
    """Keep intake gallery photos on the draft; they are copied to the product
    when the draft is turned into one. Non-image uploads are skipped."""
    created = 0
    for index, uploaded in enumerate(uploaded_files or [], start=1):
        if not uploaded:
            continue
        content_type = getattr(uploaded, "content_type", "") or ""
        if content_type and not content_type.startswith("image/"):
            continue
        draft.gallery_uploads.create(image=uploaded, sort_order=index)
        created += 1
    return created


def _ai_draft_redirect_url(product, draft):
    if product:
        base_url = reverse("store:dashboard-product-edit", args=[product.id])
    else:
        base_url = reverse("store:dashboard-product-create")
    return f"{base_url}?ai_draft={draft.id}"


def _get_ai_draft_for_request(request, product=None):
    draft_id = request.GET.get("ai_draft")
    queryset = ProductAIDraft.objects.filter(created_by=request.user)

    if draft_id:
        return queryset.filter(pk=draft_id).first()

    if product is not None:
        return queryset.filter(product=product).first()

    session_draft_id = request.session.get(AI_DRAFT_SESSION_KEY)
    if session_draft_id:
        return queryset.filter(pk=session_draft_id).first()

    return None


def _build_dashboard_product_form(product, ai_draft):
    initial = {}
    if ai_draft:
        categories = list(Category.objects.filter(is_active=True).order_by("title"))
        brands = list(Brand.objects.filter(is_active=True).order_by("title"))
        initial = draft_to_product_initial(ai_draft, categories=categories, brands=brands)
    return DashboardProductForm(instance=product, initial=initial)


def _build_ai_draft_form(product=None, ai_draft=None):
    initial = {}
    if ai_draft:
        initial = {
            "sku": ai_draft.sku,
            "vendor_hint": ai_draft.vendor_hint,
            "price": ai_draft.price,
        }
    elif product:
        initial = {
            "sku": product.sku,
            "price": product.price,
        }
    return ProductAIDraftForm(initial=initial)


def _active_ai_queue_queryset(user):
    return ProductAIDraft.objects.filter(
        created_by=user,
        pipeline_state__in=(
            ProductAIDraft.PIPELINE_QUEUED,
            ProductAIDraft.PIPELINE_ANALYZING,
        ),
    )


def _queueable_drafts_queryset(user):
    return ProductAIDraft.objects.filter(created_by=user).select_related("product").order_by(
        "-updated_at",
        "-created_at",
    )


def _queue_draft_json(draft):
    automation = (draft.response_payload or {}).get("automation") or {}
    return {
        "id": draft.id,
        "sku": draft.sku,
        "vendor_hint": draft.vendor_hint,
        "price": str(draft.price) if draft.price is not None else "",
        "status": draft.status,
        "pipeline_state": draft.pipeline_state,
        "queue_label": draft.queue_label,
        "title": draft.extracted_fields.get("title") or draft.sku,
        "error_message": draft.error_message,
        "attempt_count": draft.attempt_count,
        "edit_url": _ai_draft_redirect_url(draft.product, draft),
        "product_id": draft.product_id,
        "product_is_active": bool(draft.product_id and draft.product.is_active),
        "publish_url": (
            reverse("store:dashboard-ai-draft-publish", args=[draft.id]) if draft.product_id else ""
        ),
        "automation_notes": automation.get("notes") or [],
    }


def _draft_state_response(draft):
    is_manual_review = draft.pipeline_state == ProductAIDraft.PIPELINE_MANUAL_REVIEW
    payload = {
        "ok": not is_manual_review,
        "pipeline_state": draft.pipeline_state,
        "queue_label": draft.queue_label,
        "draft": _queue_draft_json(draft),
    }
    if is_manual_review and draft.error_message:
        payload["error"] = draft.error_message
    return JsonResponse(payload)


def _queue_draft_for_enrichment(draft):
    """Move a draft into the queued state and enqueue its background task."""
    draft.status = ProductAIDraft.STATUS_PENDING
    draft.pipeline_state = ProductAIDraft.PIPELINE_QUEUED
    draft.queued_at = timezone.now()
    draft.error_message = ""
    draft.last_error_stage = ""
    draft.save(
        update_fields=[
            "status",
            "pipeline_state",
            "queued_at",
            "error_message",
            "last_error_stage",
            "updated_at",
        ]
    )
    enqueue(BackgroundTask.TYPE_AI_ENRICH_DRAFT, {"draft_id": draft.id})
    draft.refresh_from_db()
    return draft


@staff_required
def dashboard_home(request):
    now = timezone.now()
    last_seven_days = now - timedelta(days=7)

    product_stats = Product.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(is_active=True)),
        featured=Count("id", filter=Q(is_featured=True)),
        sold_out=Count("id", filter=Q(is_sold_out=True)),
    )
    order_stats = Order.objects.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status="Pending")),
        delivered=Count("id", filter=Q(status="Delivered")),
        weekly=Count("id", filter=Q(ordered_date__gte=last_seven_days)),
        revenue=Coalesce(Sum("line_total"), Decimal("0.00")),
    )
    telegram_stats = TelegramBotOrder.objects.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status="Pending")),
        active=Count("id", filter=~Q(status__in=["Delivered", "Cancelled"])),
    )
    affiliate_stats = AffiliateCommission.objects.aggregate(
        pending=Coalesce(Sum("amount", filter=Q(status="Pending")), Decimal("0.00")),
        paid=Coalesce(Sum("amount", filter=Q(status="Paid")), Decimal("0.00")),
    )

    top_products = (
        Product.objects.filter(is_active=True)
        .annotate(order_volume=Count("order"))
        .filter(order_volume__gt=0)
        .select_related("category", "brand")
        .order_by("-order_volume", "-updated_at")[:5]
    )
    low_stock_products = (
        Product.objects.filter(is_active=True)
        .select_related("category", "brand")
        .filter(Q(stock_quantity__lte=LOW_STOCK_THRESHOLD) | Q(is_sold_out=True))
        .order_by("is_sold_out", "stock_quantity", "title")[:6]
    )
    recent_orders = (
        Order.objects.select_related("user", "product")
        .order_by("-ordered_date")[:7]
    )
    recent_telegram_orders = (
        TelegramBotOrder.objects.select_related("product")
        .order_by("-created_at")[:7]
    )
    latest_reviews = (
        ProductReview.objects.select_related("product", "user")
        .order_by("-created_at")[:4]
    )
    latest_restock_requests = (
        RestockRequest.objects.select_related("product", "user")
        .order_by("-created_at")[:4]
    )
    funnel_7d = _funnel_stats(now, 7)
    funnel_30d = _funnel_stats(now, 30)
    zero_result_searches = list(
        SearchLog.objects.filter(result_count=0, created_at__gte=now - timedelta(days=30))
        .values("normalized_term")
        .annotate(n=Count("id"), term=Max("term"))
        .order_by("-n", "term")[:8]
    )

    context = _dashboard_context(
        request,
        section="overview",
        title="Control Room",
        intro="A faster operational view for orders, merchandising, inventory, and Telegram commerce.",
        product_stats=product_stats,
        order_stats=order_stats,
        telegram_stats=telegram_stats,
        affiliate_stats=affiliate_stats,
        top_products=top_products,
        low_stock_products=low_stock_products,
        recent_orders=recent_orders,
        recent_telegram_orders=recent_telegram_orders,
        latest_reviews=latest_reviews,
        latest_restock_requests=latest_restock_requests,
        funnel_rows=[funnel_7d, funnel_30d],
        zero_result_searches=zero_result_searches,
    )
    return render(request, "dashboard/overview.html", context)


@staff_required
def dashboard_orders(request):
    if request.method == "POST":
        action = (request.POST.get("action") or "single").strip()
        next_url = request.POST.get("next") or reverse("store:dashboard-orders")

        if action == "bulk":
            order_ids = request.POST.getlist("order_ids")
            new_status = (request.POST.get("bulk_status") or "").strip()
            if not order_ids:
                messages.warning(request, "No orders selected.")
                return redirect(next_url)
            if new_status not in STATUS_VALUES:
                messages.error(request, "Invalid status selected for bulk update.")
                return redirect(next_url)
            updated = 0
            for order in Order.objects.filter(pk__in=order_ids).exclude(status=new_status).select_related("product"):
                if _apply_order_status(order, new_status):
                    updated += 1
            messages.success(request, f"{updated} order{'s' if updated != 1 else ''} moved to {new_status}.")
            return redirect(next_url)

        # Single order update (status + optional staff notes).
        order = get_object_or_404(Order.objects.select_related("product", "group"), pk=request.POST.get("order_id"))
        new_status = (request.POST.get("status") or "").strip()
        staff_notes = (request.POST.get("staff_notes") or "").strip()

        if new_status not in STATUS_VALUES:
            messages.error(request, "That order status is not valid.")
            return redirect(next_url)

        notes_changed = staff_notes != order.staff_notes
        if notes_changed:
            order.staff_notes = staff_notes
            order.save(update_fields=["staff_notes"])
        status_changed = _apply_order_status(order, new_status)
        if status_changed or notes_changed:
            messages.success(request, f"Order {order.order_number} updated.")
        else:
            messages.info(request, f"Order {order.order_number} - no changes detected.")
        return redirect(next_url)

    query = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip()


    orders = Order.objects.select_related("user", "product", "product__category", "group").order_by("-ordered_date")
    if status in STATUS_VALUES:
        orders = orders.filter(status=status)
    if query:
        query_filter = (
            Q(product__title__icontains=query)
            | Q(product__sku__icontains=query)
            | Q(group__number__icontains=query)
            | Q(group__contact__full_name__icontains=query)
            | Q(group__contact__phone__icontains=query)
            | Q(user__username__icontains=query)
            | Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
            | Q(user__email__icontains=query)
            | Q(guest_contact__full_name__icontains=query)
            | Q(guest_contact__phone__icontains=query)
        )
        if query.isdigit():
            query_filter |= Q(id=int(query))
        orders = orders.filter(query_filter)

    summary = orders.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status="Pending")),
        in_transit=Count("id", filter=Q(status__in=["Accepted", "Packed", "On The Way"])),
        delivered=Count("id", filter=Q(status="Delivered")),
        cancelled=Count("id", filter=Q(status="Cancelled")),
        revenue=Coalesce(Sum("line_total"), Decimal("0.00")),
    )

    paginator = Paginator(orders, 18)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = _dashboard_context(
        request,
        section="orders",
        title="Orders",
        intro="Filter, search, and move every storefront order through fulfillment without wading through generic admin rows.",
        orders=page_obj,
        page_obj=page_obj,
        page_numbers=paginator.get_elided_page_range(number=page_obj.number, on_each_side=1, on_ends=1),
        order_summary=summary,
        filters={"q": query, "status": status},
        query_string_without_page=_query_string_without(request, "page"),
    )
    return render(request, "dashboard/orders.html", context)


@staff_required
def dashboard_telegram_orders(request):
    if request.method == "POST":
        telegram_order = get_object_or_404(TelegramBotOrder, pk=request.POST.get("order_id"))
        new_status = (request.POST.get("status") or "").strip()
        if new_status not in STATUS_VALUES:
            messages.error(request, "That Telegram order status is not valid.")
            return redirect(request.POST.get("next") or reverse("store:dashboard-telegram-orders"))

        previous_status = telegram_order.status
        if previous_status != new_status:
            telegram_order.status = new_status
            telegram_order.save(update_fields=["status", "updated_at"])
            delivered = notify_customer_delivery_status(telegram_order)
            if delivered:
                messages.success(
                    request,
                    f"Telegram order TG-{telegram_order.id} updated to {new_status} and the customer was notified.",
                )
            else:
                messages.warning(
                    request,
                    f"Telegram order TG-{telegram_order.id} updated to {new_status}, but the customer notification did not send.",
                )
        else:
            messages.info(request, f"Telegram order TG-{telegram_order.id} is already marked as {new_status}.")
        return redirect(request.POST.get("next") or reverse("store:dashboard-telegram-orders"))

    query = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "").strip()
    city = (request.GET.get("city") or "").strip()

    telegram_orders = TelegramBotOrder.objects.select_related("product").order_by("-created_at")
    if status in STATUS_VALUES:
        telegram_orders = telegram_orders.filter(status=status)
    if city:
        telegram_orders = telegram_orders.filter(customer_city__icontains=city)
    if query:
        query_filter = (
            Q(product_title__icontains=query)
            | Q(product_sku__icontains=query)
            | Q(customer_full_name__icontains=query)
            | Q(customer_phone__icontains=query)
            | Q(customer_address__icontains=query)
            | Q(telegram_username__icontains=query)
            | Q(telegram_chat_id__icontains=query)
        )
        if query.isdigit():
            query_filter |= Q(id=int(query))
        telegram_orders = telegram_orders.filter(query_filter)

    summary = telegram_orders.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status="Pending")),
        active=Count("id", filter=Q(status__in=["Accepted", "Packed", "On The Way"])),
        delivered=Count("id", filter=Q(status="Delivered")),
        cancelled=Count("id", filter=Q(status="Cancelled")),
    )

    paginator = Paginator(telegram_orders, 18)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = _dashboard_context(
        request,
        section="telegram",
        title="Telegram Orders",
        intro="Handle chat-originated leads with customer details, delivery status changes, and queue visibility in one place.",
        telegram_orders=page_obj,
        page_obj=page_obj,
        page_numbers=paginator.get_elided_page_range(number=page_obj.number, on_each_side=1, on_ends=1),
        telegram_summary=summary,
        filters={"q": query, "status": status, "city": city},
        query_string_without_page=_query_string_without(request, "page"),
    )
    return render(request, "dashboard/telegram_orders.html", context)


@staff_required
def dashboard_products(request):
    if request.method == "POST":
        product = get_object_or_404(Product.objects.select_related("category", "brand"), pk=request.POST.get("product_id"))
        action = (request.POST.get("action") or "").strip()
        redirect_to = request.POST.get("next") or reverse("store:dashboard-products")

        if action == "publish_telegram":
            if not product.is_active or product.is_sold_out:
                messages.warning(request, f"{product.title} must be active and in stock before it can be posted to Telegram.")
            else:
                enqueue(BackgroundTask.TYPE_TELEGRAM_PRODUCT_POST, {"product_id": product.id, "force": True})
                messages.success(
                    request,
                    f"{product.title} was posted to Telegram. If the send failed it retries from Background Tasks.",
                )
        else:
            messages.error(request, "That product action is not supported.")
        return redirect(redirect_to)

    query = (request.GET.get("q") or "").strip()
    category_slug = (request.GET.get("category") or "").strip()
    state = (request.GET.get("state") or "").strip()
    group_param = (request.GET.get("group") or "").strip()
    color_group = ProductColorGroup.objects.filter(pk=int(group_param)).first() if group_param.isdigit() else None

    products = Product.objects.select_related("category", "brand").prefetch_related("size_inventory").order_by("-updated_at", "-created_at")
    if color_group is not None:
        # "See all colours" from a row: the whole family, oldest colour first.
        products = products.filter(color_group=color_group).order_by("created_at", "id")
    if category_slug:
        products = products.filter(category__slug=category_slug)
    if state == "active":
        products = products.filter(is_active=True)
    elif state == "inactive":
        products = products.filter(is_active=False)
    elif state == "featured":
        products = products.filter(is_featured=True)
    elif state == "sold-out":
        products = products.filter(is_sold_out=True)
    elif state == "low-stock":
        products = products.filter(stock_quantity__lte=LOW_STOCK_THRESHOLD)

    if query:
        products = products.filter(
            Q(title__icontains=query)
            | Q(sku__icontains=query)
            | Q(slug__icontains=query)
            | Q(category__title__icontains=query)
            | Q(brand__title__icontains=query)
        )

    summary = products.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(is_active=True)),
        featured=Count("id", filter=Q(is_featured=True)),
        sold_out=Count("id", filter=Q(is_sold_out=True)),
        low_stock=Count("id", filter=Q(stock_quantity__lte=LOW_STOCK_THRESHOLD)),
    )

    # Annotated after the summary aggregate so that stays a plain count.
    products = products.annotate(colour_count=Count("color_group__products", distinct=True))

    paginator = Paginator(products, 16)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = _dashboard_context(
        request,
        section="products",
        title="Products",
        intro="Search, filter, and publish merchandise quickly, then open the full editor only when deeper merchandising work is needed.",
        products=page_obj,
        page_obj=page_obj,
        page_numbers=paginator.get_elided_page_range(number=page_obj.number, on_each_side=1, on_ends=1),
        product_summary=summary,
        category_options=Category.objects.filter(is_active=True).order_by("title"),
        filters={"q": query, "category": category_slug, "state": state, "group": group_param},
        color_group=color_group,
        query_string_without_page=_query_string_without(request, "page"),
    )
    return render(request, "dashboard/products.html", context)


@staff_required
def dashboard_ai_queue(request):
    queue_count = _active_ai_queue_queryset(request.user).count()

    if request.method == "POST":
        ai_draft_form = ProductAIDraftForm(request.POST, request.FILES)
        if not gemini_is_configured():
            messages.error(request, "Set GEMINI_API_KEY in your environment before queueing AI drafts.")
        elif queue_count >= AI_QUEUE_LIMIT:
            messages.error(request, f"You can only keep {AI_QUEUE_LIMIT} active AI drafts in the queue at a time.")
        elif ai_draft_form.is_valid():
            draft = ai_draft_form.save(commit=False)
            draft.created_by = request.user
            draft.status = ProductAIDraft.STATUS_PENDING
            draft.pipeline_state = ProductAIDraft.PIPELINE_QUEUED
            draft.queued_at = timezone.now()
            draft.error_message = ""
            draft.last_error_stage = ""
            draft.save()
            _store_draft_gallery_uploads(draft, request.FILES.getlist("gallery_images"))
            # No task is enqueued here on purpose: the queue page's polling
            # starts (and accelerates) processing, and the cron drain's orphan
            # sweep picks up drafts queued from a tab that closed right away.
            messages.success(
                request,
                f"{draft.sku} was added to the Gemini queue. When it is ready it becomes an unpublished product you can publish in one click.",
            )
            return redirect("store:dashboard-ai-queue")
        else:
            messages.error(request, "Add a reference image, SKU, and price before queueing a draft.")
    else:
        ai_draft_form = ProductAIDraftForm()

    queue_items = list(_queueable_drafts_queryset(request.user)[:40])
    context = _dashboard_context(
        request,
        section="ai-queue",
        title="Gemini Queue",
        intro="Queue multiple products, let Gemini draft the merchandising copy from your reference images, then open each draft when it is ready to finish.",
        ai_draft_form=ai_draft_form,
        queue_items=queue_items,
        queue_limit=AI_QUEUE_LIMIT,
        queue_count=queue_count,
        queue_remaining=max(0, AI_QUEUE_LIMIT - queue_count),
        gemini_is_configured=gemini_is_configured(),
        size_presets=_size_preset_options(),
    )
    return render(request, "dashboard/ai_queue.html", context)


@staff_required
def dashboard_product_edit(request, product_id=None):
    product = None
    if product_id is not None:
        product = get_object_or_404(
            Product.objects.select_related("category", "brand").prefetch_related("p_images", "size_inventory"),
            pk=product_id,
        )

    ai_draft = _get_ai_draft_for_request(request, product=product)

    if product is None and ai_draft is not None and ai_draft.product_id:
        # The draft already became a product - continue in that product's editor
        # instead of offering a stale "new product" form that would duplicate it.
        request.session.pop(AI_DRAFT_SESSION_KEY, None)
        if request.method == "GET":
            return redirect(_ai_draft_redirect_url(ai_draft.product, ai_draft))

    if request.method == "POST":
        if "generate_ai_draft" in request.POST:
            ai_draft_form = ProductAIDraftForm(request.POST, request.FILES)
            form = _build_dashboard_product_form(product, ai_draft)
            image_formset = decorate_dashboard_formset(ProductImageFormSet(instance=product, prefix="images"))

            if not gemini_is_configured():
                messages.error(
                    request,
                    "Set GEMINI_API_KEY in your environment before generating AI product drafts.",
                )
            elif ai_draft_form.is_valid():
                draft = ai_draft_form.save(commit=False)
                draft.created_by = request.user
                draft.product = product
                draft.save()
                _store_draft_gallery_uploads(draft, request.FILES.getlist("gallery_images"))

                draft = _queue_draft_for_enrichment(draft)
                if draft.pipeline_state == ProductAIDraft.PIPELINE_MANUAL_REVIEW:
                    messages.error(request, draft.error_message or "AI draft generation failed.")
                    ai_draft = draft
                else:
                    if product is None:
                        request.session[AI_DRAFT_SESSION_KEY] = draft.id
                    automation = (draft.response_payload or {}).get("automation") or {}
                    if draft.pipeline_state == ProductAIDraft.PIPELINE_READY:
                        if automation.get("product_created"):
                            messages.success(
                                request,
                                "Product created from the AI draft. Review the summary below, then publish when it looks right.",
                            )
                        else:
                            messages.success(request, "AI draft generated. Review the copy suggestions, then save the product when it looks right.")
                        for note in automation.get("notes") or []:
                            messages.info(request, note)
                    else:
                        messages.info(request, "AI draft queued. Gemini is drafting the copy in the background - this page refreshes when it is ready.")
                    return redirect(_ai_draft_redirect_url(product or draft.product, draft))
            else:
                messages.error(request, "Add a reference image, SKU, and price to generate an AI draft.")
        else:
            ai_draft_form = _build_ai_draft_form(product=product, ai_draft=ai_draft)

            form = DashboardProductForm(request.POST, request.FILES, instance=product)
            image_formset = decorate_dashboard_formset(
                ProductImageFormSet(request.POST, request.FILES, instance=product, prefix="images")
            )

            if form.is_valid() and image_formset.is_valid():
                size_list = parse_size_list(form.cleaned_data.get("available_sizes", ""))
                # Sale-transition detection must read the DB, not the form
                # instance - is_valid() already stamped the new values on it.
                was_on_sale = False
                if product is not None and product.pk:
                    previous = Product.objects.filter(pk=product.pk).values("price", "compare_at_price").first()
                    was_on_sale = bool(
                        previous
                        and previous["compare_at_price"]
                        and previous["price"]
                        and previous["compare_at_price"] > previous["price"]
                    )
                with transaction.atomic():
                    with suspend_telegram_autopublish():
                        saved_product = form.save()
                        image_formset.instance = saved_product
                        image_formset.save()
                        _save_bulk_gallery_images(saved_product, request.FILES.getlist("bulk_gallery_images"))
                        set_product_sizes(saved_product, size_list)

                        if ai_draft and ai_draft.product_id is None:
                            ai_draft.product = saved_product
                            ai_draft.save(update_fields=["product", "updated_at"])
                            request.session.pop(AI_DRAFT_SESSION_KEY, None)

                # A markdown just went live: tell linked customers who saved it.
                if product is not None and not was_on_sale and saved_product.is_on_sale and saved_product.is_active:
                    enqueue(
                        BackgroundTask.TYPE_WISHLIST_SALE_NOTIFY,
                        {"product_id": saved_product.id},
                    )

                should_publish = "save_and_publish" in request.POST
                if should_publish and not saved_product.is_active:
                    # "Save & post" is an explicit publish intent - activate in the
                    # same step instead of bouncing the user to a hidden toggle.
                    saved_product.is_active = True
                    Product.objects.filter(pk=saved_product.pk).update(is_active=True)
                    marketplace.product_changed(saved_product)
                if should_publish and not saved_product.is_sold_out:
                    enqueue(
                        BackgroundTask.TYPE_TELEGRAM_PRODUCT_POST,
                        {"product_id": saved_product.id, "force": True},
                    )
                    messages.success(
                        request,
                        f"{saved_product.title} is live and was posted to Telegram.",
                    )
                elif should_publish:
                    messages.warning(
                        request,
                        f"{saved_product.title} was saved, but it is marked sold out - restock it before Telegram publishing.",
                    )
                else:
                    size_count = len(size_list)
                    if size_count:
                        messages.success(
                            request,
                            f"{saved_product.title} was saved. {size_count} size option(s); new sizes start at {default_stock_per_size()} unit(s) - adjust the counts in the Stock panel if that is not right.",
                        )
                    else:
                        messages.success(request, f"{saved_product.title} was saved.")

                return redirect("store:dashboard-product-edit", product_id=saved_product.id)
    else:
        form = _build_dashboard_product_form(product, ai_draft)
        image_formset = decorate_dashboard_formset(ProductImageFormSet(instance=product, prefix="images"))
        ai_draft_form = _build_ai_draft_form(product=product, ai_draft=ai_draft)

    size_source = form["available_sizes"].value() if "available_sizes" in form.fields else ""
    size_tokens = parse_size_list(size_source or (product.available_sizes if product else ""))

    # Mobile-first: the full editor starts collapsed behind an "edit details"
    # button so the AI intake (or the review card) is the whole screen. POST
    # re-renders stay expanded so validation errors are visible.
    editor_collapsed = request.method == "GET" and gemini_is_configured()

    context = _dashboard_context(
        request,
        section="products",
        title="Edit Product" if product else "New Product",
        intro="A faster merchandising workspace built for quick product posting, cleaner desktop scanning, and lower-fatigue inventory setup.",
        form=form,
        image_formset=image_formset,
        product=product,
        ai_draft=ai_draft,
        ai_draft_form=ai_draft_form,
        gemini_is_configured=gemini_is_configured(),
        editor_collapsed=editor_collapsed,
        size_presets=_size_preset_options(),
        product_affiliate_pattern=_absolute_affiliate_pattern(product) if product else None,
        gallery_images=list(product.p_images.all()) if product else [],
        size_tokens=size_tokens,
        stock_per_size=default_stock_per_size(),
        **_color_panel_context(product),
    )
    return render(request, "dashboard/product_form.html", context)


def _color_panel_context(product):
    """Everything the editor's Colours panel needs; empty for a new product."""
    if product is None or not product.pk:
        return {"color_family": [], "link_candidates": [], "shared_detail_labels": []}
    family = color_variants.color_family(product, include_hidden=True)
    if not family:
        family = [{"product": product, "is_current": True, "label": product.color_label}]
    # Products that might be an already-posted colour of this garment: same
    # collection, not yet in this family. Recent first so the likely match is on top.
    candidates = Product.objects.filter(category_id=product.category_id).exclude(pk=product.pk)
    if product.color_group_id:
        candidates = candidates.exclude(color_group_id=product.color_group_id)
    candidates = candidates.only("id", "title", "color", "sku", "is_active").order_by("-updated_at")[:150]
    return {
        "color_family": family,
        "link_candidates": list(candidates),
        "shared_detail_labels": [
            color_variants.SHARED_DETAIL_LABELS[name] for name in color_variants.SHARED_DETAIL_FIELDS
        ],
    }


@staff_required
def dashboard_product_add_color(request, product_id):
    """Streamlined 'Add a colour' flow: colour + photos, everything else pre-filled."""
    source = get_object_or_404(
        Product.objects.select_related("category", "brand").prefetch_related("size_inventory"),
        pk=product_id,
    )
    family = color_variants.color_family(source, include_hidden=True) or [
        {"product": source, "is_current": True, "label": source.color_label}
    ]

    if request.method == "POST":
        form = ColorVariantForm(request.POST, request.FILES, source=source)
        if form.is_valid():
            publish = "save_and_publish" in request.POST
            try:
                variant = color_variants.create_color_variant(
                    source,
                    color=form.cleaned_data["color"],
                    cover_image=form.cleaned_data["product_image"],
                    gallery_images=request.FILES.getlist("gallery_images"),
                    sku=form.cleaned_data["sku"],
                    title=form.cleaned_data["title"],
                    price=form.cleaned_data["price"],
                    compare_at_price=form.cleaned_data.get("compare_at_price"),
                    sizes=form.cleaned_data["available_sizes"],
                    is_active=publish,
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                if publish:
                    enqueue(BackgroundTask.TYPE_TELEGRAM_PRODUCT_POST, {"product_id": variant.id, "force": True})
                    messages.success(
                        request,
                        f"{variant.title} ({variant.color}) is live and was posted to Telegram as its own product. "
                        "Shoppers can switch between the colours from either page.",
                    )
                else:
                    messages.success(
                        request,
                        f"{variant.title} ({variant.color}) was created as a hidden draft with the details copied from "
                        f"{source.color_label}. Check the photos and copy, then use Save & post to Telegram.",
                    )
                return redirect("store:dashboard-product-edit", product_id=variant.id)
        else:
            messages.error(request, "Fix the highlighted fields to add this colour.")
    else:
        form = ColorVariantForm(
            source=source,
            initial={
                "title": source.title,
                "sku": color_variants.suggest_variant_sku(source, ""),
                "price": source.price,
                "compare_at_price": source.compare_at_price,
                "available_sizes": ", ".join(parse_size_list(source.available_sizes)),
            },
        )

    context = _dashboard_context(
        request,
        section="products",
        title=f"Add a colour of {source.title}",
        intro="Only the colour and the photos are new. Title, description, collection, brand, sizes and price come from the original. Change them here if this colour differs.",
        source=source,
        form=form,
        color_family=family,
        sku_base=color_variants.variant_sku_base(source),
        colour_suggestions=color_variants.colour_name_suggestions(),
        size_presets=_size_preset_options(),
        stock_per_size=default_stock_per_size(),
        copied_field_labels=[
            "short description",
            "detail description",
            "material",
            "fit and care notes",
            "measurements",
            "delivery and return notes",
            "collection",
            "brand",
            "featured placement",
        ],
    )
    return render(request, "dashboard/product_color_form.html", context)


@staff_required
@require_POST
def dashboard_product_colors(request, product_id):
    """Colours panel actions: link an existing product, unlink one, copy details."""
    product = get_object_or_404(Product.objects.select_related("category", "brand"), pk=product_id)
    action = (request.POST.get("action") or "").strip()
    redirect_to = request.POST.get("next") or reverse("store:dashboard-product-edit", args=[product.id])

    if action == "link":
        other = Product.objects.filter(pk=request.POST.get("other_product_id") or None).first()
        if other is None:
            messages.error(request, "Pick a product to link as a colour.")
        elif other.pk == product.pk:
            messages.warning(request, "A product cannot be a colour of itself.")
        else:
            color_variants.link_products(product, other)
            hint = "" if other.color else " Give it a colour name in its editor so the swatch has a label."
            messages.success(request, f"{other.title} is now a colour of {product.title}.{hint}")
    elif action == "unlink":
        other = Product.objects.filter(pk=request.POST.get("other_product_id") or None).first()
        if other is None or not product.color_group_id or other.color_group_id != product.color_group_id:
            messages.error(request, "That product is not in this colour family.")
        else:
            color_variants.unlink_product(other)
            messages.success(request, f"{other.title} was removed from the colour family. It stays live as its own product.")
    elif action == "sync_details":
        include_price = request.POST.get("include_price") == "1"
        updated = color_variants.sync_shared_details(product, include_price=include_price)
        if updated:
            plural = "s" if updated != 1 else ""
            messages.success(
                request,
                f"Copied the shared details{' and price' if include_price else ''} from {product.color_label} to "
                f"{updated} other colour{plural}. Titles, photos, SKUs and stock were left alone.",
            )
        else:
            messages.info(request, "This product has no other colours yet.")
    else:
        messages.error(request, "That colour action is not supported.")
    return redirect(redirect_to)


@staff_required
@require_POST
def dashboard_ai_draft_process(request, draft_id):
    """Ensure a draft is queued for background enrichment and report its state.

    Idempotent: safe for the queue page to POST on every poll tick. The actual
    Gemini call runs in the task queue, never inside this request.
    """
    draft = get_object_or_404(ProductAIDraft.objects.filter(created_by=request.user), pk=draft_id)

    if draft.response_payload and draft.pipeline_state == ProductAIDraft.PIPELINE_READY:
        return _draft_state_response(draft)

    if draft.response_payload and draft.pipeline_state != ProductAIDraft.PIPELINE_MANUAL_REVIEW:
        draft.pipeline_state = ProductAIDraft.PIPELINE_READY
        draft.status = ProductAIDraft.STATUS_SUCCEEDED
        draft.processing_finished_at = timezone.now()
        draft.save(update_fields=["pipeline_state", "status", "processing_finished_at", "updated_at"])
        return _draft_state_response(draft)

    if not has_active_task(BackgroundTask.TYPE_AI_ENRICH_DRAFT, draft_id=draft.id):
        draft = _queue_draft_for_enrichment(draft)

    # Serverless has no resident worker, so a merchant watching the queue page
    # would otherwise wait for the external cron tick. Claim this draft's
    # pending task and run it inside this request instead (Gemini answers well
    # within the function budget); the cron remains the sweeper for drafts
    # queued while nobody is looking.
    pending_task = (
        BackgroundTask.objects.filter(
            task_type=BackgroundTask.TYPE_AI_ENRICH_DRAFT,
            status=BackgroundTask.STATUS_PENDING,
            payload__draft_id=draft.id,
        )
        .order_by("id")
        .first()
    )
    if pending_task is not None:
        claimed = BackgroundTask.objects.filter(
            pk=pending_task.pk, status=BackgroundTask.STATUS_PENDING
        ).update(status=BackgroundTask.STATUS_RUNNING, updated_at=timezone.now())
        if claimed:
            pending_task.refresh_from_db()
            execute_task(pending_task)
            draft.refresh_from_db()

    return _draft_state_response(draft)


@staff_required
def dashboard_ai_draft_status(request, draft_id):
    """Read-only polling endpoint for draft pipeline state."""
    draft = get_object_or_404(ProductAIDraft.objects.filter(created_by=request.user), pk=draft_id)
    return _draft_state_response(draft)


@staff_required
@require_POST
def dashboard_ai_draft_publish(request, draft_id):
    """One-click publish for a draft whose product was auto-created: flip it
    active and queue the Telegram channel post."""
    draft = get_object_or_404(
        ProductAIDraft.objects.filter(created_by=request.user).select_related("product"),
        pk=draft_id,
    )
    product = draft.product
    if product is None:
        return JsonResponse(
            {"ok": False, "error": "This draft has no product yet - open it in the editor first."},
            status=400,
        )
    if product.is_sold_out:
        return JsonResponse(
            {"ok": False, "error": f"{product.title} is marked sold out - restock it before publishing."},
            status=400,
        )

    if not product.is_active:
        product.is_active = True
        with suspend_telegram_autopublish():
            product.save(update_fields=["is_active", "updated_at"])
    enqueue(BackgroundTask.TYPE_TELEGRAM_PRODUCT_POST, {"product_id": product.id, "force": True})
    return _draft_state_response(draft)


@staff_required
@require_POST
def dashboard_ai_draft_manual_review(request, draft_id):
    draft = get_object_or_404(ProductAIDraft.objects.filter(created_by=request.user), pk=draft_id)
    mark_draft_manual_review(draft, error_message="Queued draft sent to manual review.", stage="content")
    return JsonResponse(
        {
            "ok": True,
            "pipeline_state": draft.pipeline_state,
            "queue_label": draft.queue_label,
            "draft": _queue_draft_json(draft),
        }
    )


@staff_required
@require_POST
def dashboard_ai_draft_generated_images(request, draft_id):
    return JsonResponse(
        {
            "ok": False,
            "error": "AI image generation has been removed from the dashboard.",
        },
        status=410,
    )


@staff_required
def dashboard_tasks(request):
    status = (request.GET.get("status") or "").strip()
    task_status_values = {value for value, _ in BackgroundTask.STATUS_CHOICES}

    tasks_queryset = BackgroundTask.objects.order_by("-created_at")
    if status in task_status_values:
        tasks_queryset = tasks_queryset.filter(status=status)

    summary = BackgroundTask.objects.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status=BackgroundTask.STATUS_PENDING)),
        running=Count("id", filter=Q(status=BackgroundTask.STATUS_RUNNING)),
        done=Count("id", filter=Q(status=BackgroundTask.STATUS_DONE)),
        failed=Count("id", filter=Q(status=BackgroundTask.STATUS_FAILED)),
    )

    paginator = Paginator(tasks_queryset, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = _dashboard_context(
        request,
        section="tasks",
        title="Background Tasks",
        intro="Telegram notifications and AI enrichment run here instead of inside user requests. Failed tasks can be retried.",
        tasks=page_obj,
        page_obj=page_obj,
        page_numbers=paginator.get_elided_page_range(number=page_obj.number, on_each_side=1, on_ends=1),
        task_summary=summary,
        filters={"status": status},
        task_status_choices=BackgroundTask.STATUS_CHOICES,
        query_string_without_page=_query_string_without(request, "page"),
    )
    return render(request, "dashboard/tasks.html", context)


@staff_required
@require_POST
def dashboard_task_retry(request, task_id):
    task = get_object_or_404(BackgroundTask, pk=task_id)
    next_url = request.POST.get("next") or reverse("store:dashboard-tasks")

    if task.status != BackgroundTask.STATUS_FAILED:
        messages.info(request, f"Task #{task.id} is {task.status} - only failed tasks can be retried.")
        return redirect(next_url)

    retry_task(task)
    messages.success(request, f"Task #{task.id} ({task.get_task_type_display()}) was queued for retry.")
    return redirect(next_url)


BROADCAST_MAX_LENGTH = 3500


@staff_required
def dashboard_telegram_audience(request):
    """Subscribers list + broadcast composer for the customer bot."""
    linked_links = list(
        TelegramLink.objects.exclude(chat_id="").select_related("user").order_by("-linked_at")
    )

    if request.method == "POST":
        message_text = (request.POST.get("message") or "").strip()
        if not message_text:
            messages.error(request, "Write a message before sending a broadcast.")
        elif len(message_text) > BROADCAST_MAX_LENGTH:
            messages.error(request, f"Broadcast messages are limited to {BROADCAST_MAX_LENGTH} characters.")
        elif request.POST.get("confirm") != "yes":
            messages.error(request, "Tick the confirmation box to send the broadcast.")
        elif not linked_links:
            messages.warning(request, "No customers have linked Telegram yet - nothing to send.")
        else:
            # One task per chat: retries stay per-recipient and a partial
            # failure never re-sends to people who already got it.
            seen_chat_ids = set()
            queued = 0
            for link in linked_links:
                if link.chat_id in seen_chat_ids:
                    continue
                seen_chat_ids.add(link.chat_id)
                enqueue(
                    BackgroundTask.TYPE_CUSTOMER_BROADCAST,
                    {"link_id": link.id, "text": message_text},
                )
                queued += 1
            messages.success(
                request,
                f"Broadcast queued for {queued} subscriber{'s' if queued != 1 else ''}. "
                "Watch progress under Background Tasks.",
            )
            return redirect("store:dashboard-telegram-audience")

    unique_chat_count = len({link.chat_id for link in linked_links})
    recent_broadcasts = BackgroundTask.objects.filter(
        task_type=BackgroundTask.TYPE_CUSTOMER_BROADCAST
    ).order_by("-created_at")[:10]

    context = _dashboard_context(
        request,
        section="telegram-audience",
        title="Bot Audience",
        intro="Everyone who linked Telegram for notifications, and a broadcast composer for announcements.",
        linked_links=linked_links,
        unique_chat_count=unique_chat_count,
        pending_link_count=TelegramLink.objects.filter(chat_id="").count(),
        recent_broadcasts=recent_broadcasts,
        broadcast_max_length=BROADCAST_MAX_LENGTH,
    )
    return render(request, "dashboard/telegram_audience.html", context)
