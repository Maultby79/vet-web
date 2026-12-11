"""Create a user (or re-invite one) and print a one-time sign-in link.

Examples:
  python manage.py invite_user --email jo@school.vic.edu.au --role editor --school "Demo College A"   # a VET Coordinator
  python manage.py invite_user --email bus@example.org --role cluster --cluster "Demo Cluster"
  python manage.py invite_user --email fin@school.vic.edu.au --role viewer --school "Demo College A" --grant view_notes
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from core.management.audited import AuditedCommand

from core.models import Cluster, Invitation, School, User
from core.permissions import CAPABILITIES


class Command(AuditedCommand):
    help = "Create a user and print a one-time Google/Microsoft sign-in link."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--role", required=True, choices=[*User.SCHOOL_ROLES, User.CLUSTER])
        parser.add_argument("--school")
        parser.add_argument("--cluster")
        parser.add_argument("--grant", action="append", default=[], choices=sorted(CAPABILITIES),
                            help="extra feature for this person (repeat for several); see core/permissions.py")
        parser.add_argument("--first-name", default="")
        parser.add_argument("--last-name", default="")
        parser.add_argument("--base-url", default="http://localhost:8000")

    def handle(self, *args, **o):
        email = o["email"].strip().lower()
        try:
            school = School.objects.get(name=o["school"]) if o["school"] else None
            cluster = Cluster.objects.get(name=o["cluster"]) if o["cluster"] else None
        except (School.DoesNotExist, Cluster.DoesNotExist) as e:
            raise CommandError(str(e))
        user = User.objects.filter(email__iexact=email).first()
        if user is not None and o["grant"]:
            user.extra_capabilities = sorted(set(user.extra_capabilities or []) | set(o["grant"]))
            user.save(update_fields=["extra_capabilities"])
        if user is None:
            user = User(username=email, email=email, first_name=o["first_name"], last_name=o["last_name"],
                        role=o["role"], school=school, cluster=cluster,
                        extra_capabilities=sorted(set(o["grant"])))
            user.set_unusable_password()
            try:
                user.full_clean(exclude=["password"])
            except ValidationError as e:
                raise CommandError("; ".join(sum(e.message_dict.values(), [])) if hasattr(e, "message_dict") else str(e))
            user.save()
        _inv, raw = Invitation.create_for(user, days=settings.INVITE_DAYS)
        self.stdout.write(self.style.SUCCESS(
            f"Invitation for {email} (valid {settings.INVITE_DAYS} days, single use):\n"
            f"{o['base_url'].rstrip('/')}/invite/{raw}/"))
