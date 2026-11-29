
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Driver, Organization, pointLog
from accounts.bulk_import import (
    apply_weekly_points, weekly_reward_reason, ImportRowError
)


class Command(BaseCommand):
    help = "Award weekly performance points to eligible drivers."

    def add_arguments(self, parser):
        parser.add_argument("--organization", type=int, required=True)
        parser.add_argument("--amount", type=int, required=True)
        parser.add_argument("--eligible-usernames", nargs="+", required=True)
        parser.add_argument("--week")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        organization = Organization.objects.filter(
            id=options["organization"],
            is_active=True
        ).first()

        if organization is None:
            raise CommandError("Active organization not found.")

        amount = options["amount"]

        if not 0 < amount <= 100000:
            raise CommandError("Invalid points amount.")

        week = options["week"] or date.today().strftime("%G-W%V")

        try:
            if len(week) != 8 or week[4:6] != "-W":
                raise ValueError

            date.fromisocalendar(
                int(week[:4]),
                int(week[6:]),
                1
            )

        except ValueError:
            raise CommandError("Use YYYY-Www for the week.")

        reason = weekly_reward_reason(week)

        for username in set(options["eligible_usernames"]):
            with transaction.atomic():
                driver = Driver.objects.select_for_update().filter(
                    user__username=username,
                    user__is_active=True
                ).first()

                if driver is None or not driver.memberships.filter(
                    organization=organization
                ).exists():
                    self.stdout.write(f"Invalid driver: {username}")
                    continue

                try:
                    awarded = apply_weekly_points(
                        driver,
                        organization,
                        amount,
                        reason,
                        dry_run=options["dry_run"]
                    )
                except ImportRowError as exc:
                    self.stdout.write(str(exc))
                    continue

                if not awarded:
                    self.stdout.write(f"Already rewarded: {username}")
                    continue

                if options["dry_run"]:
                    self.stdout.write(
                        f"DRY RUN: {username} receives {amount} points"
                    )
                    continue

                self.stdout.write(
                    self.style.SUCCESS(
                        f"Awarded {amount} points to {username}"
                    )
                )
