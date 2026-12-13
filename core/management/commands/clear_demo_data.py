"""Remove the synthetic demo colleges (and their people) so the database is ready for a real school.

Run it with no options to see what WOULD be removed. Nothing is deleted until you add --yes.

  python manage.py clear_demo_data                                       # preview only
  python manage.py clear_demo_data --yes                                 # delete the demo data
  python manage.py clear_demo_data --yes --create-school "Saint Ignatius College"   # ...and add an empty school
  python manage.py clear_demo_data --yes --create-school "Saint Ignatius College" --move-login me@example.org
      # ...and move that one person (who was signed up under a demo college while building) into the new school

It only ever touches the three seeded demo colleges, their seeded logins (a.editor, b.ap ...), the
"bus.volunteer" login and the "Demo Cluster". It stops without deleting anything if one of the demo colleges
has a login that was not created by seed_demo (that would be a real person), or if the Demo Cluster
contains a school that is not a demo one.
"""
import re

from django.core.management.base import BaseCommand, CommandError
from core.management.audited import AuditedCommand
from django.db import transaction

from core.models import Cluster, School, User
from core.offboarding import delete_school, school_counts

DEMO_SCHOOLS = ("Demo College A", "Demo College B", "Demo College C")
DEMO_CLUSTER = "Demo Cluster"
DEMO_CLUSTER_USER = "bus.volunteer"
SEEDED_USERNAME = re.compile(r"^[abc]\.(editor|ap|hoss|timetable|fees|operations|vass)$")


class Command(AuditedCommand):
    help = "Remove the synthetic demo colleges, their logins and the Demo Cluster (preview unless --yes)."

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true", help="really delete (otherwise only a preview is shown)")
        parser.add_argument("--create-school", metavar="NAME",
                            help="after clearing, create an empty school with this name (no students, no demo data)")
        parser.add_argument("--move-login", metavar="EMAIL",
                            help="keep this one login: move it from its demo college into the new school (needs --create-school)")

    def _check_safe(self, schools, cluster, keep=None):
        for s in schools:
            strangers = [u.username for u in User.objects.filter(school=s).exclude(pk=getattr(keep, "pk", None))
                         if not (SEEDED_USERNAME.match(u.username) and u.username.startswith(s.name.split()[-1].lower() + "."))]
            if strangers:
                raise CommandError(
                    f"Stopped, nothing deleted: {s.name} has a login that seed_demo did not create "
                    f"({', '.join(sorted(strangers))}). That looks like a real person; remove or move them first.")
        if cluster is not None:
            other = [s.name for s in cluster.schools.all() if s.name not in DEMO_SCHOOLS]
            if other:
                raise CommandError(f"Stopped, nothing deleted: {DEMO_CLUSTER} also contains {', '.join(sorted(other))}, "
                                   "which is not a demo college.")
            others = [u.username for u in User.objects.filter(cluster=cluster) if u.username != DEMO_CLUSTER_USER]
            if others:
                raise CommandError(f"Stopped, nothing deleted: {DEMO_CLUSTER} has a login that seed_demo did not "
                                   f"create ({', '.join(sorted(others))}).")

    def handle(self, *args, **o):
        new_name = (o["create_school"] or "").strip()
        if o["create_school"] is not None and not new_name:
            raise CommandError("--create-school needs a school name.")
        if new_name and (new_name in DEMO_SCHOOLS):
            raise CommandError("Pick a real school name, not one of the demo colleges.")
        schools = list(School.objects.filter(name__in=DEMO_SCHOOLS).order_by("name"))
        cluster = Cluster.objects.filter(name=DEMO_CLUSTER).first()
        keep = None
        move_email = (o.get("move_login") or "").strip()
        if o.get("move_login") is not None:
            if not new_name:
                raise CommandError("--move-login needs --create-school, so there is a school to move them into.")
            keep = (User.objects.filter(email__iexact=move_email).first()
                    or User.objects.filter(username__iexact=move_email).first())
            if keep is None or keep.school_id not in [s.pk for s in schools]:
                raise CommandError(f"Stopped, nothing deleted: {move_email} is not a login in a demo college.")
        self._check_safe(schools, cluster, keep)
        if new_name and School.objects.filter(name__iexact=new_name).exclude(pk__in=[s.pk for s in schools]).exists():
            raise CommandError(f"A school called {new_name} already exists; nothing was changed.")

        if not schools and cluster is None:
            self.stdout.write("There is no demo data in this database.")
        for s in schools:
            people = User.objects.filter(school=s).count()
            counts = school_counts(s)
            detail = ", ".join(f"{n} {k}" for k, n in counts.items()) or "no records"
            self.stdout.write(f"{s.name}: {people} logins; {detail}")
        if cluster is not None:
            self.stdout.write(f"{DEMO_CLUSTER}: {cluster.destinations.count()} destinations, "
                              f"{User.objects.filter(cluster=cluster).count()} login(s)")
        if keep is not None:
            self.stdout.write(f"{keep.username} would be kept and moved into {new_name}.")
        if not o["yes"]:
            self.stdout.write(self.style.WARNING("Preview only. Nothing was deleted. Add --yes to delete the above."))
            return

        with transaction.atomic():
            new_school = School.objects.create(name=new_name) if new_name else None
            if keep is not None:
                keep.school = new_school
                keep.save(update_fields=["school"])
            for s in schools:
                delete_school(s)
            if cluster is not None:
                User.objects.filter(cluster=cluster).delete()
                cluster.destinations.all().delete()
                cluster.delete()
        msg = "Demo data removed."
        if new_name:
            msg += f" Created an empty school called {new_name}."
            msg += (f" {keep.username} now belongs to it." if keep is not None
                    else " Next: invite its VET Coordinator with invite_user.")
        self.stdout.write(self.style.SUCCESS(msg))
