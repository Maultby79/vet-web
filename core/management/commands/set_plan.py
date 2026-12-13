"""Record a school's subscription (platform administrator only). Schools are invoiced, so this just tracks the plan.

  python manage.py set_plan --school "Saint Ignatius College" --plan paid --ends 2027-12-31 \\
      --note "Invoice 0001" --reason "Annual subscription paid"
  python manage.py set_plan --school "Demo College A" --plan complimentary --no-end --reason "Pilot school"

With no changes given it only shows where the school stands now. Every change is written to the administrator access log."""
from datetime import date

from django.core.management.base import CommandError

from core import plan
from core.management.audited import AuditedCommand
from core.models import School


class Command(AuditedCommand):
    help = "Show or set a school's subscription plan and end date."

    def add_arguments(self, parser):
        parser.add_argument("--school", required=True)
        parser.add_argument("--plan", choices=[c for c, _ in School.PLAN_CHOICES])
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--ends", help="the last day covered, YYYY-MM-DD")
        group.add_argument("--no-end", action="store_true", help="no end date: never restricted")
        parser.add_argument("--note", help="e.g. an invoice number (no student details)")
        parser.add_argument("--reason")

    def handle(self, *args, **o):
        try:
            school = School.objects.get(name=o["school"])
        except School.DoesNotExist:
            raise CommandError("No school with that exact name.")
        changing = bool(o["plan"] or o["ends"] or o["no_end"] or o["note"] is not None)
        if changing:
            if not (o["reason"] or "").strip():
                raise CommandError("A reason is required when changing a plan.")
            if o["ends"]:
                try:
                    school.plan_ends = date.fromisoformat(o["ends"])
                except ValueError:
                    raise CommandError("--ends must be a date like 2027-12-31.")
            if o["no_end"]:
                school.plan_ends = None
            if o["plan"]:
                school.plan = o["plan"]
            if o["note"] is not None:
                school.plan_note = o["note"][:200]
            school.save(update_fields=["plan", "plan_ends", "plan_note"])
        info = plan.state(school)
        ends = info["ends"].isoformat() if info["ends"] else "no end date"
        self.stdout.write(f"{school.name}: {school.get_plan_display()}, {ends}, state {info['state']}"
                          + (f" ({info['days_left']} days left)" if info["days_left"] is not None else "")
                          + (" [changed]" if changing else ""))
