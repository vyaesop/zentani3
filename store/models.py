from decimal import Decimal
import secrets
import uuid
from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils import timezone

from store.bots import is_crawler
from store.constants import PLACEHOLDER_BRAND_TITLES, is_placeholder_brand_title


def _normalize_legacy_media_name(name):
    value = str(name or "").replace("\\", "/").lstrip("/")
    if value.startswith("media/"):
        return value[len("media/"):]
    return value

# Create your models here.
class Address(models.Model):
    user = models.ForeignKey(User, verbose_name="User", on_delete=models.CASCADE)
    address = models.CharField(max_length=150, verbose_name="Nearest Location")
    city = models.CharField(max_length=150, verbose_name="City")
    phone = models.CharField(max_length=13, verbose_name="phone")

    def __str__(self):
        return self.address


class Category(models.Model):
    title = models.CharField(max_length=50, verbose_name="Category Title")
    slug = models.SlugField(max_length=55, verbose_name="Category Slug")
    description = models.TextField(blank=True, verbose_name="Category Description")
    meta_description = models.CharField(
        max_length=320,
        blank=True,
        verbose_name="SEO Description",
        help_text="Unique search-result snippet for this collection page (falls back to the description).",
    )
    size_guide = models.TextField(
        blank=True,
        verbose_name="Size Guide",
        help_text=(
            "Shown on every product in this collection. One size per line, e.g. "
            "'M - chest 96-100 cm, waist 80-84 cm'. Add a blank line and free text for fit advice."
        ),
    )
    category_image = models.ImageField(upload_to='category', blank=True, null=True, verbose_name="Category Image")
    is_active = models.BooleanField(verbose_name="Is Active?")
    is_featured = models.BooleanField(verbose_name="Is Featured?")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created Date")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated Date")

    class Meta:
        verbose_name_plural = 'Categories'
        ordering = ('-created_at', )
        indexes = [
            models.Index(fields=['is_active', 'is_featured']),
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if self.category_image and getattr(self.category_image, "name", ""):
            self.category_image.name = _normalize_legacy_media_name(self.category_image.name)
        super().save(*args, **kwargs)
    
class BrandQuerySet(models.QuerySet):
    def shopper_visible(self):
        """Drop the placeholder brand used to file unbranded stock."""
        queryset = self
        for title in PLACEHOLDER_BRAND_TITLES:
            queryset = queryset.exclude(title__iexact=title)
        return queryset


class Brand(models.Model):
    title = models.CharField(max_length=50, verbose_name="Brand Title")
    slug = models.SlugField(max_length=55, verbose_name="Brand Slug")
    description = models.TextField(blank=True, verbose_name="Brand Description")
    meta_description = models.CharField(
        max_length=320,
        blank=True,
        verbose_name="SEO Description",
        help_text="Unique search-result snippet for this brand page (falls back to the description).",
    )
    brand_image = models.ImageField(upload_to='brand', blank=True, null=True, verbose_name="Brand Image")
    is_active = models.BooleanField(verbose_name="Is Active?")
    is_featured = models.BooleanField(verbose_name="Is Featured?")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created Date")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated Date")

    objects = BrandQuerySet.as_manager()

    @property
    def is_placeholder(self):
        """True for the bookkeeping brand that unbranded stock is filed under."""
        return is_placeholder_brand_title(self.title)

    class Meta:
        verbose_name_plural = 'Brands'
        ordering = ('-created_at', )
        indexes = [
            models.Index(fields=['is_active', 'is_featured']),
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if self.brand_image and getattr(self.brand_image, "name", ""):
            self.brand_image.name = _normalize_legacy_media_name(self.brand_image.name)
        super().save(*args, **kwargs)


class ProductColorGroup(models.Model):
    """One garment sold in several colours.

    Each colour is still its own Product - own page, SKU, photos, price and
    stock - so shoppers land on a dedicated page and Telegram gets a separate
    post per colour. The group only records "these belong together" so the
    pages can link to each other with colour swatches (the Shein pattern).
    Groups are created and dissolved automatically by
    store.services.color_variants; staff never manage them by hand.
    """

    name = models.CharField(max_length=150, verbose_name="Style name")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Colour group"
        verbose_name_plural = "Colour groups"
        ordering = ("-created_at",)

    def __str__(self):
        return self.name


class Product(models.Model):
    DEFAULT_STOCK_PER_SIZE = getattr(settings, "INVENTORY_DEFAULT_STOCK_PER_SIZE", 10)

    title = models.CharField(max_length=150, verbose_name="Product Title")
    slug = models.SlugField(max_length=160, verbose_name="Product Slug")
    sku = models.CharField(max_length=255, unique=True, verbose_name="Unique Product ID (SKU)")
    short_description = models.TextField(verbose_name="Short Description")
    seo_title = models.CharField(max_length=180, blank=True, verbose_name="SEO Title")
    seo_description = models.CharField(max_length=320, blank=True, verbose_name="SEO Description")
    image_alt_text = models.CharField(max_length=180, blank=True, verbose_name="Image Alt Text")
    detail_description = models.TextField(blank=True, null=True, verbose_name="Detail Description")
    material = models.CharField(max_length=120, blank=True, verbose_name="Material")
    color = models.CharField(max_length=80, blank=True, verbose_name="Color")
    color_group = models.ForeignKey(
        ProductColorGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
        verbose_name="Colour group",
        help_text="Other colours of the same garment. Managed from the product editor's Colours panel.",
    )
    fit_notes = models.TextField(blank=True, verbose_name="Fit Notes")
    care_notes = models.TextField(blank=True, verbose_name="Care Notes")
    measurements = models.TextField(
        blank=True,
        verbose_name="Measurements",
        help_text="Garment measurements, one size per line (e.g. 'M - length 70 cm, chest 104 cm'). Overrides the collection size guide.",
    )
    delivery_note = models.CharField(max_length=180, blank=True, verbose_name="Delivery Note")
    return_note = models.CharField(max_length=180, blank=True, verbose_name="Return Note")
    stock_quantity = models.PositiveIntegerField(default=0, verbose_name="Stock Quantity")
    product_image = models.ImageField(upload_to='product', verbose_name="Product Image")
    price = models.DecimalField(max_digits=8, decimal_places=2)
    compare_at_price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Compare-at Price",
        help_text="Original price shown struck through; the product is on sale while this is higher than the price.",
    )
    category = models.ForeignKey(Category, verbose_name="Product Categoy", on_delete=models.CASCADE)
    brand = models.ForeignKey(Brand, verbose_name="Product Brand", on_delete=models.CASCADE, default=None, null=True)
    is_active = models.BooleanField(verbose_name="Is Active?")
    is_featured = models.BooleanField(verbose_name="Is Featured?")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created Date")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated Date")
    is_sold_out = models.BooleanField(verbose_name="Is Sold Out?", default=False, null=True)
    telegram_channel_last_post_signature = models.CharField(max_length=64, blank=True, default="")
    telegram_channel_last_posted_at = models.DateTimeField(null=True, blank=True)
    # Channel message ids of this product's posts, so unpublishing can delete them.
    telegram_channel_message_ids = models.JSONField(default=list, blank=True)

    class Meta:
        verbose_name_plural = 'Products'
        ordering = ('-created_at', )
        indexes = [
            models.Index(fields=['is_active', 'is_featured']),
            models.Index(fields=['is_active', 'category']),
            models.Index(fields=['is_active', 'brand']),
            models.Index(fields=['is_active', 'sku']),
            models.Index(fields=['color_group', 'is_active']),
        ]

    def __str__(self):
        return self.title

    NEW_BADGE_DAYS = 14

    @property
    def color_label(self):
        """Colour name shown on swatches; falls back so a blank colour never renders empty."""
        return (self.color or "").strip() or "Original"

    def color_siblings(self, *, include_hidden=False):
        """Other colours of this garment, oldest first (stable swatch order).

        Returns an empty queryset (no DB hit) when the product is not in a
        colour group, so list pages pay nothing for ungrouped products.
        """
        if not self.color_group_id:
            return Product.objects.none()
        queryset = Product.objects.filter(color_group_id=self.color_group_id).exclude(pk=self.pk)
        if not include_hidden:
            queryset = queryset.filter(is_active=True)
        return queryset.select_related("category", "brand").order_by("created_at", "id")

    @property
    def display_brand(self):
        """The brand to show shoppers, or None when the piece is unbranded.

        Use this everywhere a brand is rendered - product page, cards,
        Telegram posts, feeds - so the placeholder brand never leaks out.
        """
        if not self.brand_id:
            return None
        brand = self.brand
        return None if brand.is_placeholder else brand

    @property
    def is_on_sale(self):
        return bool(self.compare_at_price and self.price and self.compare_at_price > self.price)

    @property
    def discount_percent(self):
        if not self.is_on_sale:
            return 0
        return int(round((self.compare_at_price - self.price) * 100 / self.compare_at_price))

    @property
    def is_new(self):
        if not self.created_at:
            return False
        return self.created_at >= timezone.now() - timezone.timedelta(days=self.NEW_BADGE_DAYS)

    @property
    def available_sizes(self):
        """CSV of sizes from ProductSizeStock (read-only compatibility shim).

        Uses .all() so a prefetch_related("size_inventory") on list queries is
        honored. Size mutations go through store.services.inventory.
        """
        from store.constants import size_sort_key

        sizes = [row.size for row in self.size_inventory.all() if row.size and row.size.strip()]
        return ",".join(sorted(sizes, key=size_sort_key))

    def save(self, *args, **kwargs):
        # Inventory sync and sold-out reconciliation are explicit service
        # calls (store.services.inventory) - save() has no side effects.
        if self.product_image and getattr(self.product_image, "name", ""):
            self.product_image.name = _normalize_legacy_media_name(self.product_image.name)
        super().save(*args, **kwargs)

class ProductImages(models.Model):
    image = models.ImageField(upload_to="product-images", default="product.jpg")
    product = models.ForeignKey(Product, related_name="p_images",on_delete=models.SET_NULL, null=True)
    date = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Product images"

    def save(self, *args, **kwargs):
        if self.image and getattr(self.image, "name", ""):
            self.image.name = _normalize_legacy_media_name(self.image.name)
        super().save(*args, **kwargs)


class ProductAIDraft(models.Model):
    STATUS_PENDING = "pending"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    PIPELINE_IDLE = "idle"
    PIPELINE_QUEUED = "queued"
    PIPELINE_ANALYZING = "analyzing"
    PIPELINE_GENERATING_IMAGES = "generating_images"
    PIPELINE_READY = "ready"
    PIPELINE_MANUAL_REVIEW = "manual_review"

    STATUS_CHOICES = (
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCEEDED, "Succeeded"),
        (STATUS_FAILED, "Failed"),
    )
    PIPELINE_STATE_CHOICES = (
        (PIPELINE_IDLE, "Idle"),
        (PIPELINE_QUEUED, "Queued"),
        (PIPELINE_ANALYZING, "Generating Copy"),
        (PIPELINE_GENERATING_IMAGES, "Generating Images"),
        (PIPELINE_READY, "Ready"),
        (PIPELINE_MANUAL_REVIEW, "Manual Review"),
    )
    ACTIVE_QUEUE_STATES = (PIPELINE_QUEUED, PIPELINE_ANALYZING, PIPELINE_GENERATING_IMAGES)

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="ai_drafts",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="product_ai_drafts",
    )
    sku = models.CharField(max_length=255, verbose_name="Source SKU")
    vendor_hint = models.CharField(max_length=120, blank=True, verbose_name="Vendor Hint")
    price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    sizes = models.CharField(
        max_length=100,
        blank=True,
        default="",
        verbose_name="Sizes",
        help_text="Comma-separated; applied to the product when the draft becomes one.",
    )
    reference_image = models.ImageField(
        upload_to="ai-reference",
        blank=True,
        null=True,
        verbose_name="Identifier Image",
    )
    secondary_reference_image = models.ImageField(
        upload_to="ai-reference",
        blank=True,
        null=True,
        verbose_name="Secondary Reference Image",
    )
    cover_image = models.ImageField(
        upload_to="ai-cover",
        blank=True,
        null=True,
        verbose_name="Storefront Cover Image",
        help_text="Becomes the product's main image when the draft is turned into a product.",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    pipeline_state = models.CharField(max_length=30, choices=PIPELINE_STATE_CHOICES, default=PIPELINE_IDLE)
    error_message = models.CharField(max_length=250, blank=True)
    last_error_stage = models.CharField(max_length=40, blank=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    response_payload = models.JSONField(default=dict, blank=True)
    source_links = models.JSONField(default=list, blank=True)
    seo_payload = models.JSONField(default=dict, blank=True)
    image_plan = models.JSONField(default=dict, blank=True)
    generator_payload = models.JSONField(default=dict, blank=True)
    queued_at = models.DateTimeField(null=True, blank=True)
    processing_started_at = models.DateTimeField(null=True, blank=True)
    processing_finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at", "-created_at")
        indexes = [
            models.Index(fields=["created_by", "updated_at"]),
            models.Index(fields=["product", "updated_at"]),
            models.Index(fields=["sku", "updated_at"]),
            models.Index(fields=["status", "updated_at"]),
            models.Index(fields=["created_by", "pipeline_state", "updated_at"]),
        ]

    def __str__(self):
        return f"AI draft {self.sku} ({self.status})"

    def save(self, *args, **kwargs):
        if self.reference_image and getattr(self.reference_image, "name", ""):
            self.reference_image.name = _normalize_legacy_media_name(self.reference_image.name)
        if self.secondary_reference_image and getattr(self.secondary_reference_image, "name", ""):
            self.secondary_reference_image.name = _normalize_legacy_media_name(self.secondary_reference_image.name)
        if self.cover_image and getattr(self.cover_image, "name", ""):
            self.cover_image.name = _normalize_legacy_media_name(self.cover_image.name)
        super().save(*args, **kwargs)

    @property
    def extracted_fields(self):
        return self.response_payload.get("catalog_fields", {})

    @property
    def queue_label(self):
        labels = dict(self.PIPELINE_STATE_CHOICES)
        return labels.get(self.pipeline_state, self.pipeline_state.replace("_", " ").title())


class ProductAIDraftGalleryImage(models.Model):
    """Gallery photos uploaded at AI-intake time; copied to ProductImages when
    the draft becomes a product."""

    draft = models.ForeignKey(ProductAIDraft, on_delete=models.CASCADE, related_name="gallery_uploads")
    image = models.ImageField(upload_to="ai-gallery", verbose_name="Gallery Upload")
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("sort_order", "id")
        indexes = [
            models.Index(fields=["draft", "sort_order"]),
        ]

    def save(self, *args, **kwargs):
        if self.image and getattr(self.image, "name", ""):
            self.image.name = _normalize_legacy_media_name(self.image.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.draft.sku} gallery upload {self.sort_order}"


class ProductAIDraftImage(models.Model):
    draft = models.ForeignKey(ProductAIDraft, on_delete=models.CASCADE, related_name="generated_images")
    image = models.ImageField(upload_to="ai-generated", verbose_name="Generated Candidate Image")
    shot_name = models.CharField(max_length=120)
    prompt = models.TextField(blank=True)
    aspect_ratio = models.CharField(max_length=20, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("sort_order", "id")
        indexes = [
            models.Index(fields=["draft", "sort_order"]),
        ]

    def save(self, *args, **kwargs):
        if self.image and getattr(self.image, "name", ""):
            self.image.name = _normalize_legacy_media_name(self.image.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.draft.sku} - {self.shot_name}"


class ProductSizeStock(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="size_inventory")
    size = models.CharField(max_length=50)
    quantity = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("size",)
        constraints = [
            models.UniqueConstraint(fields=["product", "size"], name="unique_product_size_inventory"),
        ]
        indexes = [
            models.Index(fields=["product", "size"]),
        ]

    def __str__(self):
        return f"{self.product.title} - {self.size} ({self.quantity})"


class Wishlist(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="wishlisted_items")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="wishlisted_by")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(fields=["user", "product"], name="unique_user_product_wishlist"),
        ]
        indexes = [
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["product", "created_at"]),
        ]

    def __str__(self):
        return f"{self.user.username} -> {self.product.title}"


class ProductReview(models.Model):
    FIT_TRUE_TO_SIZE = "true_to_size"
    FIT_RUNS_SMALL = "runs_small"
    FIT_RUNS_LARGE = "runs_large"
    FIT_CHOICES = (
        (FIT_TRUE_TO_SIZE, "True to size"),
        (FIT_RUNS_SMALL, "Runs small"),
        (FIT_RUNS_LARGE, "Runs large"),
    )

    # user is null for reviews left through a tokenised invite by a guest buyer;
    # `order` ties the review to the delivered line that earned the invite.
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name="product_reviews")
    order = models.OneToOneField(
        "Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="review",
        verbose_name="Delivered order line",
    )
    reviewer_name = models.CharField(max_length=150, blank=True, default="", verbose_name="Reviewer Name")
    is_verified_purchase = models.BooleanField(default=False, verbose_name="Verified Purchase")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    title = models.CharField(max_length=120, blank=True)
    comment = models.TextField()
    fit_feedback = models.CharField(max_length=20, choices=FIT_CHOICES, blank=True, default="", verbose_name="How did it fit?")
    image = models.ImageField(upload_to="review-images", blank=True, null=True, verbose_name="Customer Photo")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if self.image and getattr(self.image, "name", ""):
            self.image.name = _normalize_legacy_media_name(self.image.name)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ("-updated_at", "-created_at")
        constraints = [
            models.UniqueConstraint(
                fields=["user", "product"],
                condition=models.Q(user__isnull=False),
                name="unique_user_product_review_when_user",
            ),
        ]
        indexes = [
            models.Index(fields=["product", "created_at"]),
            models.Index(fields=["user", "created_at"]),
        ]

    @property
    def display_name(self):
        if self.user_id:
            return self.user.first_name or self.user.username
        return self.reviewer_name or "Verified buyer"

    def __str__(self):
        who = self.user.username if self.user_id else (self.reviewer_name or "guest")
        return f"{self.product.title} review by {who}"


class RestockRequest(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="restock_requests")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="restock_requests")
    email = models.EmailField()
    size = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(fields=["product", "email", "size"], name="unique_restock_interest"),
        ]
        indexes = [
            models.Index(fields=["product", "created_at"]),
            models.Index(fields=["email", "created_at"]),
        ]

    def __str__(self):
        size_label = self.size or "Any size"
        return f"{self.product.title} restock request ({size_label})"

class Coupon(models.Model):
    code = models.CharField(max_length=30, unique=True)
    active = models.BooleanField(default=True)
    discount = models.PositiveIntegerField(help_text='discount in percentage')
    active_date = models.DateField()
    expiry_date = models.DateField()
    created_date = models.DateTimeField(default=timezone.now)
    used_count = models.PositiveIntegerField(default=0, verbose_name="Times Used", editable=False)
    max_uses = models.PositiveIntegerField(null=True, blank=True, verbose_name="Max Uses", help_text="Leave blank for unlimited.")

    def __str__(self) -> str:
        return self.code

    def record_use(self):
        """Increment used_count atomically. Call once per order that applies this coupon."""
        Coupon.objects.filter(pk=self.pk).update(used_count=models.F("used_count") + 1)
        self.used_count += 1

    @property
    def is_exhausted(self):
        return self.max_uses is not None and self.used_count >= self.max_uses
    
class Cart(models.Model):
    # Owned by a user (authenticated) or a session key (guest) - guests no
    # longer get placeholder rows in auth_user.
    user = models.ForeignKey(User, verbose_name="User", on_delete=models.CASCADE, null=True, blank=True)
    session_key = models.CharField(max_length=64, null=True, blank=True, db_index=True, verbose_name="Guest Session Key")
    product = models.ForeignKey(Product, verbose_name="Product", on_delete=models.CASCADE)
    coupon = models.ForeignKey(Coupon, verbose_name="Coupon", on_delete=models.CASCADE, null=True, blank=True)
    size = models.CharField(max_length=50, null=True, blank=True, verbose_name="Size")
    quantity = models.PositiveIntegerField(default=1, verbose_name="Quantity")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created Date")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated Date")

    def __str__(self):
        return str(self.user) if self.user_id else f"guest:{self.session_key}"

    class Meta:
        indexes = [
            models.Index(fields=['user', 'updated_at']),
            models.Index(fields=['user', 'product']),
            models.Index(fields=['session_key', 'updated_at']),
        ]
 
    # Creating Model Property to calculate Quantity x Price
    @property
    def total_price(self):
        base_price_per_item = self.product.price
        effective_price_per_item = base_price_per_item

        if self.coupon and self.coupon.discount is not None and self.coupon.active:
            # Assuming coupon.discount is a percentage
            discount_percentage = Decimal(self.coupon.discount) / Decimal(100)
            discount_amount_per_item = base_price_per_item * discount_percentage
            effective_price_per_item = base_price_per_item - discount_amount_per_item
        return self.quantity * effective_price_per_item



STATUS_CHOICES = (
    ('Pending', 'Pending'),
    ('Accepted', 'Accepted'),
    ('Packed', 'Packed'),
    ('On The Way', 'On The Way'),
    ('Delivered', 'Delivered'),
    ('Cancelled', 'Cancelled')
)


def _new_claim_token():
    return secrets.token_urlsafe(24)


class OrderGroup(models.Model):
    """One checkout = one OrderGroup; each cart line is an Order row under it.

    The group carries the customer-facing order number, the contact/address
    snapshot taken at checkout (so later address edits never rewrite history),
    the delivery fee and totals, and the payment state. A guest reaches the
    confirmation page through `claim_token`.
    """

    PAYMENT_COD = "cod"
    PAYMENT_CHAPA = "chapa"
    PAYMENT_METHOD_CHOICES = (
        (PAYMENT_COD, "Cash on delivery"),
        (PAYMENT_CHAPA, "Paid online (Chapa)"),
    )
    PAYMENT_UNPAID = "unpaid"
    PAYMENT_PENDING = "pending"
    PAYMENT_PAID = "paid"
    PAYMENT_FAILED = "failed"
    PAYMENT_STATUS_CHOICES = (
        (PAYMENT_UNPAID, "Pay on delivery"),
        (PAYMENT_PENDING, "Awaiting online payment"),
        (PAYMENT_PAID, "Paid"),
        (PAYMENT_FAILED, "Payment failed"),
    )

    number = models.CharField(max_length=24, unique=True, db_index=True, verbose_name="Order Number")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_groups")
    session_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    claim_token = models.CharField(max_length=48, unique=True, default=_new_claim_token, editable=False)
    contact = models.JSONField(default=dict, blank=True, help_text="full_name/phone/email/city/address snapshot taken at checkout")
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    total = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    coupon_code = models.CharField(max_length=30, blank=True, default="")
    payment_method = models.CharField(max_length=12, choices=PAYMENT_METHOD_CHOICES, default=PAYMENT_COD)
    payment_status = models.CharField(max_length=12, choices=PAYMENT_STATUS_CHOICES, default=PAYMENT_UNPAID)
    payment_reference = models.CharField(max_length=80, blank=True, default="", db_index=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    purchase_tracked = models.BooleanField(default=False, help_text="GA4 purchase event already emitted for this order.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["session_key", "created_at"]),
        ]

    def __str__(self):
        return self.number

    @staticmethod
    def generate_number(when=None):
        """Human-quotable number: ZT-YYMMDD-XXXX (letters/digits, no ambiguity)."""
        when = when or timezone.now()
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        while True:
            suffix = "".join(secrets.choice(alphabet) for _ in range(4))
            candidate = f"ZT-{when.strftime('%y%m%d')}-{suffix}"
            if not OrderGroup.objects.filter(number=candidate).exists():
                return candidate

    @property
    def customer_name(self):
        return (self.contact or {}).get("full_name") or (self.user.get_full_name() if self.user_id else "") or "Guest"

    @property
    def customer_phone(self):
        return (self.contact or {}).get("phone") or (self.user.username if self.user_id else "")

    @property
    def customer_email(self):
        return (self.contact or {}).get("email") or (self.user.email if self.user_id else "")

    @property
    def customer_city(self):
        return (self.contact or {}).get("city", "")

    @property
    def customer_address(self):
        return (self.contact or {}).get("address", "")

    @property
    def customer_location(self):
        parts = [self.customer_address, self.customer_city]
        return ", ".join(part for part in parts if part)

    @property
    def is_paid_online(self):
        return self.payment_method == self.PAYMENT_CHAPA and self.payment_status == self.PAYMENT_PAID

    @property
    def status(self):
        """Roll-up of line statuses: the least advanced non-cancelled line."""
        from store.constants import ORDER_STATUS_SEQUENCE

        statuses = [line.status for line in self.lines.all()]
        if not statuses:
            return "Pending"
        live = [status for status in statuses if status != "Cancelled"]
        if not live:
            return "Cancelled"
        return min(live, key=lambda status: ORDER_STATUS_SEQUENCE.index(status) if status in ORDER_STATUS_SEQUENCE else 0)


class Order(models.Model):
    # user is null for guest checkouts; the delivery/contact details captured
    # at checkout live in guest_contact and the session is kept for tracing.
    user = models.ForeignKey(User, verbose_name="User", on_delete=models.CASCADE, null=True, blank=True)
    group = models.ForeignKey(OrderGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="lines", verbose_name="Order")
    session_key = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="Guest Session Key")
    guest_contact = models.JSONField(null=True, blank=True, verbose_name="Guest Contact", help_text="full_name/phone/city/address captured at guest checkout")
    product = models.ForeignKey(Product, verbose_name="Product", on_delete=models.CASCADE)
    size = models.CharField(max_length=50, null=True, blank=True, verbose_name="Size")
    quantity = models.PositiveIntegerField(verbose_name="Quantity")
    price_at_purchase = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Price at Purchase")
    line_total = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Line Total")
    ordered_date = models.DateTimeField(auto_now_add=True, verbose_name="Ordered Date")
    status = models.CharField(
        choices=STATUS_CHOICES,
        max_length=50,
        default="Pending"
        )
    staff_notes = models.TextField(blank=True, verbose_name="Staff Notes", help_text="Internal notes visible only to staff (address changes, delivery instructions, etc.)")
    stock_restored = models.BooleanField(default=False, help_text="Units were returned to inventory when this line was cancelled.")
    review_token = models.CharField(max_length=48, blank=True, default="", db_index=True, help_text="Tokenised review-invite link issued when the line is delivered.")
    review_invited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'ordered_date']),
            models.Index(fields=['product', 'ordered_date']),
            models.Index(fields=['status', 'ordered_date']),
        ]

    @property
    def order_number(self):
        return self.group.number if self.group_id else f"#{self.id}"

    @property
    def customer_name(self):
        if self.group_id and (self.group.contact or {}).get("full_name"):
            return self.group.contact["full_name"]
        if self.user_id:
            return self.user.get_full_name() or self.user.username
        if self.guest_contact:
            return self.guest_contact.get("full_name") or "Guest"
        return "Guest"

    @property
    def customer_phone(self):
        if self.group_id and (self.group.contact or {}).get("phone"):
            return self.group.contact["phone"]
        if self.guest_contact and self.guest_contact.get("phone"):
            return self.guest_contact["phone"]
        if self.user_id:
            return self.user.username
        return ""

    @property
    def customer_location(self):
        # Prefer the snapshot taken at checkout; only legacy rows without a
        # group fall back to the customer's current address book.
        if self.group_id and self.group.contact:
            return self.group.customer_location
        if self.guest_contact:
            parts = [self.guest_contact.get("address", ""), self.guest_contact.get("city", "")]
            return ", ".join(part for part in parts if part)
        if self.user_id:
            latest = self.user.address_set.last()
            if latest:
                return f"{latest.address}, {latest.city}"
        return ""

    def ensure_review_token(self):
        if not self.review_token:
            self.review_token = secrets.token_urlsafe(24)
            self.save(update_fields=["review_token"])
        return self.review_token


class AffiliateProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="affiliate_profile")
    code = models.SlugField(max_length=40, unique=True, db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["is_active", "created_at"]),
        ]

    def __str__(self):
        return f"{self.user.username} ({self.code})"

    @staticmethod
    def generate_unique_code(prefix="aff"):
        while True:
            candidate = f"{prefix}-{uuid.uuid4().hex[:10]}"
            if not AffiliateProfile.objects.filter(code=candidate).exists():
                return candidate


class AffiliateClick(models.Model):
    affiliate = models.ForeignKey(AffiliateProfile, on_delete=models.CASCADE, related_name="clicks")
    session_key = models.CharField(max_length=64, blank=True, null=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    user_agent = models.CharField(max_length=300, blank=True)
    landing_path = models.CharField(max_length=300, blank=True)
    converted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["affiliate", "created_at"]),
            models.Index(fields=["session_key", "created_at"]),
            models.Index(fields=["converted", "created_at"]),
        ]


COMMISSION_STATUS_CHOICES = (
    ("Pending", "Pending"),
    ("Paid", "Paid"),
    ("Cancelled", "Cancelled"),
)


class AffiliateCommission(models.Model):
    affiliate = models.ForeignKey(AffiliateProfile, on_delete=models.CASCADE, related_name="commissions")
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name="affiliate_commissions")
    customer = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="affiliate_purchases")
    rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("5.00"))
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=COMMISSION_STATUS_CHOICES, default="Pending")
    payout_reference = models.CharField(max_length=120, blank=True)
    payout_note = models.CharField(max_length=250, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["affiliate", "status", "created_at"]),
            models.Index(fields=["order", "created_at"]),
        ]


class TelegramBotOrder(models.Model):
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="telegram_orders")
    product_title = models.CharField(max_length=150)
    product_sku = models.CharField(max_length=255, blank=True)
    size = models.CharField(max_length=50, blank=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    estimated_total = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))

    customer_full_name = models.CharField(max_length=150)
    customer_phone = models.CharField(max_length=30)
    customer_city = models.CharField(max_length=150)
    customer_address = models.CharField(max_length=255)

    telegram_chat_id = models.CharField(max_length=40, db_index=True)
    telegram_username = models.CharField(max_length=150, blank=True)

    status = models.CharField(choices=STATUS_CHOICES, max_length=50, default="Pending")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["telegram_chat_id", "created_at"]),
        ]

    def __str__(self):
        return f"TG-{self.id} {self.product_title} ({self.customer_full_name})"


class ProductEvent(models.Model):
    """First-party behavioral signal (view / add-to-cart / purchase).

    Feeds co-purchase recommendations today and any future personalization.
    Old rows are purged by the task drain after EVENT_RETENTION_DAYS.
    """

    EVENT_VIEW = "view"
    EVENT_ADD_TO_CART = "add_to_cart"
    EVENT_PURCHASE = "purchase"
    EVENT_CHOICES = (
        (EVENT_VIEW, "Viewed"),
        (EVENT_ADD_TO_CART, "Added to cart"),
        (EVENT_PURCHASE, "Purchased"),
    )

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="events")
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name="product_events")
    session_key = models.CharField(max_length=64, blank=True, default="")
    event_type = models.CharField(max_length=20, choices=EVENT_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["product", "event_type", "created_at"]),
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["session_key", "created_at"]),
            models.Index(fields=["created_at"]),
        ]

    def __str__(self):
        return f"{self.event_type} p{self.product_id}"

    @classmethod
    def log(cls, event_type, product, request=None, user=None, session_key=""):
        """Best-effort logging: analytics must never break a storefront request."""
        if is_crawler(request):
            # Crawlers are not shoppers, and the write would wake the database.
            return
        try:
            if request is not None:
                if request.user.is_authenticated:
                    user = request.user
                session_key = session_key or (request.session.session_key or "")
            cls.objects.create(
                product=product,
                user=user if (user and getattr(user, "is_authenticated", True)) else None,
                session_key=session_key,
                event_type=event_type,
            )
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).warning("ProductEvent logging failed.", exc_info=True)


class TelegramLink(models.Model):
    """A customer's opt-in to Telegram notifications from the customer bot.

    Created with a deep-link token when the storefront offers "get updates on
    Telegram"; the webhook fills in chat_id when the customer taps /start with
    that token. Owned by a user (logged in) or a session key (guest).
    """

    user = models.OneToOneField(User, on_delete=models.CASCADE, null=True, blank=True, related_name="telegram_link")
    session_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    token = models.CharField(max_length=48, unique=True, db_index=True)
    chat_id = models.CharField(max_length=40, blank=True, default="", db_index=True)
    telegram_username = models.CharField(max_length=150, blank=True, default="")
    linked_at = models.DateTimeField(null=True, blank=True)
    last_abandoned_nudge_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["chat_id", "updated_at"]),
        ]

    def __str__(self):
        owner = self.user or f"guest:{self.session_key}"
        return f"Telegram link for {owner} ({'linked' if self.is_linked else 'pending'})"

    @property
    def is_linked(self):
        return bool(self.chat_id)

    @classmethod
    def for_owner(cls, user=None, session_key=""):
        """Fetch-or-create the link row for a user or guest session."""
        if user is not None and user.is_authenticated:
            link = cls.objects.filter(user=user).first()
            if link is None:
                link = cls.objects.create(user=user, token=uuid.uuid4().hex)
            return link
        if session_key:
            link = cls.objects.filter(user=None, session_key=session_key).first()
            if link is None:
                link = cls.objects.create(session_key=session_key, token=uuid.uuid4().hex)
            return link
        return None

    @classmethod
    def linked_chat_id_for(cls, user_id=None, session_key=""):
        row = None
        if user_id:
            row = cls.objects.filter(user_id=user_id).exclude(chat_id="").first()
        if row is None and session_key:
            row = cls.objects.filter(user=None, session_key=session_key).exclude(chat_id="").first()
        return row.chat_id if row else ""


class BackgroundTask(models.Model):
    """Outbox row for work that must not block a user-facing request.

    Drained by `manage.py run_tasks` (always-on hosting) or the
    `POST /internal/run-tasks/` trigger (serverless cron).
    """

    TYPE_TELEGRAM_PRODUCT_POST = "telegram_product_post"
    TYPE_TELEGRAM_ORDER_NOTIFY = "telegram_order_notify"
    TYPE_TELEGRAM_SIGNUP_NOTIFY = "telegram_signup_notify"
    TYPE_AI_ENRICH_DRAFT = "ai_enrich_draft"
    TYPE_CUSTOMER_ORDER_CONFIRM = "customer_order_confirm"
    TYPE_CUSTOMER_ORDER_STATUS = "customer_order_status"
    TYPE_CUSTOMER_RESTOCK_NOTIFY = "customer_restock_notify"
    TYPE_CUSTOMER_ABANDONED_CART = "customer_abandoned_cart"
    TYPE_CUSTOMER_BROADCAST = "customer_broadcast"
    TYPE_WISHLIST_SALE_NOTIFY = "wishlist_sale_notify"
    TYPE_CUSTOMER_ORDER_MESSAGES = "customer_order_messages"
    TYPE_CUSTOMER_REVIEW_INVITE = "customer_review_invite"
    TASK_TYPE_CHOICES = (
        (TYPE_TELEGRAM_PRODUCT_POST, "Telegram product post"),
        (TYPE_TELEGRAM_ORDER_NOTIFY, "Telegram order notification"),
        (TYPE_TELEGRAM_SIGNUP_NOTIFY, "Telegram signup notification"),
        (TYPE_AI_ENRICH_DRAFT, "AI draft enrichment"),
        (TYPE_CUSTOMER_ORDER_CONFIRM, "Customer order confirmation"),
        (TYPE_CUSTOMER_ORDER_STATUS, "Customer order status update"),
        (TYPE_CUSTOMER_RESTOCK_NOTIFY, "Customer restock alert"),
        (TYPE_CUSTOMER_ABANDONED_CART, "Customer abandoned-cart nudge"),
        (TYPE_CUSTOMER_BROADCAST, "Customer broadcast message"),
        (TYPE_WISHLIST_SALE_NOTIFY, "Wishlist sale alert"),
        (TYPE_CUSTOMER_ORDER_MESSAGES, "Customer order SMS/email"),
        (TYPE_CUSTOMER_REVIEW_INVITE, "Customer review invite"),
    )

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_DONE = "done"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = (
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_DONE, "Done"),
        (STATUS_FAILED, "Failed"),
    )

    task_type = models.CharField(max_length=40, choices=TASK_TYPE_CHOICES)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    run_after = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["status", "run_after"]),
            models.Index(fields=["task_type", "status"]),
        ]

    def __str__(self):
        return f"{self.task_type} #{self.pk} ({self.status})"


class SearchLog(models.Model):
    """What shoppers type into search, and whether it found anything.

    Zero-result terms are the cheapest merchandising signal there is: they
    name products people wanted and could not find.
    """

    term = models.CharField(max_length=120, db_index=True)
    normalized_term = models.CharField(max_length=120, db_index=True)
    result_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.term} ({self.result_count})"

    @classmethod
    def log(cls, term, result_count, request=None):
        if is_crawler(request):
            return None
        cleaned = " ".join(str(term or "").split())[:120]
        if len(cleaned) < 2:
            return None
        try:
            return cls.objects.create(term=cleaned, normalized_term=cleaned.casefold(), result_count=max(0, int(result_count)))
        except Exception:  # noqa: BLE001 - analytics must never break search
            import logging

            logging.getLogger(__name__).warning("SearchLog write failed.", exc_info=True)
            return None


class TelegramConversationState(models.Model):
    """Persisted state for the multi-step Telegram order conversation.

    The bot runs on serverless/multi-process hosting where an in-memory cache
    is not shared between requests, so the conversation state must live in the
    database to survive between webhook updates.
    """

    chat_id = models.CharField(max_length=40, unique=True, db_index=True)
    state = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Telegram conversation state"
        verbose_name_plural = "Telegram conversation states"

    def __str__(self):
        return f"State for chat {self.chat_id}"


class TelegramBotAdmin(models.Model):
    """Someone allowed to work the admin bot's supplier review flow.

    The owner (TELEGRAM_OWNER_USER_ID, falling back to the private
    TELEGRAM_ALERT_CHAT_ID) gets a row automatically and can never be
    removed through the bot; everyone else asks with /start and waits for
    the owner's approval.
    """

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_DENIED = "denied"
    STATUS_REMOVED = "removed"
    STATUS_CHOICES = (
        (STATUS_PENDING, "Waiting for approval"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_DENIED, "Denied"),
        (STATUS_REMOVED, "Removed"),
    )

    telegram_user_id = models.BigIntegerField(unique=True)
    username = models.CharField(max_length=64, blank=True)
    full_name = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    # What the admin's next message means (a new price, pictures for an
    # item...). Expires so a forgotten prompt never swallows a later message.
    pending_action = models.JSONField(default=dict, blank=True)
    pending_action_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Telegram bot admin"
        verbose_name_plural = "Telegram bot admins"
        ordering = ("created_at",)

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        return self.full_name or (f"@{self.username}" if self.username else str(self.telegram_user_id))


class SupplierChannel(models.Model):
    """A supplier's public Telegram channel, scraped daily via t.me/s/<username>."""

    username = models.CharField(max_length=64, unique=True, help_text="Public channel username, without the @.")
    title = models.CharField(max_length=120, blank=True)
    sku_prefix = models.CharField(
        max_length=8,
        help_text="Starts the SKU of every product imported from this channel (ADT gives ADT-3047).",
    )
    is_active = models.BooleanField(default=True)
    scrape_since = models.DateField(help_text="Posts older than this are never imported.")
    last_message_id = models.PositiveIntegerField(default=0, help_text="Newest post already scraped.")
    last_scraped_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=250, blank=True)
    # Pricing: supplier price + delivery cover + max(min profit, markup %),
    # rounded up to the next multiple of round_to.
    delivery_cover = models.PositiveIntegerField(default=500, help_text="ETB added to every price to cover delivery.")
    markup_percent = models.PositiveSmallIntegerField(default=25, help_text="Profit as a % of the supplier price.")
    min_profit = models.PositiveIntegerField(default=300, help_text="Profit floor in ETB.")
    round_to = models.PositiveIntegerField(default=100, help_text="Round the final price up to a multiple of this.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("username",)

    def __str__(self):
        return self.title or self.username


class SupplierPost(models.Model):
    """One listing from a supplier channel (an album, or split posts merged)."""

    STATUS_NEW = "new"
    STATUS_SENT = "sent"
    STATUS_LISTED = "listed"
    STATUS_DONE = "done"
    STATUS_MANUAL = "manual"
    STATUS_SKIPPED = "skipped"
    STATUS_EXPIRED = "expired"
    STATUS_FAILED = "failed"
    STATUS_ON_SITE = "on_site"
    STATUS_CHOICES = (
        (STATUS_NEW, "New - not sent yet"),
        (STATUS_SENT, "Sent - waiting for a layout"),
        (STATUS_LISTED, "Listed - waiting for pictures"),
        (STATUS_DONE, "Done"),
        (STATUS_MANUAL, "Moved to the dashboard"),
        (STATUS_SKIPPED, "Skipped"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_FAILED, "Failed - retried next run"),
        (STATUS_ON_SITE, "Already on the site (added by hand)"),
    )
    OPEN_STATUSES = (STATUS_NEW, STATUS_SENT, STATUS_LISTED, STATUS_FAILED)
    # A repost of a post in one of these is ignored; after a skip or an
    # expiry a repost counts as a restock and comes back for review.
    REPOST_BLOCKING_STATUSES = OPEN_STATUSES + (STATUS_DONE, STATUS_MANUAL, STATUS_ON_SITE)

    LAYOUT_SINGLE = "single"
    LAYOUT_COLOURS = "colours"
    LAYOUT_SEPARATE = "separate"
    LAYOUT_CHOICES = (
        (LAYOUT_SINGLE, "One product, several shots"),
        (LAYOUT_COLOURS, "Colour variants"),
        (LAYOUT_SEPARATE, "Separate products"),
    )

    channel = models.ForeignKey(SupplierChannel, on_delete=models.CASCADE, related_name="posts")
    message_id = models.PositiveIntegerField()
    message_ids = models.JSONField(default=list, blank=True)
    posted_at = models.DateTimeField()
    caption = models.TextField(blank=True)
    caption_hash = models.CharField(max_length=64, blank=True, db_index=True)
    # Fingerprint of the first photo; reposts reuse the same photo.
    photo_hash = models.CharField(max_length=32, blank=True)
    photo_urls = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_NEW)
    analysis = models.JSONField(default=dict, blank=True)
    layout = models.CharField(max_length=10, choices=LAYOUT_CHOICES, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=250, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(
        TelegramBotAdmin, on_delete=models.SET_NULL, null=True, blank=True, related_name="handled_posts"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-posted_at",)
        constraints = [
            models.UniqueConstraint(fields=["channel", "message_id"], name="unique_supplier_post_message"),
        ]
        indexes = [
            models.Index(fields=["status", "posted_at"]),
        ]

    def __str__(self):
        return f"{self.channel.username}/{self.message_id}"

    @property
    def source_url(self):
        return f"https://t.me/{self.channel.username}/{self.message_id}"


class SupplierPostPhoto(models.Model):
    """A supplier photo. Kept on Telegram (file_id), never in our media storage."""

    post = models.ForeignKey(SupplierPost, on_delete=models.CASCADE, related_name="photos")
    position = models.PositiveSmallIntegerField()
    source_url = models.URLField(max_length=1000)
    telegram_file_id = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("position",)
        constraints = [
            models.UniqueConstraint(fields=["post", "position"], name="unique_supplier_post_photo_position"),
        ]


class SupplierItem(models.Model):
    """One product-to-be from a supplier post, waiting for an admin's pictures.

    The Product row is only created when the pictures arrive, so nothing
    half-finished ever sits in the catalog.
    """

    STATUS_PENDING = "pending"
    STATUS_PUBLISHED = "published"
    STATUS_UNPUBLISHED = "unpublished"
    STATUS_SKIPPED = "skipped"
    STATUS_EXPIRED = "expired"
    STATUS_CHOICES = (
        (STATUS_PENDING, "Waiting for pictures"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_UNPUBLISHED, "Unpublished"),
        (STATUS_SKIPPED, "Skipped"),
        (STATUS_EXPIRED, "Expired"),
    )
    CLOSED_STATUSES = (STATUS_SKIPPED, STATUS_EXPIRED)

    post = models.ForeignKey(SupplierPost, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveSmallIntegerField()
    # Items sharing a non-empty key are linked as colours of one garment.
    group_key = models.CharField(max_length=60, blank=True)
    title = models.CharField(max_length=150)
    color = models.CharField(max_length=80, blank=True)
    sizes = models.CharField(max_length=200, blank=True, help_text="Comma-separated.")
    supplier_price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True)
    # Shopper copy from Gemini: descriptions, material, fit/care notes, SEO
    # title/description, alt text and product type.
    copy = models.JSONField(default=dict, blank=True)
    photo_positions = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    claimed_by = models.ForeignKey(
        TelegramBotAdmin, on_delete=models.SET_NULL, null=True, blank=True, related_name="claimed_items"
    )
    claimed_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        TelegramBotAdmin, on_delete=models.SET_NULL, null=True, blank=True, related_name="published_items"
    )
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="supplier_items"
    )
    # Sent straight to the Facebook Marketplace queue with the supplier's own
    # photos (store.services.marketplace), skipping the website.
    marketplace_at = models.DateTimeField(null=True, blank=True)
    marketplace_removed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def on_marketplace(self):
        return bool(self.marketplace_at and not self.marketplace_removed_at)

    class Meta:
        ordering = ("post", "position")
        constraints = [
            models.UniqueConstraint(fields=["post", "position"], name="unique_supplier_item_position"),
        ]

    def __str__(self):
        return f"{self.title} ({self.color})" if self.color else self.title


class SupplierItemUpload(models.Model):
    """A picture an admin sent for an item; the lowest message id is the cover."""

    item = models.ForeignKey(SupplierItem, on_delete=models.CASCADE, related_name="uploads")
    telegram_message_id = models.BigIntegerField()
    # Telegram retries slow webhooks; the same file must never attach twice.
    file_unique_id = models.CharField(max_length=128, unique=True)
    image = models.ImageField(upload_to="product-images")
    attached = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("telegram_message_id",)


class TelegramBotMessage(models.Model):
    """Where the admin bot sent each review message, per admin chat.

    Lets replies find their item, and lets a claim or publish update every
    admin's copy of the same card.
    """

    KIND_POST_PHOTO = "post_photo"
    KIND_POST = "post"
    KIND_ITEM = "item"
    KIND_PROMPT = "prompt"
    KIND_CHOICES = (
        (KIND_POST_PHOTO, "Supplier photo"),
        (KIND_POST, "Post summary"),
        (KIND_ITEM, "Item card"),
        (KIND_PROMPT, "Reply prompt"),
    )

    chat_id = models.BigIntegerField()
    message_id = models.BigIntegerField()
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    post = models.ForeignKey(SupplierPost, on_delete=models.CASCADE, null=True, blank=True, related_name="bot_messages")
    item = models.ForeignKey(SupplierItem, on_delete=models.CASCADE, null=True, blank=True, related_name="bot_messages")
    photo_position = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["chat_id", "message_id"], name="unique_telegram_bot_message"),
        ]
