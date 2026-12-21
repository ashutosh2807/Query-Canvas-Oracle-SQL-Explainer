"""Audit Drive in bounded batches. Repair only missing copies, never replace existing data."""

from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from drive.models import Entry, FileVersion, Kind
from drive.recovery import InvalidCopy, audit_blob
from drive.services import blob_path


class Command(BaseCommand):
    help = "Verify Drive contents and recovery copies against each other and the saved file sizes."

    def add_arguments(self, parser):
        parser.add_argument("--protect-existing", action="store_true",
                            help="Create missing recovery copies from trusted existing Drive files.")
        parser.add_argument("--repair", action="store_true",
                            help="Restore missing files from verified recovery copies.")
        parser.add_argument("--current-only", action="store_true", help="Skip archived versions.")

    def handle(self, *args, **options):
        groups = [("current", Entry.objects.exclude(kind=Kind.FOLDER))]
        if not options["current_only"]:
            groups.append(("archived", FileVersion.objects.filter(archived_at__isnull=False)))
        failures = 0
        for label, rows in groups:
            counts = Counter()
            for blob_id, size in rows.values_list("blob_id", "size").iterator(chunk_size=256):
                try:
                    result = audit_blob(blob_id, blob_path(blob_id), size,
                                        seed=options["protect_existing"], repair=options["repair"])
                except (OSError, InvalidCopy) as exc:
                    counts["failed"] += 1
                    failures += 1
                    self.stderr.write(f"{label} {blob_id}  {exc}")
                else:
                    counts[result] += 1
            self.stdout.write(f'{label}  {sum(counts.values())} checked, {counts["verified"]} verified, '
                              f'{counts["protected"]} protected, {counts["restored"]} restored, {counts["failed"]} failed')
        if failures:
            raise CommandError(f"Drive integrity check found {failures} unresolved file(s).")
