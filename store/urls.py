from django.conf.urls.i18n import set_language
from django.contrib.auth import views as auth_views
from django.contrib.sitemaps.views import sitemap
from django.urls import path, re_path

from store.forms import PasswordChangeForm, PasswordResetForm, SetPasswordForm
from store.sitemaps import SITEMAPS

from . import dashboard_views, digest, tasks, views


app_name = 'store'


urlpatterns = [
    path('dashboard/', dashboard_views.dashboard_home, name="dashboard-home"),
    path('dashboard/ai-queue/', dashboard_views.dashboard_ai_queue, name="dashboard-ai-queue"),
    path('dashboard/orders/', dashboard_views.dashboard_orders, name="dashboard-orders"),
    path('dashboard/telegram-orders/', dashboard_views.dashboard_telegram_orders, name="dashboard-telegram-orders"),
    path('dashboard/telegram-audience/', dashboard_views.dashboard_telegram_audience, name="dashboard-telegram-audience"),
    path('dashboard/products/', dashboard_views.dashboard_products, name="dashboard-products"),
    path('dashboard/products/new/', dashboard_views.dashboard_product_edit, name="dashboard-product-create"),
    path('dashboard/products/<int:product_id>/', dashboard_views.dashboard_product_edit, name="dashboard-product-edit"),
    path('dashboard/products/<int:product_id>/colours/new/', dashboard_views.dashboard_product_add_color, name="dashboard-product-add-color"),
    path('dashboard/products/<int:product_id>/colours/', dashboard_views.dashboard_product_colors, name="dashboard-product-colors"),
    path('dashboard/ai-drafts/<int:draft_id>/process/', dashboard_views.dashboard_ai_draft_process, name="dashboard-ai-draft-process"),
    path('dashboard/ai-drafts/<int:draft_id>/status/', dashboard_views.dashboard_ai_draft_status, name="dashboard-ai-draft-status"),
    path('dashboard/ai-drafts/<int:draft_id>/manual-review/', dashboard_views.dashboard_ai_draft_manual_review, name="dashboard-ai-draft-manual-review"),
    path('dashboard/ai-drafts/<int:draft_id>/publish/', dashboard_views.dashboard_ai_draft_publish, name="dashboard-ai-draft-publish"),
    path('dashboard/ai-drafts/<int:draft_id>/generated-images/', dashboard_views.dashboard_ai_draft_generated_images, name="dashboard-ai-draft-generated-images"),
    path('dashboard/tasks/', dashboard_views.dashboard_tasks, name="dashboard-tasks"),
    path('dashboard/tasks/<int:task_id>/retry/', dashboard_views.dashboard_task_retry, name="dashboard-task-retry"),
    path('internal/run-tasks/', tasks.run_tasks_endpoint, name="run-tasks"),
    # Dayven daily digest (read-only, Bearer DIGEST_TOKEN). The contract path has
    # no trailing slash; accept both so neither form redirects.
    re_path(r'^internal/digest/?$', digest.digest_endpoint, name="digest"),
    path('', views.home, name="home"),

    # Crawlers, feeds, language
    path('robots.txt', views.robots_txt, name="robots"),
    path('sitemap.xml', sitemap, {'sitemaps': SITEMAPS}, name="sitemap"),
    path('feeds/google-merchant.xml', views.google_merchant_feed, name="merchant-feed"),
    path('i18n/setlang/', set_language, name="set-language"),

    # Cart and checkout
    path('add-to-cart/', views.add_to_cart, name="add-to-cart"),
    path('wishlist/<int:product_id>/', views.toggle_wishlist, name="toggle-wishlist"),
    path('add-coupon/', views.AddCoupon.as_view(), name="add-coupon"),
    path('remove-cart/<int:cart_id>/', views.remove_cart, name="remove-cart"),
    path('plus-cart/<int:cart_id>/', views.plus_cart, name="plus-cart"),
    path('minus-cart/<int:cart_id>/', views.minus_cart, name="minus-cart"),
    path('cart/', views.cart, name="cart"),
    path('checkout/', views.checkout, name="checkout"),
    path('orders/', views.orders, name="orders"),
    path('orders/confirmation/<str:token>/', views.order_confirmation, name="order-confirmation"),
    path('orders/<int:order_id>/cancel/', views.cancel_order, name="cancel-order"),
    path('review/<str:token>/', views.review_invite, name="review-invite"),
    path('payments/chapa/return/', views.chapa_return, name="chapa-return"),
    path('payments/chapa/webhook/', views.chapa_webhook, name="chapa-webhook"),

    path("search/", views.search_view, name="search"),
    path("search/suggestions/", views.search_suggestions, name="search-suggestions"),
    path('products/', views.products, name="all-products"),
    path('sale/', views.sale_products, name="sale-products"),
    path('sw.js', views.service_worker, name="service-worker"),
    path('offline/', views.offline, name="offline"),
    path('brands/', views.all_brands, name="all-brands"),
    path('brand/<slug:slug>/', views.brand_products, name="brand-products"),
    path('product/test/', views.test, name="test"),
    path('about/', views.about, name="about"),
    path('contact/', views.contact, name="contact"),
    path('delivery-returns/', views.delivery_returns, name="delivery-returns"),
    path('privacy/', views.privacy, name="privacy"),
    path('terms/', views.terms, name="terms"),
    path('faq/', views.faq, name="faq"),

    # Products
    path('product/<slug:slug>/', views.detail, name="product-detail"),
    path('product/<slug:slug>/review/', views.submit_review, name="submit-review"),
    path('product/<slug:slug>/restock/', views.request_restock, name="request-restock"),
    path('categories/', views.all_categories, name="all-categories"),

    path('shop/', views.shop, name="shop"),

    # Authentication
    path('accounts/register/', views.RegistrationView.as_view(), name="register"),
    path('accounts/login/', views.RateLimitedLoginView.as_view(), name="login"),
    path('accounts/profile/', views.profile, name="profile"),
    path('accounts/affiliate/', views.affiliate_dashboard, name="affiliate-dashboard"),
    path('accounts/add-address/', views.AddressView.as_view(), name="add-address"),
    path('accounts/remove-address/<int:id>/', views.remove_address, name="remove-address"),
    path('accounts/logout/', auth_views.LogoutView.as_view(next_page='store:login'), name="logout"),

    path('accounts/password-change/', auth_views.PasswordChangeView.as_view(template_name='account/password_change.html', form_class=PasswordChangeForm, success_url='/accounts/password-change-done/'), name="password-change"),
    path('accounts/password-change-done/', auth_views.PasswordChangeDoneView.as_view(template_name='account/password_change_done.html'), name="password-change-done"),

    path('accounts/password-reset/', auth_views.PasswordResetView.as_view(template_name='account/password_reset.html', form_class=PasswordResetForm, success_url='/accounts/password-reset/done/'), name="password-reset"),
    path('accounts/password-reset/done/', auth_views.PasswordResetDoneView.as_view(template_name='account/password_reset_done.html'), name="password_reset_done"),
    path('accounts/password-reset-confirm/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(template_name='account/password_reset_confirm.html', form_class=SetPasswordForm, success_url='/accounts/password-reset-complete/'), name="password_reset_confirm"),
    path('accounts/password-reset-complete/', auth_views.PasswordResetCompleteView.as_view(template_name='account/password_reset_complete.html'), name="password_reset_complete"),

    # Affiliate links
    path('ref/<slug:code>/', views.track_affiliate_link, name='affiliate-track'),

    # Telegram bot webhooks. Optional trailing slash so registrations with either
    # form keep working (Telegram POSTs are not safely re-sent through redirects).
    re_path(r'^telegram/customer-webhook/?$', views.customer_telegram_webhook, name='telegram-customer-webhook'),
    re_path(r'^telegram/admin-webhook/?$', views.admin_telegram_webhook, name='telegram-admin-webhook'),
    re_path(r'^telegram/webhook/?$', views.telegram_webhook, name='telegram-webhook'),

    # Collection pages live at the root; keep this last so every named route above wins.
    path('<slug:slug>/', views.category_products, name="category-products"),
]
