"""A school's subscription: where it stands today, and what that means.

The platform administrator records each school's plan, the last day it is paid up to, and a note (such as an invoice
number) in the admin site or with `manage.py set_plan`. Schools are invoiced, so nothing is charged or sent from here.

What the dates mean (days are counted in Melbourne time):
  no end date              open: nothing is ever restricted (complimentary schools, or no end date set yet)
  more than 14 days left   active
  14 days left to the last day    renewing: the coordinator sees a reminder
  up to 30 days after the end     grace: everything still works; the coordinator sees a stronger reminder
  more than 30 days after the end read-only: everyone can still sign in, look at everything and print or download,
                                  but nothing can be added or changed until the platform administrator renews it
Nothing is ever deleted automatically, whatever the state."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.shortcuts import render

WARN_DAYS = 14
GRACE_DAYS = 30
OPEN, ACTIVE, RENEWING, GRACE, READONLY = "open", "active", "renewing", "grace", "readonly"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Pages that must keep working in read-only (they change nothing about the school's records)
ALLOWED_PREFIXES = ("/logout/", "/2fa/", "/security/", "/accounts/", "/invite/")


def today():
    return datetime.now(ZoneInfo("Australia/Melbourne")).date()


def state(school, on=None):
    """{'state', 'ends', 'days_left', 'last_edit_day'} for a school; days_left is None when there is no end date."""
    on = on or today()
    ends = school.plan_ends
    if ends is None:
        return {"state": OPEN, "ends": None, "days_left": None, "read_only_from": None}
    days_left = (ends - on).days
    read_only_from = ends + timedelta(days=GRACE_DAYS + 1)
    if days_left < -GRACE_DAYS:
        s = READONLY
    elif days_left < 0:
        s = GRACE
    elif days_left <= WARN_DAYS:
        s = RENEWING
    else:
        s = ACTIVE
    return {"state": s, "ends": ends, "days_left": days_left, "read_only_from": read_only_from}


def banner(user):
    """What to show at the top of every page for this person, or None."""
    if not getattr(user, "school_id", None):
        return None
    info = state(user.school)
    s, coordinator = info["state"], user.has_cap("manage_users")
    if s == READONLY:
        return {"level": "stop", "state": s, "info": info}
    if s in (RENEWING, GRACE) and coordinator:
        return {"level": "warn", "state": s, "info": info}
    return None


class PlanMiddleware:
    """Must sit after the message middleware. Refuses changes (anything but GET/HEAD/OPTIONS) from a school that is
    past its grace period, with a plain explanation."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (request.method not in SAFE_METHODS and user is not None and user.is_authenticated
                and user.school_id and not request.path.startswith(ALLOWED_PREFIXES)):
            info = state(user.school)
            if info["state"] == READONLY:
                return render(request, "core/plan_readonly.html",
                              {"school": user.school, "info": info, "coordinator": user.has_cap("manage_users")},
                              status=403)
        return self.get_response(request)
