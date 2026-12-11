"""Base class for management commands that act on school or account data: every run is written to the
administrator access log (a "started" row, then "finished" or "failed"), with the options used. Passwords are
never recorded."""
import getpass
import socket

from django.core.management.base import BaseCommand

from core import adminlog

PLUMBING = {"verbosity", "settings", "pythonpath", "traceback", "no_color", "force_color", "skip_checks"}
REDACT = {"password"}


class AuditedCommand(BaseCommand):
    def execute(self, *args, **options):
        name = self.__class__.__module__.rsplit(".", 1)[-1]
        shown = {k: ("***" if k in REDACT else v) for k, v in options.items()
                 if k not in PLUMBING and v not in (None, False, "", [])}
        try:
            who = f"command line ({getpass.getuser()}@{socket.gethostname()})"
        except Exception:    # no user name available (some containers)
            who = "command line"
        school = str(options.get("school") or "")
        reason = str(options.get("reason") or "")
        text = f"manage.py {name} {shown}" if shown else f"manage.py {name}"
        adminlog.record(who, "command", f"{text} started", school_name=school, reason=reason)
        try:
            result = super().execute(*args, **options)
        except BaseException as exc:
            adminlog.record(who, "command", f"{text} failed: {type(exc).__name__}", school_name=school, reason=reason)
            raise
        adminlog.record(who, "command", f"{text} finished", school_name=school, reason=reason)
        return result
