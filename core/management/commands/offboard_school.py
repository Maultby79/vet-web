"""Remove a school that is leaving, after handing its data back.

  python manage.py offboard_school --school "Some College" --reason "Contract ended" --export /safe/place/some-college.zip
        (preview only: shows what would go and where the export would be written)
  python manage.py offboard_school --school "Some College" --reason "Contract ended" --export /safe/place/some-college.zip \\
        --confirm-name "Some College" --yes
        (writes the export, checks it reads back correctly, then deletes the school, its people and all its records)

--no-export instead of --export is for a school that has said in writing it does not want its data back.
Every run is written to the administrator access log. Backups taken before the removal still hold the data until
they expire, so tell the school how long that is. The demo colleges are removed with clear_demo_data instead."""
import os

from django.core.management.base import CommandError

from core import adminlog
from core.management.audited import AuditedCommand
from core.management.commands.clear_demo_data import DEMO_SCHOOLS
from core.models import School, User
from core.offboarding import delete_school, export_school, remaining_rows, school_counts


class Command(AuditedCommand):
    help = "Hand a leaving school's data back as a zip, then delete the school and everything it owns (preview unless --yes)."

    def add_arguments(self, parser):
        parser.add_argument("--school", required=True)
        parser.add_argument("--reason", required=True)
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--export", metavar="ZIPFILE", help="where to write the hand-back zip (must not exist yet)")
        group.add_argument("--no-export", action="store_true", help="the school does not want its data back")
        parser.add_argument("--confirm-name", help="type the school's exact name again to allow deletion")
        parser.add_argument("--yes", action="store_true", help="really export and delete")

    def handle(self, *args, **o):
        reason = o["reason"].strip()
        if not reason:
            raise CommandError("A reason is required.")
        school = School.objects.filter(name=o["school"]).first()
        if school is None:
            raise CommandError(f"No school is called {o['school']!r} (the name must match exactly).")
        if school.name in DEMO_SCHOOLS:
            raise CommandError("That is a demo college. Remove the demo data with clear_demo_data instead.")
        if User.objects.filter(school=school, is_superuser=True).exists():
            raise CommandError("A platform administrator login belongs to this school. Move or remove it first.")
        path = None
        if o["export"]:
            path = os.path.abspath(o["export"])
            if not path.lower().endswith(".zip"):
                raise CommandError("The export file name must end in .zip.")
            if os.path.exists(path):
                raise CommandError(f"{path} already exists; choose a new file name so nothing is overwritten.")
            if not os.path.isdir(os.path.dirname(path)):
                raise CommandError(f"The folder {os.path.dirname(path)} does not exist.")

        counts = school_counts(school)
        people = User.objects.filter(school=school).count()
        self.stdout.write(f"{school.name}: {people} logins; " + (", ".join(f"{n} {k}" for k, n in counts.items()) or "no records"))
        self.stdout.write(f"Hand-back: {path if path else 'none (the school does not want its data back)'}")
        if not o["yes"]:
            self.stdout.write(self.style.WARNING(
                "Preview only. Nothing was exported or deleted. Add --confirm-name \"<school name>\" and --yes to proceed."))
            return
        if o["confirm_name"] != school.name:
            raise CommandError("Stopped, nothing changed: --confirm-name must be the school's exact name.")

        exported = None
        if path:
            exported = export_school(school, path)
            self.stdout.write(f"Wrote and checked {path} ({sum(exported.values())} rows).")
        school_id, name = school.pk, school.name
        delete_school(school)
        left = remaining_rows(school_id)
        if left or School.objects.filter(pk=school_id).exists():
            raise CommandError(f"Removal finished but {left} rows still carry the school's id. Investigate before telling the school.")
        adminlog.record("offboard_school", "command",
                        f"School removed: {people} logins, {sum(counts.values())} records; hand-back "
                        f"{os.path.basename(path) if path else 'declined'}", school_name=name, reason=reason)
        self.stdout.write(self.style.SUCCESS(
            f"{name} has been removed. Backups made earlier still hold its data until they expire."))
