"""Platform support: stop someone signing in (or let them sign in again), e.g. when a school's VET Coordinator
leaves and can't do it themselves. Pair it with `invite_user --role editor` to appoint the replacement.

  python manage.py set_user_active --email old.coordinator@school.vic.edu.au --off --reason "Left the school"

The change is written to that school's change log, marked as made by platform support."""
from django.core.management.base import BaseCommand, CommandError
from core.management.audited import AuditedCommand

from core.models import AuditLog, User
from core.tenancy import use_school


class Command(AuditedCommand):
    help = "Deactivate or reactivate a user, with a reason recorded in their school's change log."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--off", action="store_true", help="stop them signing in")
        group.add_argument("--on", action="store_true", help="let them sign in again")
        parser.add_argument("--reason", required=True)

    def handle(self, *args, **o):
        user = User.objects.filter(email__iexact=o["email"].strip()).first()
        if user is None or user.school_id is None:
            raise CommandError("No school user with that email.")
        if not o["reason"].strip():
            raise CommandError("A reason is required.")
        turn_on = bool(o["on"])
        if not turn_on and user.role == User.EDITOR and user.is_active:
            others = User.objects.filter(school=user.school, role=User.EDITOR, is_active=True).exclude(pk=user.pk)
            if not others.exists():
                self.stdout.write(self.style.WARNING(
                    "Note: this is the school's only active VET Coordinator. Invite a replacement with "
                    "invite_user --role editor so someone can manage staff."))
        old = "Active" if user.is_active else "Deactivated"
        user.is_active = turn_on
        user.save(update_fields=["is_active"])
        new = "Active" if user.is_active else "Deactivated"
        with use_school(user.school):
            AuditLog.objects.create(
                user=None, school=user.school, action="update", model="staff access", object_id=str(user.pk),
                summary=f"{user.email} (by platform support)", reason=o["reason"].strip()[:300],
                changes=[{"field": "Status", "old": old, "new": new}] if old != new else [])
        self.stdout.write(self.style.SUCCESS(f"{user.email}: {new}"))
