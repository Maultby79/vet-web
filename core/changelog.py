"""The change log: who changed what, and why. Every edit and delete must give a reason, which is kept with a
field-by-field before/after so the log answers "what changed and why" without anyone remembering."""
import datetime

from .models import AuditLog

SKIP = {"id", "school", "created", "created_by"}
ACRONYMS = {"usi": "USI", "vass confirmed": "In VASS"}


def _label(field):
    name = str(field.verbose_name or field.name)
    return ACRONYMS.get(name, name[:1].upper() + name[1:])


def _plain(value):
    if value is None or value == "":
        return ""
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def snapshot(obj):
    """Readable current values of an object's own fields (relations shown by name), for before/after."""
    out = {}
    for f in obj._meta.concrete_fields:
        if f.name in SKIP:
            continue
        if f.is_relation:
            related = getattr(obj, f.name, None)
            out[_label(f)] = _plain(related)
        else:
            out[_label(f)] = _plain(getattr(obj, f.name))
    return out


def diff(before, after):
    return [{"field": k, "old": before.get(k, ""), "new": after.get(k, "")}
            for k in after if before.get(k, "") != after.get(k, "")]


def record(user, action, obj, *, before=None, reason=""):
    """Write a log entry. For 'update' pass the snapshot taken before the change; for 'delete' the snapshot of
    the object being removed; for 'create' nothing."""
    if action == "update":
        changes = diff(before or {}, snapshot(obj))
    elif action == "delete":
        changes = [{"field": k, "old": v, "new": ""} for k, v in (before or {}).items() if v != ""]
    else:
        changes = []
    return AuditLog.objects.create(user=user, school=user.school, action=action,
                                   model=obj._meta.verbose_name, object_id=str(obj.pk or ""),
                                   summary=str(obj)[:300], reason=reason[:300], changes=changes)


def record_changes(user, action, *, model, object_id, summary, changes, reason=""):
    """Log entry with changes the caller worked out itself (used where a snapshot of the object would be
    wrong, e.g. a user account, whose password hash must never be copied into the log)."""
    return AuditLog.objects.create(user=user, school=user.school, action=action, model=model,
                                   object_id=str(object_id), summary=summary[:300], reason=reason[:300],
                                   changes=changes)
