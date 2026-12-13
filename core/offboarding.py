"""Remove one school's data completely, and (first) hand it back as a zip of CSV files.

Shared by `offboard_school` (a real school leaving) and `clear_demo_data` (the invented demo colleges)."""
import base64
import csv
import datetime
import hashlib
import io
import json
import os
import zipfile

from django.apps import apps
from django.db import transaction

from .models import AuditLog, School, SchoolOwned, User
from .tenancy import use_school


def tenant_models():
    return [m for m in apps.get_models() if issubclass(m, SchoolOwned) and not m._meta.abstract]


def school_counts(school):
    """Row counts per table for one school, archived rows included."""
    with use_school(school):
        out = {}
        for m in tenant_models():
            n = m._base_manager.filter(school=school).count()
            if n:
                out[m._meta.verbose_name_plural] = n
        n = AuditLog.objects.filter(school=school).count()
        if n:
            out["change log entries"] = n
    return out


def remaining_rows(school_id):
    """How many school-owned rows still carry this school's id (should be 0 after removal)."""
    with use_school(school_id):
        return (sum(m._base_manager.filter(school_id=school_id).count() for m in tenant_models())
                + AuditLog.objects.filter(school_id=school_id).count())


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, (bytes, bytearray, memoryview)):          # a school's logo: handed back as base64 text
        return base64.b64encode(bytes(value)).decode()
    return str(value)


def _csv(model, queryset):
    fields = [f for f in model._meta.concrete_fields if f.name != "password"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([f.attname for f in fields])
    n = 0
    for obj in queryset.order_by("pk").iterator():
        w.writerow([_cell(getattr(obj, f.attname)) for f in fields])
        n += 1
    return buf.getvalue(), n


README = """This file is a complete hand-back of one school's records from the VET Coordinator web system.
It contains personal information about students and staff. Store it only where the school says, and delete your
copies when the school confirms receipt. One CSV per table, plus school_settings.json (the school's own
preferences and the features it switched on); manifest.json lists the row count and SHA-256 of each.
Passwords and sign-in secrets are never included.
"""

# The school's own preferences that live on the school row itself (not the platform-owned name, cluster or plan).
SCHOOL_SETTING_KEYS = ("enabled_features", "settings", "share_bus_numbers")


def school_settings_json(school):
    return json.dumps({k: getattr(school, k) for k in SCHOOL_SETTING_KEYS}, indent=2, sort_keys=True)


def export_school(school, path):
    """Write the school's data to a new zip at `path` (refuses to overwrite), readable only by the owner.
    Returns {table: rows}. The zip is read back and checked against its manifest before returning."""
    manifest, files = {}, {}
    with use_school(school):
        for m in tenant_models():
            text, n = _csv(m, m._base_manager.filter(school=school))
            files[f"{m._meta.db_table}.csv"] = text
            manifest[f"{m._meta.db_table}.csv"] = n
        text, n = _csv(AuditLog, AuditLog.objects.filter(school=school))
        files["core_auditlog.csv"] = text
        manifest["core_auditlog.csv"] = n
        text, n = _csv(User, User.objects.filter(school=school))
        files["core_user.csv"] = text
        manifest["core_user.csv"] = n
        files["school_settings.json"] = school_settings_json(school)
        manifest["school_settings.json"] = 1
    detail = {name: {"rows": manifest[name], "sha256": hashlib.sha256(files[name].encode()).hexdigest()}
              for name in files}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README)
        z.writestr("manifest.json", json.dumps({"school": school.name, "exported": datetime.datetime.now(
            datetime.timezone.utc).isoformat(), "files": detail}, indent=2))
        for name, text in files.items():
            z.writestr(name, text)
    with zipfile.ZipFile(path) as z:      # read it back before anything is deleted
        if z.testzip() is not None:
            raise RuntimeError("The export zip is damaged; nothing was deleted.")
        for name, info in detail.items():
            data = z.read(name).decode()
            if hashlib.sha256(data.encode()).hexdigest() != info["sha256"]:
                raise RuntimeError(f"{name} did not read back correctly; nothing was deleted.")
    return manifest


@transaction.atomic
def delete_school(school):
    """Delete the school, its people and every record it owns. People are removed first, then the school, which
    takes everything that belongs to it."""
    school_id = school.pk
    with use_school(school):
        AuditLog.objects.filter(school=school).delete()
        User.objects.filter(school=school).delete()
        school.delete()
    return school_id


def model_order():
    """Tenant models with each one after the models it points at (so loading and rebuilding work in order, and
    emptying works in reverse)."""
    models = tenant_models()
    deps = {m: {f.related_model for f in m._meta.concrete_fields
                if f.is_relation and f.related_model in models and f.related_model is not m} for m in models}
    ordered = []
    while deps:
        ready = sorted((m for m, d in deps.items() if not (d - set(ordered))), key=lambda m: m.__name__)
        if not ready:
            raise RuntimeError("The school's tables point at each other in a circle.")
        ordered.extend(ready)
        for m in ready:
            del deps[m]
    return ordered


@transaction.atomic
def empty_school(school):
    """Remove every record the school owns (students, enrolments, results ... and its settings tables), keeping the
    school itself, its people with their sign-ins, its switched-on features and its change log. Returns the counts."""
    counts = school_counts(school)
    with use_school(school):
        for m in reversed(model_order()):
            m._base_manager.filter(school=school).delete()
    return counts
