"""Make pilot logins (username + random password) for a DEMO school, so a few colleagues can try the practice site.

  python manage.py add_demo_logins                         # five logins for "Demo College Geelong"
  python manage.py add_demo_logins --roles editor,editor,ap,hoss,vass

Each login gets its own random password, shown ONCE on screen (it is stored only as a hash). Give each person theirs
privately. They sign in with the username and password and then set up two-step sign-in like everyone else.

This only works on a school with "Demo" in its name, because password sign-in is for practice copies with invented data:
a real school signs in with Google or Microsoft. It changes nothing if any of the usernames already exists."""
import secrets

from django.core.management.base import CommandError
from django.db import transaction

from core.management.audited import AuditedCommand
from core.models import School, User

DEFAULT_SCHOOL = "Demo College Geelong"
DEFAULT_ROLES = "editor,editor,ap,hoss,vass"


class Command(AuditedCommand):
    help = "Create pilot logins with random passwords for a demo school."

    def add_arguments(self, parser):
        parser.add_argument("--school", default=DEFAULT_SCHOOL)
        parser.add_argument("--roles", default=DEFAULT_ROLES,
                            help=f"comma-separated roles, one login each (default {DEFAULT_ROLES}); choices: "
                                 + ", ".join(User.SCHOOL_ROLES))

    @transaction.atomic
    def handle(self, *args, **opts):
        name = opts["school"].strip()
        roles = [r.strip() for r in opts["roles"].split(",") if r.strip()]
        if "demo" not in name.lower():
            raise CommandError('Stopped: password logins are only for a demo school (its name must contain "Demo"). '
                               "A real school signs in with Google or Microsoft.")
        school = School.objects.filter(name=name).first()
        if school is None:
            raise CommandError(f'There is no school called "{name}".')
        bad = [r for r in roles if r not in User.SCHOOL_ROLES]
        if bad or not roles or len(roles) > 20:
            raise CommandError(f"Roles must be 1 to 20 of: {', '.join(User.SCHOOL_ROLES)}. Not understood: {bad or 'none given'}.")
        usernames = [f"pilot{n}.{role}" for n, role in enumerate(roles, start=1)]
        taken = list(User.objects.filter(username__in=usernames).values_list("username", flat=True))
        if taken:
            raise CommandError(f"Nothing was changed: these logins already exist: {', '.join(sorted(taken))}.")
        self.stdout.write(f'Logins for "{name}" (shown once; each person sets up two-step sign-in on first use):')
        for username, role in zip(usernames, roles):
            password = secrets.token_urlsafe(12)
            user = User(username=username, role=role, school=school)
            user.set_password(password)
            user.save()
            self.stdout.write(self.style.SUCCESS(f"LOGIN  {username}  {password}  ({dict(User.ROLE_CHOICES)[role]})"))
