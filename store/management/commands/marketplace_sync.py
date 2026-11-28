"""Talk to the Facebook Marketplace lister queue by hand.

    python manage.py marketplace_sync --status
    python manage.py marketplace_sync --snapshot           # resync every live product
    python manage.py marketplace_sync --backfill 101 98    # queue older products on purpose
    python manage.py marketplace_sync --backfill-recent 10 # queue the 10 newest live products
"""
from django.core.management.base import BaseCommand, CommandError

from store.services import marketplace


class Command(BaseCommand):
    help = "Sync products with the Facebook Marketplace lister queue."

    def add_arguments(self, parser):
        parser.add_argument("--status", action="store_true", help="Show queue counts.")
        parser.add_argument("--snapshot", action="store_true", help="Send every live product.")
        parser.add_argument("--backfill", nargs="+", type=int, metavar="ID", help="Queue these product ids.")
        parser.add_argument("--backfill-recent", type=int, metavar="N", help="Queue the N newest live products.")
        parser.add_argument(
            "--supplier-backfill",
            action="store_true",
            help="Queue every reviewed supplier post nobody acted on yet (Gemini's layout, supplier photos).",
        )

    def handle(self, *args, **options):
        if not marketplace.is_enabled():
            raise CommandError("MARKETPLACE_SYNC_URL and MARKETPLACE_SYNC_SECRET must both be set.")
        if not any(options[key] for key in ("status", "snapshot", "backfill", "backfill_recent", "supplier_backfill")):
            raise CommandError("Pass --status, --snapshot, --backfill, --backfill-recent or --supplier-backfill.")

        if options["supplier_backfill"]:
            from store.services.supplier_intake import IntakeError

            posts, items = 0, 0
            for post in marketplace.open_supplier_posts():
                try:
                    queued, problems = marketplace.queue_supplier_post(post)
                except IntakeError as exc:
                    self.stdout.write(f"  {post}: skipped ({exc})")
                    continue
                posts += 1
                items += queued
                for problem in problems:
                    self.stdout.write(f"  {post}: not queued - {problem}")
            self.stdout.write(f"Supplier backfill: {items} item(s) from {posts} post(s) queued.")

        if options["snapshot"]:
            reply = marketplace.send_snapshot()
            if not reply:
                raise CommandError("Snapshot failed; see the log above.")
            self.stdout.write(
                f"Snapshot sent: {reply.get('received')} live, {reply.get('queued')} newly queued, "
                f"{reply.get('gone')} retired{' (first sync: baseline only)' if reply.get('baseline') else ''}."
            )

        ids = list(options["backfill"] or [])
        if options["backfill_recent"]:
            recent = marketplace.live_products_queryset().order_by("-created_at")[: options["backfill_recent"]]
            ids += [product.pk for product in recent]
        if ids:
            reply = marketplace.backfill(ids)
            if not reply:
                raise CommandError("Backfill failed; see the log above.")
            for result in reply.get("results", []):
                self.stdout.write(f"  product {result.get('productId')}: {result.get('action')}")

        if options["status"]:
            stats = marketplace.queue_status()
            if stats is None:
                raise CommandError("Could not reach the queue.")
            for key, value in stats.items():
                self.stdout.write(f"  {key}: {value}")
