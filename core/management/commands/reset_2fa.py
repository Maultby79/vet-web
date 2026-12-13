"""Remove someone's authenticator setup (lost phone and recovery codes). They set it up again at next sign-in.

  python manage.py reset_2fa --email jo@school.vic.edu.au
"""
from django.core.management.base import BaseCommand, CommandError
from core.management.audited import AuditedCommand

from core.models import TwoFactor, User
from core.tenancy import use_school
from core import changelog


class Command(AuditedCommand):
    help = "Reset a person's two-step sign-in so they can set it up again."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)

    def handle(self, *args, **o):
        email = o["email"].strip().lower()
        user = User.objects.filter(email__iexact=email).first() or User.objects.filter(username__iexact=email).first()
        if user is None:
            raise CommandError(f"No one is signed up as {email}.")
        removed, _ = TwoFactor.objects.filter(user=user).delete()
        if user.school_id:
            with use_school(user.school):
                changelog.record_changes(user, "update", model="two-step sign-in", object_id=user.pk,
                                         summary="Two-step sign-in reset by the platform administrator", changes=[],
                                         reason="Reset from the server")
        self.stdout.write(self.style.SUCCESS(
            f"Reset two-step sign-in for {email}." if removed else f"{email} had no two-step sign-in set up."))
