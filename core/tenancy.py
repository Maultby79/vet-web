"""Tenant context for PostgreSQL row-level security (RLS).

Every school-owned table has an RLS policy that only lets a row through when its
school_id equals the session setting ``app.school_id``. The middleware sets that
setting from the signed-in user for each request and clears it afterwards. With
no setting, the database returns no rows and rejects writes, so a forgotten
filter in application code cannot leak another school's data.
"""
from contextlib import contextmanager

from django.db import connection


def _get():
    with connection.cursor() as cur:
        cur.execute("SELECT current_setting('app.school_id', true)")
        return cur.fetchone()[0] or ""


def _set(value):
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('app.school_id', %s, false)", ["" if value in (None, "") else str(value)])


@contextmanager
def use_school(school):
    """Run a block as the given school (a School instance or its id)."""
    previous = _get()
    _set(getattr(school, "pk", school))
    try:
        yield
    finally:
        _set(previous)


class TenantContextMiddleware:
    """Must sit after AuthenticationMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        school_id = user.school_id if user is not None and user.is_authenticated else None
        _set(school_id)
        try:
            return self.get_response(request)
        finally:
            _set(None)
