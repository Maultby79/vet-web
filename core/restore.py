"""Load a backup file (see backup.py) into the school that is signed in, but only if that school is empty.

Why "empty only": a restore never merges and never overwrites. If the school already has records the page refuses
and says why, so nobody can damage live data by picking the wrong file. To start over the platform administrator
empties the school first (`manage.py reset_school_data`), which keeps the school, its people, their sign-ins and the
change log.

What comes back: every table the backup holds, with the same record numbers (so notes, results and the change log
still point at the right records), the school's own settings and switched-on features, and its change log.
What doesn't: passwords, two-step secrets and sign-in links are never in a backup. Staff in the backup are put back
as accounts with no sign-in, to be invited again from Staff & access; the person doing the restore is matched by
email and keeps their own working sign-in. Nobody comes back as an administrator, whatever the file says.

All or nothing: the load runs in one database transaction and is checked before it is kept, so a damaged file
leaves the school exactly as it was."""
import base64
import csv
import hashlib
import io
import json
import zipfile

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, models, transaction
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import changelog
from .backup import BackupError, unlock
from .models import AuditLog, Branding, Destination, RoleSetting, School, User
from .offboarding import SCHOOL_SETTING_KEYS, model_order, school_counts, tenant_models
from .tenancy import use_school
from .views import school_user_required

SETTINGS_TABLES = (RoleSetting, Branding)       # replaced by the backup's copy, so they don't count as "records"
MAX_FILE_MB = 200


class RestoreError(Exception):
    """The restore was refused or failed; nothing was changed. The message is safe to show the person."""


# ----------------------------------------------------------------------------------------------- reading the file
def read_backup(data, password):
    """(zipfile, manifest) for a backup file, after checking the password, the zip and every checksum."""
    try:
        inner = unlock(data, password)
    except BackupError as e:
        raise RestoreError(str(e)) from None
    try:
        z = zipfile.ZipFile(io.BytesIO(inner))
        manifest = json.loads(z.read("manifest.json"))
        for name, info in manifest["files"].items():
            if hashlib.sha256(z.read(name)).hexdigest() != info["sha256"]:
                raise RestoreError(f"{name} inside the backup is damaged (its checksum doesn't match).")
    except RestoreError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError):
        raise RestoreError("The file opened but its contents aren't a complete backup.") from None
    return z, manifest


def _rows(z, manifest, name):
    if name not in manifest["files"]:
        return []
    return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8"))))


def _convert(field, text):
    """One CSV cell back to a value for this field (the export wrote everything as text)."""
    if isinstance(field, models.JSONField):
        return json.loads(text) if text != "" else field.get_default()
    if isinstance(field, models.BinaryField):
        return base64.b64decode(text) if text else (None if field.null else b"")
    if text == "":
        if field.null:
            return None
        if isinstance(field, (models.CharField, models.TextField)):
            return ""
        return field.get_default()
    return field.to_python(text)


# ---------------------------------------------------------------------------------------------------- the checks
def blockers(school):
    """What stops a restore: records the school already holds ({what: how many}). Empty means it can go ahead."""
    out = {}
    with use_school(school):
        for m in tenant_models():
            if m in SETTINGS_TABLES:
                continue
            n = m._base_manager.filter(school=school).count()
            if n:
                out[str(m._meta.verbose_name_plural)] = n
    return out


PLURALS = {"import batchs": "imports", "pdf import batchs": "PDF imports", "campuses": "campuses"}
SINGULARS = {"import batch": "import", "pdf import batch": "PDF import"}


def _label(model, n):
    one, many = str(model._meta.verbose_name), str(model._meta.verbose_name_plural)
    return SINGULARS.get(one, one) if n == 1 else PLURALS.get(many, many)


def _known_tables():
    return {f"{m._meta.db_table}.csv": m for m in tenant_models()}


# ------------------------------------------------------------------------------------------------------ the load
def _restore_people(z, manifest, school, actor):
    """Put the backup's staff back. Returns (old id -> user id or None, report)."""
    mapping, report = {}, {"matched": 0, "created": [], "skipped": []}
    for row in _rows(z, manifest, "core_user.csv"):
        old = int(row["id"])
        email = (row.get("email") or "").strip()
        existing = User.objects.filter(school=school, email__iexact=email).first() if email else None
        if existing:
            mapping[old] = existing.pk
            report["matched"] += 1
            continue
        label = (f"{row.get('first_name', '')} {row.get('last_name', '')}".strip() or row.get("username", "")
                 or email or f"person {old}")
        role = row.get("role", "")
        if not email or role not in User.SCHOOL_ROLES:
            mapping[old] = None
            report["skipped"].append(f"{label} (no email address or an unknown role)")
            continue
        if User.objects.filter(email__iexact=email).exists():
            mapping[old] = None
            report["skipped"].append(f"{label} (that email already belongs to another account)")
            continue
        base = (row.get("username") or email.split("@")[0])[:140] or "restored"
        username, n = base, 1
        while User.objects.filter(username=username).exists():
            n += 1
            username = f"{base}-{n}"
        person = User(username=username, email=email, first_name=(row.get("first_name") or "")[:150],
                      last_name=(row.get("last_name") or "")[:150], role=role, school=school,
                      is_active=row.get("is_active") == "True", is_staff=False, is_superuser=False,
                      extra_capabilities=_convert(User._meta.get_field("extra_capabilities"),
                                                  row.get("extra_capabilities", "")),
                      denied_capabilities=_convert(User._meta.get_field("denied_capabilities"),
                                                   row.get("denied_capabilities", "")))
        person.set_unusable_password()
        person.save()
        mapping[old] = person.pk
        report["created"].append(label)
    return mapping, report


def _build(model, row, school, user_map):
    kwargs = {}
    for f in model._meta.concrete_fields:
        key = f.attname
        if key not in row:
            continue                      # a column this backup predates: the model's default applies
        text = row[key]
        if f.primary_key:
            kwargs[key] = int(text)
        elif f.name == "school":
            kwargs[key] = school.pk
        elif f.is_relation and f.related_model is User:
            new = user_map.get(int(text)) if text else None
            kwargs[key] = new
        elif f.is_relation and f.related_model is Destination:
            kwargs[key] = int(text) if text and Destination.objects.filter(pk=int(text)).exists() else None
        else:
            kwargs[key] = _convert(f, text)
    return model(**kwargs)


def _fix_timestamps(model, rows_with_pks):
    """bulk_create stamps 'created' fields with the time of the restore; put the original times back."""
    stamped = [f for f in model._meta.concrete_fields if getattr(f, "auto_now_add", False) or getattr(f, "auto_now", False)]
    for f in stamped:
        for pk, row in rows_with_pks:
            if row.get(f.attname):
                model._base_manager.filter(pk=pk).update(**{f.attname: f.to_python(row[f.attname])})


def _move_counter_past(model, highest):
    """Rows came back with their old numbers, so make sure new records get numbers beyond them."""
    table = model._meta.db_table
    with connection.cursor() as cur:
        cur.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table])
        seq = cur.fetchone()[0]
        if not seq:
            return
        cur.execute(f"SELECT last_value FROM {seq}")
        if highest > cur.fetchone()[0]:
            cur.execute("SELECT setval(%s, %s)", [seq, highest])


def _restore_log(z, manifest, school, user_map):
    """The school's change log. Entries it already has (same moment, person, action and summary) aren't doubled."""
    have = {(e.when, e.user_id, e.action, e.model, e.object_id, e.summary)
            for e in AuditLog.objects.filter(school=school)}
    new, stamps = [], []
    f_when = AuditLog._meta.get_field("when")
    for row in _rows(z, manifest, "core_auditlog.csv"):
        when = f_when.to_python(row["when"])
        uid = user_map.get(int(row["user_id"])) if row.get("user_id") else None
        key = (when, uid, row["action"], row["model"], row["object_id"], row["summary"])
        if key in have:
            continue
        new.append(AuditLog(user_id=uid, school=school, action=row["action"], model=row["model"],
                            object_id=row["object_id"], summary=row["summary"], reason=row.get("reason", ""),
                            changes=_convert(AuditLog._meta.get_field("changes"), row.get("changes", ""))))
        stamps.append(when)
    AuditLog.objects.bulk_create(new)
    for entry, when in zip(new, stamps):
        AuditLog.objects.filter(pk=entry.pk).update(when=when)
    return len(new)


def _apply_settings(z, manifest, school):
    if "school_settings.json" not in manifest["files"]:
        return False
    saved = json.loads(z.read("school_settings.json"))
    values = {}
    for key in SCHOOL_SETTING_KEYS:
        want = {"enabled_features": list, "settings": dict, "share_bus_numbers": bool}[key]
        if key in saved and isinstance(saved[key], want):
            values[key] = saved[key]
    School.objects.filter(pk=school.pk).update(**values)
    return True


@transaction.atomic
def restore(school, actor, data, password):
    """Load a backup into `school` (which must be empty). Returns a report; raises RestoreError, changing nothing."""
    z, manifest = read_backup(data, password)
    unknown = [n for n in manifest["files"] if n.endswith(".csv") and n not in _known_tables()
               and n not in ("core_user.csv", "core_auditlog.csv")]
    if unknown:
        raise RestoreError("This backup was made by a newer version of the system than this one, so it can't be "
                           f"loaded here ({', '.join(sorted(unknown))}).")
    full = blockers(school)
    if full:
        raise RestoreError("This school already has records in it (" + ", ".join(f"{n} {k}" for k, n in full.items())
                           + "). A backup can only be loaded into an empty school, so nothing was changed.")
    report = {"tables": {}, "lines": [], "backup_school": manifest.get("school", ""),
              "backup_made": manifest.get("exported", "")}
    if True:
        with use_school(school):
            try:
                with transaction.atomic():       # its own savepoint, so a refused row leaves the connection usable
                    user_map, report["people"] = _restore_people(z, manifest, school, actor)
                    user_map.setdefault(actor.pk, actor.pk)
                    report["settings"] = _apply_settings(z, manifest, school)
                    for model in model_order():
                        rows = _rows(z, manifest, f"{model._meta.db_table}.csv")
                        if not rows:
                            continue
                        if model in SETTINGS_TABLES:
                            model._base_manager.filter(school=school).delete()
                        built = [_build(model, row, school, user_map) for row in rows]
                        model._base_manager.bulk_create(built)
                        _fix_timestamps(model, [(obj.pk, row) for obj, row in zip(built, rows)])
                        _move_counter_past(model, max(obj.pk for obj in built))
                        report["tables"][str(model._meta.verbose_name_plural)] = len(built)
                        report["lines"].append(f"{len(built)} {_label(model, len(built))}")
                    report["log_entries"] = _restore_log(z, manifest, school, user_map)
                    with connection.cursor() as cur:         # check every link now, not at commit
                        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                        cur.execute("SET CONSTRAINTS ALL DEFERRED")
            except IntegrityError:
                raise RestoreError("The backup doesn't fit together (some records point at records that aren't in "
                                   "it, or use record numbers another school already holds). Nothing was changed.") from None
            except (ValueError, KeyError, TypeError) as e:       # includes bad JSON, dates and numbers
                raise RestoreError(f"The backup's contents couldn't be read ({type(e).__name__}). "
                                   "Nothing was changed.") from None
    total = sum(report["tables"].values())
    with use_school(school):
        changelog.record_changes(actor, "restore", model="data", object_id=school.pk,
                                 summary=f"restored from a backup ({total:,} records)", changes=[])
    report["total"] = total
    return report


# ------------------------------------------------------------------------------------------------------ the page
@school_user_required
@never_cache
@require_http_methods(["GET", "POST"])
def restore_page(request):
    user = request.user
    if user.role != User.EDITOR:
        raise PermissionDenied("Only your school's VET Coordinator can restore the school's data.")
    ctx = {"blockers": blockers(user.school), "max_mb": MAX_FILE_MB}
    if request.method == "POST":
        upload = request.FILES.get("file")
        if not upload:
            messages.error(request, "Choose the backup file first.")
        elif upload.size > MAX_FILE_MB * 1024 * 1024:
            messages.error(request, f"That file is bigger than {MAX_FILE_MB} MB, so it isn't a backup from this system.")
        elif request.POST.get("understood") != "on":
            messages.error(request, "Tick the box to confirm you understand.")
        else:
            try:
                report = restore(user.school, user, upload.read(), request.POST.get("password", ""))
            except RestoreError as e:
                messages.error(request, str(e))
            else:
                return render(request, "core/restore_done.html", {"report": report})
        ctx["blockers"] = blockers(user.school)
    return render(request, "core/restore.html", ctx)
