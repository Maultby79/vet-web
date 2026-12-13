"""Empty a school's records so a backup can be loaded back in. Keeps the school, its people and their sign-ins, the
features it switched on, and its change log.

  python manage.py reset_school_data --school "Some College" --reason "Testing restore"
        (preview only: shows what would be removed)
  python manage.py reset_school_data --school "Some College" --reason "Testing restore" --confirm-name "Some College" --yes

Make a backup first (Back up my data on the dashboard) and check you have the password. There is no undo."""
from django.core.management.base import CommandError

from core import adminlog
from core.management.audited import AuditedCommand
from core.models import AuditLog, School
from core.offboarding import empty_school, school_counts
from core.tenancy import use_school


class Command(AuditedCommand):
    help = "Remove all of a school's records but keep the school, its people and its change log (preview unless --yes)."

    def add_arguments(self, parser):
        parser.add_argument("--school", required=True)
        parser.add_argument("--reason", required=True)
        parser.add_argument("--confirm-name", help="type the school's exact name again to allow the removal")
        parser.add_argument("--yes", action="store_true", help="really remove the records")

    def handle(self, *args, **o):
        reason = o["reason"].strip()
        if not reason:
            raise CommandError("A reason is required.")
        school = School.objects.filter(name=o["school"]).first()
        if school is None:
            raise CommandError(f"No school is called {o['school']!r} (the name must match exactly).")
        counts = school_counts(school)
        counts.pop("change log entries", None)
        self.stdout.write(f"{school.name}: " + (", ".join(f"{n} {k}" for k, n in counts.items()) or "no records"))
        if not o["yes"]:
            self.stdout.write(self.style.WARNING(
                "Preview only. Nothing was removed. Add --confirm-name \"<school name>\" and --yes to proceed."))
            return
        if o["confirm_name"] != school.name:
            raise CommandError("Stopped, nothing changed: --confirm-name must be the school's exact name.")
        removed = empty_school(school)
        removed.pop("change log entries", None)
        with use_school(school):
            AuditLog.objects.create(school=school, user=None, action="reset", model="data", object_id=str(school.pk),
                                    summary=f"all records removed by an administrator ({sum(removed.values()):,} rows)",
                                    reason=reason[:300], changes=[])
        adminlog.record("reset_school_data", "command", f"Records removed: {sum(removed.values())} rows",
                        school_name=school.name, reason=reason)
        self.stdout.write(self.style.SUCCESS(f"{school.name} is empty. Its people, settings and change log were kept."))
