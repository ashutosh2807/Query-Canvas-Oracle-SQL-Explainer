"""Import accounts from the original JSON account store."""

import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from querycanvas.hashers import LegacyPBKDF2PasswordHasher


class Command(BaseCommand):
    help = "Import accounts and roles from the previous QueryCanvas users.json."
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument(
            "path",
            nargs="?",
            default=Path(settings.BASE_DIR) / "users.json",
            type=Path,
            help="Path to the legacy account JSON file.",
        )

    def handle(self, *args, **options):
        path = Path(options["path"])
        try:
            records = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"Could not read legacy account file {path}: {exc}") from exc
        if not isinstance(records, dict):
            raise CommandError("The legacy account file must contain an object keyed by username.")

        user_model = get_user_model()
        manager = user_model._default_manager
        username_limit = user_model._meta.get_field(user_model.USERNAME_FIELD).max_length
        imported = skipped = unmatched_permissions = 0

        with transaction.atomic():
            for index, (username, record) in enumerate(records.items(), start=1):
                if not username or len(username) > username_limit or not isinstance(record, dict):
                    raise CommandError(f"Legacy account {index} has an invalid username or record.")

                staff = record.get("is_staff", False)
                superuser = record.get("is_superuser", False)
                permissions = record.get("permissions", [])
                if (
                    not isinstance(staff, bool)
                    or not isinstance(superuser, bool)
                    or not isinstance(permissions, list)
                    or not all(isinstance(permission, str) for permission in permissions)
                ):
                    raise CommandError(f"Legacy account {index} has invalid roles or permissions.")
                try:
                    password = LegacyPBKDF2PasswordHasher.from_legacy_hash(record.get("password"))
                except ValueError as exc:
                    raise CommandError(f"Legacy account {index} has an invalid password hash.") from exc

                user, created = manager.get_or_create(
                    **{user_model.USERNAME_FIELD: username},
                    defaults={"password": password, "is_staff": staff, "is_superuser": superuser},
                )
                if not created:
                    skipped += 1
                    continue
                imported += 1

                for permission in set(permissions):
                    app_label, _, codename = permission.partition(".")
                    matches = list(Permission.objects.filter(
                        content_type__app_label=app_label, codename=codename
                    )[:2])
                    if len(matches) == 1:
                        user.user_permissions.add(matches[0])
                    else:
                        unmatched_permissions += 1

        self.stdout.write(self.style.SUCCESS(f"Imported {imported} accounts. Skipped {skipped} existing accounts."))
        if unmatched_permissions:
            self.stderr.write(self.style.WARNING(
                f"{unmatched_permissions} legacy permissions did not match a unique Django permission."
            ))
